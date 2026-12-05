# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload definitions and scan state in the state table.

Items (pk, sk, string keys; the table's TTL attribute is `ttl`):

    WORKLOAD / W#<workload_id>     the definition of a custom workload (no ttl)
    WORKLOAD / W#all               the override of the virtual workload: scan_enabled, watch_threshold_pct, revision
    WLSCAN   / STATE               where the next full scan starts and what the last one covered (ttl 7 days)
    WLSCAN   / LOCK                the run lock of a scan (numeric ttl compared with the clock)
    WLSCAN   / REQUEST#<id|full>   the request lock of POST /fleet/scan (numeric ttl compared with the clock)

The store issues only Query, GetItem, PutItem and DeleteItem: the roles of both Lambdas have no Scan and no
BatchWriteItem, and a test pins the set of operations.
"""

import logging
import os
import time
from dataclasses import replace
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from workloads.models import (
    CONFIG_PK, CONFIG_SK_PREFIX, MAX_WORKLOADS, SCHEMA_VERSION, VIRTUAL_ALL_ID, Workload, WorkloadError, new_workload_id,
    not_found, utc_iso, virtual_all)

logger = logging.getLogger(__name__)

SCAN_PK = 'WLSCAN'
STATE_SK = 'STATE'
LOCK_SK = 'LOCK'
REQUEST_SK_PREFIX = 'REQUEST#'
SCAN_REQUEST_LOCK_SECONDS = 120
SCAN_LOCK_SECONDS = 900
STATE_TTL_SECONDS = 7 * 86400
ID_ATTEMPTS = 3
_CONDITION_FAILED = 'ConditionalCheckFailedException'


def _is_condition_failure(exc: ClientError) -> bool:
    return exc.response.get('Error', {}).get('Code') == _CONDITION_FAILED


def to_ddb(value: Any) -> Any:
    """Plain Python values for the DynamoDB resource API: floats become Decimal(str(x)), None is dropped by callers."""
    if isinstance(value, bool) or value is None or isinstance(value, (int, str, bytes, Decimal)):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {str(k): to_ddb(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [to_ddb(v) for v in value]
    return str(value)


def from_ddb(value: Any) -> Any:
    """Decimal back to int or float, recursively."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_ddb(v) for v in value]
    return value


class WorkloadStore:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time):
        name = table_name or os.environ.get('STATE_TABLE', '')
        if not name:
            raise ValueError('STATE_TABLE is not configured')
        self._table = (ddb_resource or boto3.resource('dynamodb')).Table(name)
        self._clock = clock

    # ------------------------------------------------------------------------------------------- definitions

    @staticmethod
    def _key(workload_id: str) -> Dict[str, str]:
        return {'pk': CONFIG_PK, 'sk': CONFIG_SK_PREFIX + workload_id}

    def _query_config(self, **extra: Any) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {'KeyConditionExpression': Key('pk').eq(CONFIG_PK), 'ConsistentRead': True, **extra}
        while True:
            page = self._table.query(**kwargs)
            items.extend(page.get('Items', []))
            if not page.get('LastEvaluatedKey'):
                return items
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']

    def list(self) -> List[Workload]:
        """The virtual workload (override folded in) first, then the custom workloads by name."""
        override: Optional[Dict[str, Any]] = None
        custom: List[Workload] = []
        for item in self._query_config():
            if item.get('sk') == CONFIG_SK_PREFIX + VIRTUAL_ALL_ID:
                override = from_ddb(item)
            elif item.get('workload_id'):
                custom.append(Workload.from_item(from_ddb(item)))
        custom.sort(key=lambda w: (w.name.lower(), w.workload_id))
        return [virtual_all(override)] + custom

    def get(self, workload_id: str) -> Optional[Workload]:
        """One workload by id (consistent read); the virtual one always exists."""
        item = self._table.get_item(Key=self._key(workload_id), ConsistentRead=True).get('Item')
        if workload_id == VIRTUAL_ALL_ID:
            return virtual_all(from_ddb(item) if item else None)
        return Workload.from_item(from_ddb(item)) if item else None

    def _names(self) -> Dict[str, str]:
        """workload_id to name of every custom workload. The virtual override is filtered on the non-key attribute
        workload_id: a DynamoDB filter expression may not name a key attribute."""
        items = self._query_config(
            ProjectionExpression='workload_id, #n', FilterExpression='workload_id <> :all',
            ExpressionAttributeNames={'#n': 'name'}, ExpressionAttributeValues={':all': VIRTUAL_ALL_ID})
        return {str(item['workload_id']): str(item.get('name') or '') for item in items}

    def create(self, sub: str, payload: Dict[str, Any]) -> Workload:
        """Store a new custom workload (revision 1). The count and the name checks can race by one under simultaneous
        creates; that is accepted and documented."""
        names = self._names()
        if len(names) >= MAX_WORKLOADS:
            raise WorkloadError(409, 'workload_limit_reached', f'At most {MAX_WORKLOADS} workloads can be saved.',
                                limit=MAX_WORKLOADS)
        if payload['name'].lower() in {n.lower() for n in names.values()}:
            raise WorkloadError(409, 'workload_name_taken', 'A workload with this name already exists.')
        now = utc_iso(self._clock())
        for _ in range(ID_ATTEMPTS):
            workload = Workload.from_payload(
                new_workload_id(payload['name']), payload, revision=1, created_at=now, created_by=sub,
                updated_at=now, updated_by=sub)
            try:
                self._table.put_item(Item=to_ddb(workload.to_item()),
                                     ConditionExpression='attribute_not_exists(pk) AND attribute_not_exists(sk)')
            except ClientError as exc:
                if not _is_condition_failure(exc):
                    raise
                continue
            return workload
        raise RuntimeError('could not allocate a workload id')

    def update(self, sub: str, workload_id: str, payload: Dict[str, Any], expected_revision: int) -> Workload:
        """Replace a workload if its revision is still `expected_revision`. The virtual workload takes only
        scan_enabled and watch_threshold_pct; fields the payload leaves out keep their value."""
        current = self.get(workload_id)
        if current is None:
            raise not_found()
        if current.revision != expected_revision:
            raise WorkloadError(409, 'revision_conflict', 'The workload was changed by someone else.',
                                current_revision=current.revision)
        now = utc_iso(self._clock())
        if current.virtual:
            updated = replace(current, revision=current.revision + 1, updated_at=now, updated_by=sub,
                              **{k: payload[k] for k in ('scan_enabled', 'watch_threshold_pct') if k in payload})
            item = {'pk': CONFIG_PK, 'sk': CONFIG_SK_PREFIX + VIRTUAL_ALL_ID, 'schema_version': SCHEMA_VERSION,
                    'workload_id': VIRTUAL_ALL_ID, 'scan_enabled': updated.scan_enabled,
                    'watch_threshold_pct': updated.watch_threshold_pct, 'revision': updated.revision,
                    'updated_at': now, 'updated_by': sub}
            condition = ('attribute_not_exists(pk)' if current.revision == 0 else 'revision = :expected')
        else:
            clash = [wid for wid, name in self._names().items()
                     if wid != workload_id and name.lower() == payload['name'].lower()]
            if clash:
                raise WorkloadError(409, 'workload_name_taken', 'A workload with this name already exists.')
            updated = Workload.from_payload(
                workload_id, payload, revision=current.revision + 1, created_at=current.created_at,
                created_by=current.created_by, updated_at=now, updated_by=sub)
            item, condition = updated.to_item(), 'revision = :expected'
        kwargs: Dict[str, Any] = {'Item': to_ddb(item), 'ConditionExpression': condition}
        if ':expected' in condition:
            kwargs['ExpressionAttributeValues'] = {':expected': expected_revision}
        try:
            self._table.put_item(**kwargs)
        except ClientError as exc:
            if not _is_condition_failure(exc):
                raise
            latest = self.get(workload_id)
            if latest is None:
                raise not_found() from exc
            raise WorkloadError(409, 'revision_conflict', 'The workload was changed by someone else.',
                                current_revision=latest.revision) from exc
        return updated

    def delete(self, workload_id: str) -> Workload:
        """Remove the definition and return it. Snapshots are the SnapshotStore's: LATEST and SUMMARY are deleted
        there, HISTORY expires by TTL."""
        if workload_id == VIRTUAL_ALL_ID:
            raise WorkloadError(400, 'workload_protected', 'The All accounts workload cannot be deleted.')
        try:
            old = self._table.delete_item(Key=self._key(workload_id), ConditionExpression='attribute_exists(pk)',
                                          ReturnValues='ALL_OLD').get('Attributes')
        except ClientError as exc:
            if _is_condition_failure(exc):
                raise not_found() from exc
            raise
        return Workload.from_item(from_ddb(old))

    # ------------------------------------------------------------------------------------------------ scan state

    def scan_state(self) -> Optional[Dict[str, Any]]:
        item = self._table.get_item(Key={'pk': SCAN_PK, 'sk': STATE_SK}, ConsistentRead=True).get('Item')
        return from_ddb(item) if item else None

    def put_scan_state(self, state: Dict[str, Any]) -> None:
        """Write the whole state item (a PutItem; the store issues no UpdateItem)."""
        item = {**{k: v for k, v in state.items() if k not in ('pk', 'sk', 'ttl')}, 'pk': SCAN_PK, 'sk': STATE_SK,
                'schema_version': SCHEMA_VERSION, 'ttl': int(self._clock()) + STATE_TTL_SECONDS}
        self._table.put_item(Item=to_ddb(item))

    # ------------------------------------------------------------------------------------------------------ locks

    def _acquire(self, sk: str, ttl_seconds: int, **attributes: Any) -> bool:
        """Conditional PutItem: free when absent or when its numeric ttl is in the past (TTL deletion lags by up to
        48 hours, so the clock decides)."""
        now = int(self._clock())
        try:
            self._table.put_item(
                Item={'pk': SCAN_PK, 'sk': sk, 'ttl': now + ttl_seconds, **attributes},
                ConditionExpression='attribute_not_exists(pk) OR #ttl < :now',
                ExpressionAttributeNames={'#ttl': 'ttl'}, ExpressionAttributeValues={':now': now})
        except ClientError as exc:
            if _is_condition_failure(exc):
                return False
            raise
        return True

    def acquire_request_lock(self, key: str, ttl_seconds: int = SCAN_REQUEST_LOCK_SECONDS) -> bool:
        """The lock of POST /fleet/scan for one target: a workload id, or 'full' for the whole fleet."""
        return self._acquire(REQUEST_SK_PREFIX + (key or 'full'), ttl_seconds)

    def release_request_lock(self, key: str) -> None:
        """Give back the request lock of a request that started no scan (the invoke failed). Never raises: the lock
        expires by itself after SCAN_REQUEST_LOCK_SECONDS."""
        try:
            self._table.delete_item(Key={'pk': SCAN_PK, 'sk': REQUEST_SK_PREFIX + (key or 'full')})
        except Exception as exc:  # noqa: BLE001 - see docstring
            logger.warning('could not release the scan request lock: %s', type(exc).__name__)

    def acquire_scan_lock(self, scan_id: str, ttl_seconds: int = SCAN_LOCK_SECONDS) -> bool:
        return self._acquire(LOCK_SK, ttl_seconds, scan_id=scan_id)

    def release_scan_lock(self, scan_id: str) -> None:
        """Delete the run lock if it is still this scan's (the ttl covers a killed run). Never raises."""
        try:
            self._table.delete_item(Key={'pk': SCAN_PK, 'sk': LOCK_SK}, ConditionExpression='scan_id = :id',
                                    ExpressionAttributeValues={':id': scan_id})
        except ClientError as exc:
            if not _is_condition_failure(exc):
                logger.warning('could not release the scan lock: %s', exc.response.get('Error', {}).get('Code'))
        except Exception as exc:  # noqa: BLE001 - a failed release is covered by the lock's own expiry
            logger.warning('could not release the scan lock: %s', type(exc).__name__)
