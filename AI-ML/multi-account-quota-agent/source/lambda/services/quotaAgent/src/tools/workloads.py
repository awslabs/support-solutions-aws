# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tools: the numbers of the last scan, per workload. They read stored snapshots and call no AWS API.

A workload is a saved scope of services, accounts and Regions with its own dashboard. These tools answer from the last
scheduled scan (the data may be hours old) and return only what the signed-in user may see: the accounts they may use,
cut down exactly as the console cuts them."""

import logging
import time
from typing import Any, Dict, List, Optional

from strands import tool

import workloads as workload_package
from accounts import authz
from accounts.factory import get_client_factory
from workloads import access, schedule
from workloads.models import WORKLOAD_ID_RE, WorkloadError, not_found, utc_iso
from workloads.snapshot import C_ACCOUNT, C_CRITICAL, C_MAX, C_SCANNED, C_STALE, C_WARNING, C_WATCH, SnapshotUnreadable

from ._common import dumps, error_json

logger = logging.getLogger(__name__)

MAX_TOP_N = 50
BY_ACCOUNT_LIMIT = 10
BY_SERVICE_LIMIT = 10
TREND_DAYS = 7


def _age(scanned_at: int) -> int:
    return max(0, int(time.time() - scanned_at))


UNAVAILABLE = ('unavailable', 'The workload data could not be read right now. Try again shortly.')


def _visible(ctx: Any, registry: Any, store: Any):
    viewer = access.build_viewer(ctx, registry)
    return viewer, [w for w in store.list() if access.can_view(w, viewer)]


@tool
def list_workloads() -> str:
    """List the workloads you can see, each with its health and counts from the last scan.

    A workload is a saved scope of services, accounts and Regions with its own dashboard. The numbers come from the last
    scheduled scan, not from a live read.

    Returns:
        JSON with the workloads (id, name, health, counts, scan time, stale flag). A workload without a scan has health NO_DATA.
    """
    ctx = authz.current_context()
    try:
        registry = get_client_factory().registry
        store, snapshots = workload_package.workload_store(), workload_package.snapshot_store()
        viewer, visible = _visible(ctx, registry, store)
        records = snapshots.summaries([w.workload_id for w in visible])
    except Exception as exc:  # noqa: BLE001 - the model gets a plain answer instead of a stack trace
        logger.error('list_workloads failed: %s', type(exc).__name__)
        return error_json(*UNAVAILABLE)
    interval = schedule.interval_seconds()
    rows: List[Dict[str, Any]] = []
    for workload in visible:
        record = records.get(workload.workload_id)
        if record is None:
            rows.append({'workload_id': workload.workload_id, 'name': workload.name, 'health': 'NO_DATA', 'counts': None,
                         'scanned_at': None, 'stale': False})
            continue
        seen = access.restrict_summary(record, viewer)
        rows.append({'workload_id': workload.workload_id, 'name': workload.name, 'health': seen.health,
                     'counts': seen.counts, 'scanned_at': utc_iso(record.scanned_at),
                     'stale': schedule.is_stale(_age(record.scanned_at), interval or record.schedule_interval_seconds)})
    return dumps({'count': len(rows), 'workloads': rows})


@tool
def workload_overview(workload_id: str, include_trend: bool = False, top_n: int = 10) -> str:
    """Show the last scan of one workload: health, counts, the closest quotas, the worst accounts and services.

    The data is from the last scheduled scan and can be hours old. For fresh values follow up with quota_health_summary or
    scan_live_quotas using the account and Region of the quota.

    Args:
        workload_id: The workload id from list_workloads.
        include_trend: Add the counts of the last 7 days (only when you may use every account of the workload).
        top_n: Number of closest quotas to return, 1 to 50. Default 10.

    Returns:
        JSON with health, counts, coverage, closest quotas, worst accounts, services, trend and a note on how fresh the data is.
    """
    if not isinstance(workload_id, str) or not WORKLOAD_ID_RE.match(workload_id):
        return error_json('invalid_workload_id', 'workload_id must be an id from list_workloads.')
    if not isinstance(top_n, int) or isinstance(top_n, bool) or not 1 <= top_n <= MAX_TOP_N:
        return error_json('invalid_top_n', f'top_n must be between 1 and {MAX_TOP_N}.')
    ctx = authz.current_context()
    try:
        registry = get_client_factory().registry
        store, snapshots = workload_package.workload_store(), workload_package.snapshot_store()
        workload = store.get(workload_id)
        viewer = access.build_viewer(ctx, registry)
        if workload is None or not access.can_view(workload, viewer):
            raise not_found()
        try:
            stored = snapshots.latest(workload_id)
        except SnapshotUnreadable:
            stored = None
    except WorkloadError as exc:
        return error_json(exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001 - see list_workloads
        logger.error('workload_overview failed: %s', type(exc).__name__)
        return error_json(*UNAVAILABLE)
    if stored is None:
        return dumps({'workload_id': workload_id, 'name': workload.name, 'data_state': 'NO_SNAPSHOT', 'health': 'NO_DATA',
                      'note': 'No scan of this workload is stored yet, or it has expired. The next scheduled scan creates '
                              'one. For live values use quota_health_summary or scan_live_quotas.'})
    seen, full = access.restrict(stored, viewer)
    interval = schedule.interval_seconds()
    age = _age(seen.scanned_at)
    stale = schedule.is_stale(age, interval or seen.schedule_interval_seconds)
    data = seen.data or {}
    table = data.get('by_account', {}).get('rows', [])
    worst = [{'account_id': e[C_ACCOUNT], 'alias': access.alias_for(e[C_ACCOUNT], viewer), 'critical': e[C_CRITICAL],
              'warning': e[C_WARNING], 'watch': e[C_WATCH], 'max_pct': e[C_MAX],
              'scanned_at': utc_iso(e[C_SCANNED]) if e[C_SCANNED] else None, 'stale': bool(e[C_STALE])}
             for e in table[:BY_ACCOUNT_LIMIT]]
    trend: Optional[List[Dict[str, Any]]] = None
    if include_trend and (viewer.is_approver or full):
        try:
            trend = [{'ts': utc_iso(p['scanned_at']), 'critical': p['counts']['critical'],
                      'warning': p['counts']['warning'], 'watch': p['counts']['watch']}
                     for p in snapshots.history(workload_id, TREND_DAYS)]
        except Exception as exc:  # noqa: BLE001 - the overview works without its trend
            logger.warning('workload trend unavailable: %s', type(exc).__name__)
    notes = [f'These numbers are from the scan {age // 60} minutes ago, not live. For fresh values use '
             'quota_health_summary or scan_live_quotas with the account and Region of the quota.']
    if stale:
        notes.append('The scan is older than the schedule suggests; treat the numbers with care.')
    if seen.scope_hash != workload.scope_hash():
        notes.append('The workload was changed after this scan, so the numbers describe the earlier scope.')
    if not viewer.is_approver and not full:
        notes.append('You may use only some of the accounts of this workload; the numbers cover those accounts.')
    return dumps({
        'workload_id': workload_id, 'name': workload.name, 'data_state': 'SNAPSHOT', 'scanned_at': utc_iso(seen.scanned_at),
        'age_seconds': age, 'stale': stale, 'scope_changed': seen.scope_hash != workload.scope_hash(),
        'health': seen.health, 'counts': seen.counts, 'coverage': seen.coverage,
        'closest': [dict(row, account_alias=access.alias_for(row['account_id'], viewer)) for row in data.get('rows', [])[:top_n]],
        'by_account': worst, 'by_service': data.get('by_service', [])[:BY_SERVICE_LIMIT] if full else None,
        'trend': trend, 'note': ' '.join(notes)})
