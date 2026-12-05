# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload routes: saved scopes of services, accounts and Regions with their own dashboards.

Approvers create, change and delete workloads; everyone else reads. A workload grants no account access: what a signed-in
user receives is computed from the accounts that user may use (workloads.access). Reads and writes make no model call and
do not count against the daily request cap.

Two helpers serve routes that live in other modules and are wired in by the integration step:
`prepare_scan` for POST /fleet/scan and `chat_scope` for POST /query.
"""

import functools
import logging
import os
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import workloads as workload_package
from api import deps
from api.common import audit, is_approver, require_approver
from api.http import ApiError, json_body
from audit.events import WORKLOADS_CREATED, WORKLOADS_DELETED, WORKLOADS_UPDATED
from context import RequestContext
from workloads import access, schedule, scope, services
from workloads.models import (
    MAX_ACCOUNT_ENTRIES, MAX_GROUPS, MAX_REGIONS, MAX_ROWS_RESPONSE, MAX_SERVICES, MAX_WORKLOADS, VIRTUAL_ALL_ID, WATCH_MAX,
    WATCH_MIN, WORKLOAD_ID_RE, Workload, WorkloadError, WorkloadScope, changed_fields, not_found, utc_iso, validate_payload)
from workloads.snapshot import Snapshot, SnapshotUnreadable

logger = logging.getLogger(__name__)

Result = Tuple[int, Optional[Dict[str, Any]]]

LIMITS = {'max_workloads': MAX_WORKLOADS, 'max_services': MAX_SERVICES, 'max_account_entries': MAX_ACCOUNT_ENTRIES,
          'max_regions': MAX_REGIONS, 'max_groups': MAX_GROUPS, 'watch_min': WATCH_MIN, 'watch_max': WATCH_MAX}
TREND_DAYS_DEFAULT = 7
TREND_DAYS_MAX = 30
SECONDS_PER_MONTH = 30 * 86400
GET_METRIC_DATA_USD_PER_1000 = 0.01     # the repository's own list-price assumption (docs/COST_ESTIMATE.md), not a measurement
MAX_CHAT_ACCOUNTS = 25


def to_api_error(exc: WorkloadError) -> ApiError:
    """The HTTP form of a WorkloadError: its fields and extras travel in the body."""
    extra = dict(exc.extra)
    if exc.fields:
        extra['fields'] = exc.fields
    return ApiError(exc.status, exc.code, exc.message, **extra)


def _maps_errors(handler):
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except WorkloadError as exc:
            raise to_api_error(exc) from exc
    return wrapper


def _store():
    return workload_package.workload_store()


def _snapshots():
    return workload_package.snapshot_store()


def _workload_id(params: Dict[str, str]) -> str:
    value = params.get('workload_id', '')
    if not WORKLOAD_ID_RE.match(value):
        raise ApiError(400, 'invalid_request', 'workload_id is not a valid workload id')
    return value


# ---------------------------------------------------------------------------------------------------- writes

def _details(workload: Workload) -> Dict[str, Any]:
    """The audit details of a workload write: counts and Regions, never selectors or group members."""
    return {'name': workload.name, 'services': len(workload.services), 'accounts': len(workload.accounts),
            'regions': list(workload.regions), 'watch_threshold_pct': workload.watch_threshold_pct,
            'scan_enabled': workload.scan_enabled, 'revision': workload.revision}


def _failed(ctx: RequestContext, action: str, workload_id: Optional[str], exc: WorkloadError) -> None:
    audit(ctx, action, 'error', resource={'workload_id': workload_id} if workload_id else None, error=exc.code)


def _warnings(ctx: RequestContext, workload: Workload) -> List[Dict[str, Any]]:
    """Notes for the approver who saved: service codes that Service Quotas does not list, selectors that match no
    account. They never block a save, and a check that cannot run gives no warning."""
    notes: List[Dict[str, Any]] = []
    if workload.virtual:
        return notes
    try:
        from accounts.factory import get_client_factory
        unknown = services.unknown_codes(workload.services, get_client_factory()) or []
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.warning('service code check failed: %s', type(exc).__name__)
        unknown = []
    for code in unknown:
        notes.append({'code': 'unknown_service_code', 'service_code': code,
                      'message': f'{code} is not a service code that Service Quotas lists in this Region. It is saved; '
                                 'the scan reports an error for it if it does not exist.'})
    try:
        unmatched = scope.resolve_entries(deps.account_registry(), ctx, workload.accounts, include_pending=True,
                                          cap=1).unmatched
    except Exception as exc:  # noqa: BLE001 - see docstring
        logger.warning('selector check failed: %s', type(exc).__name__)
        unmatched = ()
    for selector in unmatched:
        notes.append({'code': 'selector_matches_nothing', 'selector': selector,
                      'message': f'{selector} matches no account you can use. It is saved and follows the accounts '
                                 'that appear later.'})
    return notes


@_maps_errors
def create_workload(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'workloads.create')
    body = json_body(event)
    try:
        workload = _store().create(ctx.actor.sub, validate_payload(body))
    except WorkloadError as exc:
        _failed(ctx, WORKLOADS_CREATED, None, exc)
        raise
    audit(ctx, WORKLOADS_CREATED, 'success', resource={'workload_id': workload.workload_id}, details=_details(workload))
    return 201, {'workload': workload.public(True), 'warnings': _warnings(ctx, workload)}


@_maps_errors
def update_workload(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'workloads.update')
    workload_id = _workload_id(params)
    body = json_body(event)
    store = _store()
    try:
        payload = validate_payload(body, virtual=workload_id == VIRTUAL_ALL_ID, is_update=True)
        revision = payload.pop('revision')
        before = store.get(workload_id)
        if before is None:
            raise not_found()
        workload = store.update(ctx.actor.sub, workload_id, payload, revision)
    except WorkloadError as exc:
        _failed(ctx, WORKLOADS_UPDATED, workload_id, exc)
        raise
    audit(ctx, WORKLOADS_UPDATED, 'success', resource={'workload_id': workload_id},
          details={'changed': changed_fields(before, workload), **_details(workload)})
    return 200, {'workload': workload.public(True), 'warnings': _warnings(ctx, workload)}


@_maps_errors
def delete_workload(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'workloads.delete')
    workload_id = _workload_id(params)
    try:
        removed = _store().delete(workload_id)
    except WorkloadError as exc:
        _failed(ctx, WORKLOADS_DELETED, workload_id, exc)
        raise
    _snapshots().delete(workload_id)
    audit(ctx, WORKLOADS_DELETED, 'success', resource={'workload_id': workload_id}, details=_details(removed))
    return 200, {'workload_id': workload_id, 'removed': True}


# ----------------------------------------------------------------------------------------------------- reads

def _iso(epoch: float) -> str:
    return utc_iso(epoch)


def _age(snapshot: Snapshot, now: float) -> int:
    return max(0, int(now - snapshot.scanned_at))


def _staleness(snapshot: Snapshot, now: float, interval: Optional[int]) -> bool:
    return schedule.is_stale(_age(snapshot, now), interval or snapshot.schedule_interval_seconds)


def _summary(record: Optional[Snapshot], workload: Workload, viewer: access.Viewer, interval: Optional[int],
             now: float) -> Optional[Dict[str, Any]]:
    """The list entry for one workload, from its SUMMARY item cut down to what the viewer may use."""
    if record is None:
        return None
    seen = access.restrict_summary(record, viewer)
    return {
        'health': seen.health, 'counts': seen.counts, 'max_utilization_pct': seen.max_utilization_pct,
        'closest': seen.closest if viewer.is_approver else None, 'scanned_at': _iso(record.scanned_at),
        'age_seconds': _age(record, now), 'stale': _staleness(record, now, interval),
        'scope_changed': record.scope_hash != workload.scope_hash(), 'coverage': seen.coverage,
        'restricted': access.is_restricted(record, seen, viewer),
    }


def _scan_block(approver: bool, interval: Optional[int]) -> Optional[Dict[str, Any]]:
    try:
        state = _store().scan_state() or {}
    except Exception as exc:  # noqa: BLE001 - the list works without its footer
        logger.warning('could not read the scan state: %s', type(exc).__name__)
        return None
    block: Dict[str, Any] = {
        'schedule': os.environ.get('FLEET_SCAN_SCHEDULE') or None, 'interval_seconds': interval,
        'last_scan_at': _iso(state['scanned_at']) if state.get('scanned_at') else None}
    if approver:        # these describe the whole fleet, so a viewer must not receive them
        block.update(last_scan_truncated=bool(state.get('truncated')),
                     targets_planned=int(state.get('targets_planned', 0)),
                     targets_skipped=int(state.get('targets_skipped', 0)),
                     targets_unreachable=int(state.get('targets_unreachable', 0)))
    return block


def list_workloads(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    approver = is_approver(ctx)
    registry = deps.account_registry()
    viewer = access.build_viewer(ctx, registry, need_accounts=not approver)
    visible = [w for w in _store().list() if access.can_view(w, viewer)]
    try:
        records = _snapshots().summaries([w.workload_id for w in visible])
    except Exception as exc:  # noqa: BLE001 - definitions without summaries are still worth showing
        logger.error('could not read the workload summaries: %s', type(exc).__name__)
        records = {}
    interval = schedule.interval_seconds()
    now = time.time()
    items = []
    for workload in visible:
        counted = 0
        if not approver:
            counted = len(scope.resolve_entries(registry, ctx, workload.accounts, cap=None, index=viewer.index).ids)
        entry = workload.public(approver, accounts_visible=counted)
        entry['summary'] = _summary(records.get(workload.workload_id), workload, viewer, interval, now)
        items.append(entry)
    return 200, {'workloads': items, 'limits': dict(LIMITS), 'scan': _scan_block(approver, interval)}


def _trend_days(event: Dict[str, Any]) -> int:
    raw = (event.get('queryStringParameters') or {}).get('trend_days')
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return TREND_DAYS_DEFAULT
    return max(1, min(days, TREND_DAYS_MAX))


def _cost(snapshot: Snapshot, interval: Optional[int]) -> Dict[str, Any]:
    queries = snapshot.counts.get('metric_queries', 0)
    per_month = SECONDS_PER_MONTH / interval if interval else None
    return {'metric_queries_per_scan': queries, 'scans_per_month': round(per_month, 1) if per_month else None,
            'usd_per_month': round(queries * per_month * GET_METRIC_DATA_USD_PER_1000 / 1000, 2) if per_month else None,
            'basis': 'modelled'}


def snapshot_body(snapshot: Snapshot, workload: Workload, viewer: access.Viewer, full: bool, interval: Optional[int],
                  now: float) -> Dict[str, Any]:
    """The Snapshot object of the dashboard response, from a snapshot that `access.restrict` has already cut down."""
    data = snapshot.data or {}
    return {
        'scan_id': snapshot.scan_id, 'scanned_at': _iso(snapshot.scanned_at), 'age_seconds': _age(snapshot, now),
        'stale': _staleness(snapshot, now, interval), 'mode': snapshot.mode, 'config_revision': snapshot.config_revision,
        'scope_changed': snapshot.scope_hash != workload.scope_hash(), 'health': snapshot.health,
        'counts': snapshot.counts, 'max_utilization_pct': snapshot.max_utilization_pct, 'coverage': snapshot.coverage,
        'cost': _cost(snapshot, interval) if viewer.is_approver else None,
        'rows': list(data.get('rows', []))[:MAX_ROWS_RESPONSE], 'rows_total': data.get('rows_total', 0),
        'by_account': [access.entry_dict(e, viewer) for e in data.get('by_account', {}).get('rows', [])],
        'by_account_total': data.get('by_account_total', 0),
        'by_service': data.get('by_service') if full else None, 'errors': data.get('errors', []),
    }


def _trend(workload_id: str, days: int) -> Optional[List[Dict[str, Any]]]:
    try:
        points = _snapshots().history(workload_id, days)
    except Exception as exc:  # noqa: BLE001 - the dashboard works without its trend
        logger.error('could not read the workload history: %s', type(exc).__name__)
        return None
    return [{'ts': _iso(p['scanned_at']), 'critical': p['counts']['critical'], 'warning': p['counts']['warning'],
             'watch': p['counts']['watch'], 'max_utilization_pct': p['max_utilization_pct'],
             'partial': bool(p.get('partial'))} for p in points]


@_maps_errors
def dashboard(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    workload_id = params.get('workload_id', '')
    if not WORKLOAD_ID_RE.match(workload_id):
        raise not_found()
    registry = deps.account_registry()
    viewer = access.build_viewer(ctx, registry)
    workload = _store().get(workload_id)
    if workload is None or not access.can_view(workload, viewer):
        raise not_found()          # hidden equals unknown: the same body for both

    unreadable = False
    try:
        stored = _snapshots().latest(workload_id)
    except SnapshotUnreadable:
        stored, unreadable = None, True
    interval = schedule.interval_seconds()
    now = time.time()
    counted = len(scope.resolve_entries(registry, ctx, workload.accounts, cap=None, index=viewer.index).ids)

    snapshot = None
    full = True
    if stored is not None:
        seen, full = access.restrict(stored, viewer)
        snapshot = snapshot_body(seen, workload, viewer, full, interval, now)
    show_trend = viewer.is_approver or (stored is not None and full)
    trend = _trend(workload_id, _trend_days(event)) if show_trend else None
    body: Dict[str, Any] = {
        'workload': workload.public(viewer.is_approver, accounts_visible=counted),
        'view': {'full': full, 'accounts_visible': counted}, 'snapshot': snapshot, 'trend': trend,
        'trend_restricted': not show_trend and stored is not None, 'scan': {'interval_seconds': interval}}
    if unreadable:
        body['snapshot_unreadable'] = True
    return 200, body


# ------------------------------------------------------------------------- helpers for routes of other modules

def prepare_scan(ctx: RequestContext, body: Dict[str, Any], *, lock: bool) -> str:
    """The part of POST /fleet/scan that concerns workloads; the route is approver-only.

    Returns the workload id to scan ('' for a full scan). A malformed id is 400 invalid_request and an id the store does not
    have is 404 workload_not_found, both before anything is invoked. With `lock` (an asynchronous scan, which could
    otherwise be queued over and over) a second request for the same target within two minutes is 409
    scan_already_requested."""
    value = body.get('workload_id')
    if value in (None, ''):
        workload_id = ''
    elif isinstance(value, str) and WORKLOAD_ID_RE.match(value):
        workload_id = value
    else:
        raise ApiError(400, 'invalid_request', 'workload_id is not a valid workload id')
    if not (workload_id or lock):
        return workload_id          # a full scan run inline needs nothing from the store
    store = _store()
    if workload_id and store.get(workload_id) is None:
        raise to_api_error(not_found())
    if lock and not store.acquire_request_lock(workload_id or 'full'):
        raise ApiError(409, 'scan_already_requested',
                       'A scan of this target was requested a moment ago. Wait for it to finish.')
    return workload_id


def release_scan_request(workload_id: str) -> None:
    """Give back the request lock of POST /fleet/scan when the scanner could not be started, so that the next click is not
    answered with scan_already_requested for a scan that never began. Never raises."""
    try:
        _store().release_request_lock(workload_id or 'full')
    except Exception as exc:  # noqa: BLE001 - the lock expires by itself
        logger.warning('could not release the scan request lock: %s', type(exc).__name__)


def chat_scope(ctx: RequestContext, body: Dict[str, Any], accounts: Sequence[str], regions: Sequence[str]
               ) -> Tuple[Optional[WorkloadScope], List[str], List[str]]:
    """The workload part of POST /query: the scope, and the accounts and Regions the agent works in.

    No workload_id leaves everything as it was. A hidden or unknown workload is 404. Accounts named in the request are
    intersected with the workload's accessible accounts (none left is 400); without any the agent receives the workload's
    accounts when there are at most 25, else none (the note carries the count). Regions are the request's, else the workload's."""
    value = body.get('workload_id')
    if value in (None, ''):
        return None, list(accounts), list(regions)
    if not isinstance(value, str) or not WORKLOAD_ID_RE.match(value):
        raise ApiError(400, 'invalid_request', 'workload_id is not a valid workload id')
    try:
        found = scope.for_request(ctx, value, store=_store(), registry=deps.account_registry())
    except WorkloadError as exc:
        raise to_api_error(exc) from exc
    in_scope = set(found.accounts_in_scope)
    if accounts:
        chosen = [a for a in dict.fromkeys('self' if a == '' else a for a in accounts) if a in in_scope]
        if not chosen:
            raise ApiError(400, 'invalid_request', 'None of the selected accounts are part of this workload.')
    else:
        chosen = list(found.accounts_in_scope) if len(found.accounts_in_scope) <= MAX_CHAT_ACCOUNTS else []
    return found, chosen, list(regions) or list(found.regions)
