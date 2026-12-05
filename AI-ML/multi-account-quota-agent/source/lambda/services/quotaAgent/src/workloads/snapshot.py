# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload snapshots: what a scan found for one workload, how it is stored and how it is read.

A scan runs the union of all workload scopes once and keeps the results of every unit in memory. For each workload,
`build_snapshot` slices the results of that workload's units into one Snapshot (pure, no AWS calls) and
`SnapshotStore.write` stores it as three items under pk WLSNAP#<workload_id>:

    LATEST       the whole snapshot (rows, one entry per account, per-service figures, errors) as zlib JSON, <= 350,000 bytes
    SUMMARY      the scalar header plus the 12-column by-account table (zlib), what the workload list reads
    H#<minute>   one small trend point per scan, expiring after 30 days

Counts are exact whatever the caps do to the rows. No row, entry or error ever holds the hub's real account id (the hub
is `self`) or the text of an exception.
"""

import json
import logging
import time
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from workloads.models import (
    MAX_BY_ACCOUNT_STORED, MAX_LATEST_BYTES, MAX_ROWS_PER_ACCOUNT, MAX_ROWS_STORED, MAX_SUMMARY_BYTES, SCHEMA_VERSION,
    Workload)
from workloads.store import from_ddb, to_ddb

logger = logging.getLogger(__name__)

DATA_VERSION = 1
SNAPSHOT_PK_PREFIX = 'WLSNAP#'
LATEST_SK = 'LATEST'
SUMMARY_SK = 'SUMMARY'
HISTORY_SK_PREFIX = 'H#'
SNAPSHOT_TTL_SECONDS = 7 * 86400
HISTORY_TTL_SECONDS = 30 * 86400
CARRY_FORWARD_SECONDS = 172800        # skipped targets show the previous scan's numbers for at most 48 hours
MAX_ERRORS = 25
MAX_BY_SERVICE = 60
BATCH_KEYS = 100
UNPROCESSED_RETRIES = 3

# Same bands as the pipeline and the tools (tools/_common.severity): ERROR from 90 percent, WARN from 80.
WARN_PCT = 80.0
ERROR_PCT = 90.0

OK = 'ok'
ERROR = 'error'
SKIPPED_DEADLINE = 'skipped_deadline'
SKIPPED_UNREACHABLE = 'skipped_unreachable'

HEALTH_CRITICAL = 'CRITICAL'
HEALTH_WARNING = 'WARNING'
HEALTH_HEALTHY = 'HEALTHY'
HEALTH_NO_DATA = 'NO_DATA'

COLUMNS = ('account_id', 'critical', 'warning', 'watch', 'inspected', 'trackable', 'measured', 'queries', 'max_pct',
           'errors', 'scanned_at', 'stale')
(C_ACCOUNT, C_CRITICAL, C_WARNING, C_WATCH, C_INSPECTED, C_TRACKABLE, C_MEASURED, C_QUERIES, C_MAX, C_ERRORS, C_SCANNED,
 C_STALE) = range(12)
COUNT_KEYS = ('critical', 'warning', 'watch', 'inspected', 'trackable', 'measured', 'metric_queries')


class SnapshotUnreadable(Exception):
    """The stored blob cannot be decoded or has a version this code does not know. The next scan rewrites it."""


@dataclass(frozen=True)
class UnitError:
    code: str      # Error.Code of a botocore ClientError, else ''
    kind: str      # the exception's type name; never its message, which can carry role ARNs and account ids


@dataclass(frozen=True)
class UnitResult:
    """What one (target, Region, service) unit of the scan came to."""
    status: str                          # ok | error | skipped_deadline | skipped_unreachable
    scan: Any = None                     # the fleet.detect.ServiceScan of an ok unit
    error: Optional[UnitError] = None
    access_error: bool = False           # the role could not be assumed


@dataclass
class Snapshot:
    workload_id: str
    scan_id: str
    scanned_at: int
    duration_ms: int
    mode: str
    config_revision: int
    scope_hash: str
    health: str
    counts: Dict[str, int]
    max_utilization_pct: float
    coverage: Dict[str, Any]
    data: Optional[Dict[str, Any]] = None                 # the LATEST blob (None for a snapshot read from SUMMARY)
    by_account_rows: List[List[Any]] = field(default_factory=list)   # the 12-column entries, at most 1,500
    closest: Optional[Dict[str, Any]] = None
    schedule_interval_seconds: Optional[int] = None
    accounts_n: int = 0
    ttl: int = 0


def status_for(utilization: float) -> str:
    return 'ERROR' if utilization >= ERROR_PCT else ('WARN' if utilization >= WARN_PCT else 'WATCH')


def health_for(counts: Mapping[str, int]) -> str:
    if counts.get('measured', 0) == 0:
        return HEALTH_NO_DATA
    if counts.get('critical', 0) > 0:
        return HEALTH_CRITICAL
    return HEALTH_WARNING if counts.get('warning', 0) > 0 else HEALTH_HEALTHY


def row_sort_key(row: Mapping[str, Any]) -> Tuple[Any, ...]:
    return (-row['utilization_pct'], row['account_id'], row['region'], row['service'], row['quota_code'])


def entry_sort_key(entry: Sequence[Any]) -> Tuple[Any, ...]:
    return (-entry[C_CRITICAL], -entry[C_WARNING], -entry[C_WATCH], -(entry[C_MAX] or 0), entry[C_ACCOUNT])


def totals_of(entries: Iterable[Sequence[Any]]) -> Tuple[Dict[str, int], float]:
    """Counts and the highest utilization over by-account entries (the one place the sums are made)."""
    counts = dict.fromkeys(COUNT_KEYS, 0)
    highest = 0.0
    for entry in entries:
        counts['critical'] += entry[C_CRITICAL]
        counts['warning'] += entry[C_WARNING]
        counts['watch'] += entry[C_WATCH]
        counts['inspected'] += entry[C_INSPECTED]
        counts['trackable'] += entry[C_TRACKABLE]
        counts['measured'] += entry[C_MEASURED]
        counts['metric_queries'] += entry[C_QUERIES]
        highest = max(highest, float(entry[C_MAX] or 0))
    return counts, round(highest, 2)


def _row_for(key: str, region: str, candidate: Any, admitted: Set[Tuple[str, str, str, str]]) -> Dict[str, Any]:
    row = {
        'account_id': key, 'region': region, 'service': candidate.service_code, 'quota_name': candidate.quota_name,
        'quota_code': candidate.quota_code, 'current_usage': round(candidate.usage, 4), 'limit': candidate.limit,
        'utilization_pct': candidate.utilization, 'status': status_for(candidate.utilization),
        'adjustable': bool(getattr(candidate, 'adjustable', False)),
    }
    if candidate.utilization >= WARN_PCT and (key, region, candidate.service_code, candidate.quota_code) in admitted:
        row['new'] = True
    return row


def select_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rows to store: at most 5 per account (the highest), then at most 1,500 overall (the highest), sorted.

    The cap never removes an account's worst row while that account has one: a viewer with three accounts must not see
    "3 Critical" next to an empty table because other accounts had higher rows. Counts are taken before this."""
    per_account: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in sorted(rows, key=row_sort_key):
        if len(per_account[row['account_id']]) < MAX_ROWS_PER_ACCOUNT:
            per_account[row['account_id']].append(row)
    kept = [row for account_rows in per_account.values() for row in account_rows]
    if len(kept) > MAX_ROWS_STORED:
        worst = sorted((account_rows[0] for account_rows in per_account.values()), key=row_sort_key)[:MAX_ROWS_STORED]
        taken = {id(row) for row in worst}
        rest = sorted((row for row in kept if id(row) not in taken), key=row_sort_key)
        kept = worst + rest[:MAX_ROWS_STORED - len(worst)]
    return sorted(kept, key=row_sort_key)


def encode(value: Any) -> bytes:
    return zlib.compress(json.dumps(value, separators=(',', ':'), default=str).encode('utf-8'))


def decode(blob: Any) -> Any:
    raw = blob.value if hasattr(blob, 'value') else blob
    return json.loads(zlib.decompress(bytes(raw)))


def _fit(data: Dict[str, Any], limit: int = MAX_LATEST_BYTES) -> bytes:
    """Compress `data`; while it is too big halve the rows, then drop the by-account tail. The totals stay truthful
    (`rows_total` and `by_account_total` are never changed)."""
    blob = encode(data)
    while len(blob) > limit and data['rows']:
        data['rows'] = data['rows'][:len(data['rows']) // 2]
        blob = encode(data)
    table = data['by_account']['rows']
    while len(blob) > limit and table:
        del table[len(table) // 2:]
        blob = encode(data)
    return blob


def build_snapshot(workload: Workload, units: Iterable[Tuple[str, str, str]], results: Mapping[Tuple[str, str, str], UnitResult],
                   targets: Sequence[str], *, scan_id: str, scanned_at: int, duration_ms: int, mode: str,
                   admitted: Set[Tuple[str, str, str, str]], previous: Optional[Snapshot], now: float,
                   interval_seconds: Optional[int] = None, entries_unmatched: int = 0, targets_pending_role: int = 0,
                   targets_no_region: int = 0) -> Snapshot:
    """The snapshot of one workload from the unit results of a scan.

    `units` are the (target key, Region, service) triples of this workload, `targets` its target keys in scan order.
    A target is complete (every unit ran or failed without an access error), failed (an access error, which includes its
    later unreachable units) or skipped (a unit was left for lack of time). The units of a skipped or failed target are
    discarded, so a target never mixes fresh and carried data: it shows the previous scan's entry and rows flagged stale
    when the scope is unchanged and they are at most 48 hours old, else a zero entry that was never scanned."""
    scope_hash = workload.scope_hash()
    by_target: Dict[str, List[Tuple[str, str, str]]] = defaultdict(list)
    for unit in units:
        by_target[unit[0]].append(unit)

    carry = (previous is not None and previous.data is not None and previous.scope_hash == scope_hash
             and now - previous.scanned_at <= CARRY_FORWARD_SECONDS)
    # The 48 hours are the age of the entry itself (when its account was last scanned), not of the snapshot that holds it:
    # every snapshot is the previous one of the next, so a bound on the snapshot never trips while an account stays
    # unreachable. An expired entry (or one never scanned) is not carried; its target shows zeros that were never scanned.
    previous_entries = {row[C_ACCOUNT]: row for row in previous.data['by_account']['rows']
                        if row[C_SCANNED] is not None and now - row[C_SCANNED] <= CARRY_FORWARD_SECONDS} if carry else {}
    previous_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    if carry:
        for row in previous.data['rows']:
            previous_rows[row['account_id']].append(row)

    entries: List[List[Any]] = []
    rows: List[Dict[str, Any]] = []
    services: Dict[str, Dict[str, Any]] = {}
    errors_access: List[Dict[str, str]] = []
    errors_other: List[Dict[str, str]] = []
    coverage = dict.fromkeys(('targets_complete', 'targets_skipped', 'targets_carried', 'targets_never_scanned',
                              'targets_failed', 'units_error', 'units_skipped', 'units_unreachable'), 0)

    for key in targets:
        outcomes = [(unit, results.get(unit)) for unit in by_target.get(key, [])]
        statuses = [(r.status if r is not None else SKIPPED_DEADLINE) for _, r in outcomes]
        failed = any(r is not None and (r.access_error or r.status == SKIPPED_UNREACHABLE) for _, r in outcomes)
        skipped = not failed and SKIPPED_DEADLINE in statuses
        coverage['units_error'] += statuses.count(ERROR)
        coverage['units_skipped'] += statuses.count(SKIPPED_DEADLINE)
        coverage['units_unreachable'] += statuses.count(SKIPPED_UNREACHABLE)
        for unit, result in outcomes:
            if result is not None and result.status == ERROR:
                entry = {'account_id': key, 'region': unit[1], 'service': unit[2],
                         'code': result.error.code if result.error else '', 'kind': result.error.kind if result.error else ''}
                (errors_access if result.access_error else errors_other).append(entry)

        if failed or skipped:
            coverage['targets_failed' if failed else 'targets_skipped'] += 1
            old = previous_entries.get(key)
            if old is not None:
                entry = list(old)
                entry[C_STALE] = 1
                if failed:
                    entry[C_ERRORS] = statuses.count(ERROR)
                coverage['targets_carried' if entry[C_SCANNED] is not None else 'targets_never_scanned'] += 1
                rows.extend({k: v for k, v in row.items() if k != 'new'} for row in previous_rows.get(key, []))
            else:
                entry = [key, 0, 0, 0, 0, 0, 0, 0, 0.0, statuses.count(ERROR) if failed else 0, None, 1]
                coverage['targets_never_scanned'] += 1
            entries.append(entry)
            continue

        coverage['targets_complete'] += 1
        sums = dict.fromkeys(('critical', 'warning', 'watch', 'inspected', 'trackable', 'measured', 'queries'), 0)
        highest = 0.0
        for (_, region, service), result in outcomes:
            bucket = services.setdefault(service, {
                'service': service, 'critical': 0, 'warning': 0, 'watch': 0, 'inspected': 0, 'trackable': 0,
                'measured': 0, 'errors': 0, 'accounts': set()})
            bucket['accounts'].add(key)
            if result.status != OK:
                bucket['errors'] += 1
                continue
            scan = result.scan
            for name, attribute in (('inspected', 'quotas_inspected'), ('trackable', 'quotas_with_usage_source'),
                                    ('measured', 'quotas_measured'), ('queries', 'metric_queries')):
                value = int(getattr(scan, attribute, 0) or 0)
                sums[name] += value
                if name in bucket:
                    bucket[name] += value
            for candidate in getattr(scan, 'observed', ()):
                if candidate.utilization < workload.watch_threshold_pct:
                    continue
                row = _row_for(key, region, candidate, admitted)
                rows.append(row)
                band = {'ERROR': 'critical', 'WARN': 'warning', 'WATCH': 'watch'}[row['status']]
                sums[band] += 1
                bucket[band] += 1
                highest = max(highest, candidate.utilization)
        entries.append([key, sums['critical'], sums['warning'], sums['watch'], sums['inspected'], sums['trackable'],
                        sums['measured'], sums['queries'], round(highest, 2), statuses.count(ERROR), scanned_at, 0])

    entries.sort(key=entry_sort_key)
    counts, highest_all = totals_of(entries)
    ordered_rows = sorted(rows, key=row_sort_key)
    stored_rows = select_rows(rows)
    by_service = sorted(({**b, 'accounts': len(b['accounts'])} for b in services.values()),
                        key=lambda b: (-b['critical'], -b['warning'], -b['watch'], b['service']))[:MAX_BY_SERVICE]
    errors = (errors_access + errors_other)[:MAX_ERRORS]
    table = entries[:MAX_BY_ACCOUNT_STORED]
    data = {
        'v': DATA_VERSION, 'rows': stored_rows, 'rows_total': counts['critical'] + counts['warning'] + counts['watch'],
        'by_account': {'cols': list(COLUMNS), 'rows': [list(e) for e in table]}, 'by_account_total': len(entries),
        'by_service': by_service, 'errors': errors,
    }
    _fit(data)
    coverage.update(
        partial=coverage['targets_skipped'] > 0, targets_expected=len(targets), targets_pending_role=targets_pending_role,
        targets_no_region=targets_no_region, entries_unmatched=entries_unmatched, units_total=sum(len(v) for v in by_target.values()),
        errors=coverage['units_error'])
    closest = None
    if ordered_rows:
        top = ordered_rows[0]
        closest = {'account_id': top['account_id'], 'service': top['service'], 'quota_name': top['quota_name'],
                   'utilization_pct': top['utilization_pct']}
    return Snapshot(
        workload_id=workload.workload_id, scan_id=scan_id, scanned_at=int(scanned_at), duration_ms=int(duration_ms), mode=mode,
        config_revision=workload.revision, scope_hash=scope_hash, health=health_for(counts), counts=counts,
        max_utilization_pct=highest_all, coverage=coverage, data=data, by_account_rows=[list(e) for e in table], closest=closest,
        schedule_interval_seconds=interval_seconds, accounts_n=len(entries))


def _history_sk(scanned_at: float) -> str:
    return HISTORY_SK_PREFIX + datetime.fromtimestamp(scanned_at, timezone.utc).strftime('%Y%m%dT%H%MZ')


class SnapshotStore:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep):
        import os
        name = table_name or os.environ.get('STATE_TABLE', '')
        if not name:
            raise ValueError('STATE_TABLE is not configured')
        self._name = name
        self._ddb = ddb_resource or boto3.resource('dynamodb')
        self._table = self._ddb.Table(name)
        self._clock = clock
        self._sleep = sleep
        self.failures = 0           # SUMMARY writes that failed after LATEST was stored; the scanner counts the delta

    @staticmethod
    def _pk(workload_id: str) -> str:
        return SNAPSHOT_PK_PREFIX + workload_id

    @staticmethod
    def _header(snapshot: Snapshot) -> Dict[str, Any]:
        return {
            'schema_version': SCHEMA_VERSION, 'workload_id': snapshot.workload_id, 'scan_id': snapshot.scan_id,
            'scanned_at': snapshot.scanned_at, 'duration_ms': snapshot.duration_ms, 'mode': snapshot.mode,
            'config_revision': snapshot.config_revision, 'scope_hash': snapshot.scope_hash, 'health': snapshot.health,
            'counts': snapshot.counts, 'max_utilization_pct': snapshot.max_utilization_pct, 'coverage': snapshot.coverage,
            'ttl': snapshot.scanned_at + SNAPSHOT_TTL_SECONDS,
        }

    def _put_newest(self, item: Dict[str, Any], scanned_at: int) -> bool:
        """Conditional put: the newest scan wins. False when a newer (or the same) scan is already stored."""
        try:
            self._table.put_item(
                Item=to_ddb(item), ConditionExpression='attribute_not_exists(scanned_at) OR scanned_at < :this',
                ExpressionAttributeValues={':this': scanned_at})
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                return False
            raise
        return True

    def write(self, snapshot: Snapshot) -> str:
        """LATEST first, then SUMMARY, then the history point. 'superseded' when a newer scan is already stored; any
        other failure of LATEST raises, a failed SUMMARY or history write is logged. No log line holds row data."""
        pk = self._pk(snapshot.workload_id)
        blob = encode(snapshot.data)
        if len(blob) > MAX_LATEST_BYTES:
            raise ValueError('snapshot exceeds the item size cap')
        if not self._put_newest({'pk': pk, 'sk': LATEST_SK, **self._header(snapshot), 'data': blob}, snapshot.scanned_at):
            return 'superseded'
        summary = {'pk': pk, 'sk': SUMMARY_SK, **self._header(snapshot), 'schedule_interval_seconds': snapshot.schedule_interval_seconds,
                   'accounts_n': snapshot.accounts_n, 'closest': snapshot.closest,
                   'by_account_z': self._summary_blob(snapshot.by_account_rows)}
        try:
            self._put_newest(summary, snapshot.scanned_at)
        except Exception as exc:  # noqa: BLE001 - LATEST is stored; the list falls back to showing no summary
            self.failures += 1
            logger.error('workload %s: summary write failed: %s', snapshot.workload_id, type(exc).__name__)
        counts = {k: v for k, v in snapshot.counts.items() if k != 'metric_queries'}
        point = {'pk': pk, 'sk': _history_sk(snapshot.scanned_at), 'schema_version': SCHEMA_VERSION, 'counts': counts,
                 'health': snapshot.health, 'max_utilization_pct': snapshot.max_utilization_pct,
                 'partial': bool(snapshot.coverage.get('partial')), 'scanned_at': snapshot.scanned_at,
                 'ttl': snapshot.scanned_at + HISTORY_TTL_SECONDS}
        try:
            self._table.put_item(Item=to_ddb(point), ConditionExpression='attribute_not_exists(pk)')
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                logger.error('workload %s: history write failed: %s', snapshot.workload_id,
                             exc.response.get('Error', {}).get('Code'))
        except Exception as exc:  # noqa: BLE001 - a trend point is optional
            logger.error('workload %s: history write failed: %s', snapshot.workload_id, type(exc).__name__)
        return 'written'

    @staticmethod
    def _summary_blob(rows: List[List[Any]]) -> bytes:
        rows = [list(r) for r in rows[:MAX_BY_ACCOUNT_STORED]]
        blob = encode(rows)
        while len(blob) > MAX_SUMMARY_BYTES - 5_000 and rows:
            del rows[len(rows) // 2:]
            blob = encode(rows)
        return blob

    def _live(self, item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The item unless its ttl has passed: DynamoDB deletes expired items up to 48 hours late."""
        if not item or int(item.get('ttl', 0)) <= int(self._clock()):
            return None
        return item

    @staticmethod
    def _from_item(item: Dict[str, Any]) -> Snapshot:
        plain = from_ddb({k: v for k, v in item.items() if k not in ('data', 'by_account_z')})
        return Snapshot(
            workload_id=plain['workload_id'], scan_id=plain.get('scan_id', ''), scanned_at=int(plain['scanned_at']),
            duration_ms=int(plain.get('duration_ms', 0)), mode=plain.get('mode', ''),
            config_revision=int(plain.get('config_revision', 0)), scope_hash=plain.get('scope_hash', ''),
            health=plain.get('health', HEALTH_NO_DATA),
            counts={k: int(plain.get('counts', {}).get(k, 0)) for k in COUNT_KEYS},
            max_utilization_pct=float(plain.get('max_utilization_pct', 0)), coverage=dict(plain.get('coverage', {})),
            closest=plain.get('closest'), schedule_interval_seconds=plain.get('schedule_interval_seconds'),
            accounts_n=int(plain.get('accounts_n', 0)), ttl=int(plain.get('ttl', 0)))

    def latest(self, workload_id: str) -> Optional[Snapshot]:
        """The last snapshot (one consistent GetItem), None before the first scan or after its TTL. Raises
        SnapshotUnreadable when the blob cannot be decoded or has an unknown version."""
        item = self._live(self._table.get_item(Key={'pk': self._pk(workload_id), 'sk': LATEST_SK},
                                               ConsistentRead=True).get('Item'))
        if item is None:
            return None
        snapshot = self._from_item(item)
        try:
            data = decode(item['data'])
            if not isinstance(data, dict) or data.get('v') != DATA_VERSION:
                raise SnapshotUnreadable('unknown snapshot version')
        except SnapshotUnreadable:
            raise
        except (zlib.error, ValueError, KeyError, TypeError) as exc:
            raise SnapshotUnreadable('the stored snapshot cannot be decoded') from exc
        snapshot.data = data
        snapshot.by_account_rows = list(data['by_account']['rows'])
        snapshot.accounts_n = int(data.get('by_account_total', len(snapshot.by_account_rows)))
        if snapshot.closest is None and data.get('rows'):
            top = data['rows'][0]
            snapshot.closest = {'account_id': top['account_id'], 'service': top['service'],
                                'quota_name': top['quota_name'], 'utilization_pct': top['utilization_pct']}
        return snapshot

    def summaries(self, workload_ids: Sequence[str]) -> Dict[str, Snapshot]:
        """SUMMARY of each workload that has a live one: BatchGetItem per 100 keys, UnprocessedKeys retried three times
        with back-off. Ids that could not be read are absent. There is no multi-item read of LATEST, whose items can
        reach 350,000 bytes each."""
        found: Dict[str, Snapshot] = {}
        workload_ids = list(dict.fromkeys(workload_ids))      # BatchGetItem refuses duplicate keys
        for start in range(0, len(workload_ids), BATCH_KEYS):
            keys = [{'pk': self._pk(i), 'sk': SUMMARY_SK} for i in workload_ids[start:start + BATCH_KEYS]]
            for attempt in range(UNPROCESSED_RETRIES + 1):
                response = self._ddb.batch_get_item(RequestItems={self._name: {'Keys': keys}})
                for item in response.get('Responses', {}).get(self._name, []):
                    snapshot = self._summary_from_item(item)
                    if snapshot is not None:
                        found[snapshot.workload_id] = snapshot
                keys = response.get('UnprocessedKeys', {}).get(self._name, {}).get('Keys', [])
                if not keys:
                    break
                if attempt < UNPROCESSED_RETRIES:
                    self._sleep(0.05 * (attempt + 1))
            else:
                logger.warning('%d workload summaries were not returned by BatchGetItem', len(keys))
        return found

    def _summary_from_item(self, item: Dict[str, Any]) -> Optional[Snapshot]:
        live = self._live(item)
        if live is None:
            return None
        snapshot = self._from_item(live)
        try:
            snapshot.by_account_rows = [list(row) for row in decode(live['by_account_z'])]
        except (zlib.error, ValueError, KeyError, TypeError):
            logger.warning('workload %s: summary table is unreadable', snapshot.workload_id)
            return None
        return snapshot

    def history(self, workload_id: str, days: int) -> List[Dict[str, Any]]:
        """Trend points of the last `days` days, oldest first: at most min(days * 24, 720) of them."""
        days = max(1, min(int(days), 30))
        since = self._clock() - days * 86400
        response = self._table.query(
            KeyConditionExpression=Key('pk').eq(self._pk(workload_id)) & Key('sk').between(
                _history_sk(since), HISTORY_SK_PREFIX + '99999999T9999Z'),
            ScanIndexForward=False, Limit=min(days * 24, 720))
        points = [from_ddb(item) for item in response.get('Items', []) if self._live(item) is not None]
        return list(reversed(points))

    def delete(self, workload_id: str) -> None:
        """Remove LATEST and SUMMARY, each best effort; HISTORY expires by TTL (the roles have no BatchWriteItem)."""
        for sk in (LATEST_SK, SUMMARY_SK):
            try:
                self._table.delete_item(Key={'pk': self._pk(workload_id), 'sk': sk})
            except Exception as exc:  # noqa: BLE001 - orphans are invisible (every read checks the definition) and expire
                logger.warning('workload %s: could not delete %s: %s', workload_id, sk, type(exc).__name__)
