# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Scheduled fleet scan: the 'it watches for you' path.

For every active registered account (and the hub) in every configured Region the scan
detects quotas at or above WARN, drops findings still inside their cooldown, makes ONE
summarizing model call (bounded per day), sends the summary through the notifier plug-ins
and audits the outcome. Model spend is therefore a few calls a day however many quotas
are close to their limits.

Workload mode. Without ad-hoc event keys the scan runs the UNION of the scopes of all enabled workloads
once: each (account, Region, service) unit is read a single time and its result is sliced per workload into a snapshot
for the workload dashboards. Model calls, the per-quota cooldown, the daily cap and the notifiers stay per quota, never
per workload. The scan is built for fleets it cannot finish in one run:

  * a full scan starts at the account where the last one ran out of time (`next_cursor`), the hub always first, and
    saves that cursor before anything else can fail;
  * everything after detection is sequential, so detection stops TAIL_RESERVE_MS early; the deduper only sees the first
    MAX_ADMIT_CANDIDATES findings; trend and model steps need TAIL_OPTIONAL_MIN_MS left; notification and the audit
    record are never skipped;
  * an unreachable account (role removed) never pins the cursor and never makes a scan "truncated";
  * a run lock makes scans single-writer even without reserved concurrency.

A call with `service_codes`, `account_ids` or `regions` keeps the ad-hoc behaviour of earlier releases and writes no snapshot.
"""

import contextvars
import itertools
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from accounts.factory import get_client_factory
from accounts.models import (
    HUB_ACCOUNT_ID, HUB_ADDRESSES, HUB_ALIAS, SCAN_ACTOR_SUB, STATUS_DISABLED, STATUS_PENDING_ROLE)
from audit import AuditWriter
from catalog import default_regions, default_service_codes, service_name
from context import Actor, RequestContext, reset_current_context, set_current_context
from dedupe import SKIPPED_COOLDOWN, SKIPPED_DAILY_CAP, ProactiveDeduper
from observability import emit_metric
from plugins.base import Finding
from plugins.registry import PluginRegistry
from validation import ResponseSanitizer
from workloads import schedule
from workloads.models import WORKLOAD_ID_RE, Workload, virtual_all
from workloads.scope import Resolved, ScanResolver
from workloads.snapshot import (
    ERROR, OK, SKIPPED_DEADLINE, SKIPPED_UNREACHABLE, SnapshotUnreadable, UnitError, UnitResult, build_snapshot)

from . import detect, predict
from .budget import ModelBudget, max_per_day
from .summary import StrandsSummarizer, Summarizer, SummaryResult, plain_summary, resolve_model_id, scan_model_error

logger = logging.getLogger(__name__)

ACTION_SCAN_COMPLETED = 'fleet.scan_completed'
ACTION_FINDING = 'fleet.finding'
MAX_WORKERS = 8
# ListServiceQuotas allows 10 calls a second per account and Region. At most this many units read one account in one Region
# at the same time: with all eight workers on one of them, a single page that takes 250 ms offers 32 calls a second.
MAX_UNITS_PER_ACCOUNT_REGION = 2
# A unit may use the time up to this share of the guard before the end: the guard is what the steps after the detection need
# (150 s in workload mode), and a unit that started just before it must not eat into them.
UNIT_TAIL_KEEP_RATIO = 0.6
MIN_REMAINING_MS = 60_000          # a scheduled ad-hoc scan stops starting work when less than this is left
SYNC_MIN_REMAINING_MS = 2_000      # the API's inline scan has a short wall-clock budget instead
TAIL_RESERVE_MS = 150_000          # a workload-mode scan stops starting work this early: the steps after it are sequential
TAIL_OPTIONAL_MIN_MS = 60_000      # trend predictions and the model call need this much time left
MAX_ADMIT_CANDIDATES = 300         # the deduper sees at most this many findings per scan (about 25 ms each)
MAX_COOLDOWN_LOOKUPS = 3_000       # findings whose cooldown is read before the window is chosen (100 per read)
MAX_PREDICTIONS = 10
MAX_RECORDED_ERRORS = 25
MAX_SKIPPED_SAMPLE = 25
MAX_WORKLOADS_AUDITED = 50
MAX_FINDING_WORKLOADS = 3
TREND_NOTE_MAX_DAYS = 30
HEALTH_LETTER = {'CRITICAL': 'C', 'WARNING': 'W', 'HEALTHY': 'H', 'NO_DATA': 'N'}
_CORRELATION_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
_LEGACY_KEYS = ('service_codes', 'account_ids', 'regions')


@dataclass(frozen=True)
class Target:
    account_id: str      # what findings and cooldown keys show; the hub's real id when known
    client_account: str  # what ClientFactory expects: '' selects the hub, never the hub's real id
    alias: str
    regions: tuple

    @property
    def is_hub(self) -> bool:
        return not self.client_account

    @property
    def key(self) -> str:
        """Unique per credential path: a registered account with the hub's id is a different target."""
        return self.client_account or HUB_ACCOUNT_ID


@dataclass
class _Found:
    target: Target
    region: str
    candidate: detect.Candidate


@dataclass
class _Totals:
    quotas_inspected: int = 0
    metric_queries: int = 0               # usage-metric series read from CloudWatch, shared units counted once
    tasks_skipped_deadline: int = 0       # left for lack of time: these make a scan truncated
    tasks_skipped_unreachable: int = 0    # the account could not be assumed: never truncation
    found: List[_Found] = field(default_factory=list)
    errors: List[Dict[str, str]] = field(default_factory=list)
    error_count: int = 0


@dataclass
class _ScopePlan:
    workload: Workload
    regions_by_key: Dict[str, Tuple[str, ...]]     # the in-scope targets and their Regions, in scan order
    unmatched: int = 0
    pending_role: int = 0
    no_region: int = 0

    def units(self) -> List[Tuple[str, str, str]]:
        return [(key, region, service) for key, regions in self.regions_by_key.items() for region in regions
                for service in self.workload.services]

    def contains(self, key: str, region: str, service: str) -> bool:
        return region in self.regions_by_key.get(key, ()) and service in self.workload.services


@dataclass
class _Plan:
    scopes: List[_ScopePlan]
    targets: List[Target]                           # the union, in the order they are scanned
    regions: Dict[str, Tuple[str, ...]]             # target key -> Regions to scan
    needed: Dict[Tuple[str, str], List[str]]        # (target key, Region) -> services, alphabetical
    observe_pct: Optional[float]
    persist: bool
    rotate: bool


@dataclass
class _Run:
    """Counters of one scan that several steps add to."""
    workload_errors: int = 0
    snapshots_written: int = 0
    snapshots_superseded: int = 0
    snapshots_failed: int = 0
    workloads: List[Dict[str, Any]] = field(default_factory=list)


def summarize_withheld(summary: str, withheld: int) -> str:
    """The summary with a sentence that says how many findings this scan left for the following ones.

    A finding is held back when the daily limit of notifications is reached or when it did not fit the window of the scan;
    the following scans announce it (the one waiting longest goes first), and the dashboards list every finding. Without
    the sentence the notification would read as complete."""
    if withheld <= 0:
        return summary
    noun = 'finding is' if withheld == 1 else 'findings are'
    sentence = (f'{withheld} more {noun} waiting for the daily limit of notifications and will be announced by the next '
                'scans; the dashboard lists all of them.')
    return f'{summary} {sentence}'.strip()


def _describe(exc: BaseException) -> str:
    return f'{type(exc).__name__}: {exc}'[:200]


def _is_account_access_error(exc: BaseException) -> bool:
    return hasattr(exc, 'account_id') and hasattr(exc, 'reason')


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, 'response', None)
    code = response.get('Error', {}).get('Code', '') if isinstance(response, dict) else ''
    return str(code)[:64]


class FleetScanner:
    def __init__(self, *, factory: Any, registry: PluginRegistry, deduper: Any, audit: Any,
                 budget: ModelBudget, summarizer_factory: Callable[[], Summarizer],
                 hub_account_id: str = '', audit_top_n: int = 10, clock: Callable[[], float] = time.time,
                 min_remaining_ms: int = MIN_REMAINING_MS, workloads: Any = None, snapshots: Any = None,
                 resolver: Optional[Callable[..., Resolved]] = None, interval_seconds: Optional[int] = None):
        self._factory = factory
        self._registry = registry
        self._deduper = deduper
        self._audit = audit
        self._budget = budget
        self._summarizer_factory = summarizer_factory
        self._hub_account_id = hub_account_id
        self._audit_top_n = audit_top_n
        self._clock = clock
        self.min_remaining_ms = min_remaining_ms
        self.inline = False            # set by the handler for the API's inline scan, which has a short budget of its own
        self._workloads = workloads
        self._snapshots = snapshots
        self._resolver = resolver
        self._interval_seconds = interval_seconds

    # -------------------------------------------------------------------------------------------- run lock

    def is_legacy(self, event: Dict[str, Any]) -> bool:
        """An ad-hoc call (legacy event keys) or a scanner without workload storage keeps today's behaviour."""
        return self._workloads is None or any(event.get(key) for key in _LEGACY_KEYS)

    def acquire_run_lock(self, scan_id: str) -> bool:
        return self._workloads.acquire_scan_lock(scan_id)

    def release_run_lock(self, scan_id: str) -> None:
        try:
            self._workloads.release_scan_lock(scan_id)
        except Exception:  # noqa: BLE001 - the lock expires by itself
            logger.warning('could not release the scan lock')

    # ------------------------------------------------------------------------------------------------- run

    def run(self, ctx: Any, *, service_codes: Sequence[str] = (), account_ids: Sequence[str] = (),
            regions: Sequence[str] = (), remaining_ms: Optional[Callable[[], int]] = None,
            requested_by: str = '', workload_id: str = '') -> Dict[str, Any]:
        started = self._clock()
        mode = 'manual' if requested_by else 'scheduled'
        legacy = self._workloads is None or bool(service_codes or account_ids or regions)
        if legacy and workload_id:
            raise ValueError('workload_id cannot be combined with service_codes, account_ids or regions')
        state = _Run()
        providers = self._registry.usage_providers()

        if legacy:
            services = list(service_codes) or default_service_codes()
            targets = self._targets(ctx, account_ids, regions)
            plan = _Plan(scopes=[], targets=targets, regions={t.key: t.regions for t in targets},
                         needed={(t.key, r): services for t in targets for r in t.regions},
                         observe_pct=None, persist=False, rotate=False)
            guard_ms = self.min_remaining_ms
        else:
            plan = self._plan(ctx, workload_id, state)
            services = sorted({s for services in plan.needed.values() for s in services})
            guard_ms = self.min_remaining_ms if self.inline else max(self.min_remaining_ms, TAIL_RESERVE_MS)

        results, totals = self._execute(plan, providers, remaining_ms, guard_ms)
        outcomes = _target_outcomes(plan.targets, results)
        skipped_targets = [t for t in plan.targets if outcomes[t.key] == 'skipped']
        unreachable_targets = [t for t in plan.targets if outcomes[t.key] == 'failed']
        completed = len(plan.targets) - len(skipped_targets) - len(unreachable_targets)
        next_cursor = next((t.key for t in skipped_targets if not t.is_hub), '')

        if plan.rotate:
            # The cursor moves before anything below can run out of time or fail: a scan that loses its whole tail
            # still makes progress, and the next one does not repeat the same accounts.
            self._save_state(ctx, started, mode, next_cursor, totals, plan.targets, completed, skipped_targets,
                             unreachable_targets, state)

        admitted, skipped, overflow = self._dedupe(totals)
        admitted_keys = {(f.target.key, f.region, f.candidate.service_code, f.candidate.quota_code) for f in admitted}

        if plan.persist:
            self._write_snapshots(plan, results, admitted_keys, ctx, started, mode, state)
            if plan.rotate:     # the same state again, now with the number of snapshots written
                self._save_state(ctx, started, mode, next_cursor, totals, plan.targets, completed, skipped_targets,
                                 unreachable_targets, state)

        # Trend predictions and the model call are optional: below the time they need, the plain summary goes out.
        optional_ok = self._optional_steps_fit(plan, remaining_ms)
        tail_cut = bool(admitted) and not optional_ok
        try:
            findings = self._to_findings(ctx, admitted, plan.scopes, with_trends=optional_ok)
            if optional_ok:
                summary, model_result, model_note, model_error = self._summarize(findings)
            else:
                summary, model_result, model_note, model_error = (
                    plain_summary(findings) if findings else '', None,
                    'time budget; plain summary sent' if findings else 'no new findings', None)
            deliveries = self._notify(findings, summarize_withheld(summary, skipped.get(SKIPPED_DAILY_CAP, 0) + overflow))
        except Exception:
            # Nothing was sent: give the cooldown back so the async retry (or the next scan) alerts.
            self._release(admitted)
            raise
        # Release only when delivery was attempted and every notifier failed. With no notifier configured nothing
        # was attempted (a deliberate setup), and releasing would repeat the model call on every scan.
        undelivered = bool(admitted) and bool(deliveries) and not any(d['delivered'] for d in deliveries)
        released = self._release(admitted) if undelivered else 0

        result = {
            'correlation_id': ctx.correlation_id,
            'accounts_scanned': len(plan.targets),
            'regions_scanned': sum(len(regions) for regions in plan.regions.values()),
            'services': len(services),
            'quotas_inspected': totals.quotas_inspected,
            'metric_queries': totals.metric_queries,
            'candidates': len(totals.found),
            'new_findings': len(findings),
            'skipped_cooldown': skipped.get('cooldown', 0),
            'skipped_daily_cap': skipped.get('daily_cap', 0),
            'model_called': model_result is not None,
            'model_note': model_note,
            'model_error': model_error,
            'notifications': deliveries,
            'released_for_retry': released,
            'errors': totals.error_count,
            'truncated': totals.tasks_skipped_deadline > 0,
            'duration_ms': int((self._clock() - started) * 1000),
            'tasks_total': len(results),
            'targets_planned': len(plan.targets),
            'targets_completed': completed,
            'targets_skipped': len(skipped_targets),
            'targets_unreachable': len(unreachable_targets),
            'skipped_overflow': overflow,
            'tail_cut': tail_cut,
            'skipped_target_sample': [t.key for t in skipped_targets][:MAX_SKIPPED_SAMPLE],
            'next_cursor': next_cursor,
            'workloads': state.workloads[:MAX_WORKLOADS_AUDITED],
            'snapshots_written': state.snapshots_written,
            'snapshots_superseded': state.snapshots_superseded,
            'snapshots_failed': state.snapshots_failed,
            'workload_errors': state.workload_errors,
        }
        self._record_audit(ctx, result, findings, model_result, totals, requested_by)
        logger.info('fleet scan %s: %s', ctx.correlation_id,
                    {k: v for k, v in result.items() if k not in ('notifications', 'skipped_target_sample', 'workloads')})
        self._emit_metrics(result, plan.persist)
        return result

    # ------------------------------------------------------------------------------------------------ plan

    def _list_targets(self, ctx: Any) -> Tuple[List[Target], Dict[str, str]]:
        """Scannable targets (hub first as listed) and the status of every listed account by target key.

        Disabled accounts and accounts still waiting for their spoke role are not scanned; 'error' accounts are, so a
        transient failure heals on the next run."""
        targets: List[Target] = []
        statuses: Dict[str, str] = {}
        hub_listed = False
        for view in self._factory.accounts_for_ctx(ctx):
            is_hub = not getattr(view, 'role_arn', '')
            hub_listed = hub_listed or is_hub
            status = getattr(view, 'status', 'active')
            target = Target((self._hub_account_id or HUB_ACCOUNT_ID) if is_hub else view.account_id,
                            '' if is_hub else view.account_id,
                            getattr(view, 'alias', ''), tuple(getattr(view, 'regions', None) or default_regions()))
            statuses[target.key] = status
            if status not in (STATUS_DISABLED, STATUS_PENDING_ROLE):
                targets.append(target)
        if not hub_listed:
            targets.append(Target(self._hub_account_id or HUB_ACCOUNT_ID, '', HUB_ALIAS, tuple(default_regions())))
        return targets, statuses

    def _targets(self, ctx: Any, account_ids: Sequence[str], region_filter: Sequence[str]) -> List[Target]:
        targets, _ = self._list_targets(ctx)
        if account_ids:
            wanted = set(account_ids)
            targets = [t for t in targets if t.account_id in wanted or (t.is_hub and wanted & set(HUB_ADDRESSES))]
        if region_filter:
            targets = [Target(t.account_id, t.client_account, t.alias,
                              tuple(r for r in t.regions if r in set(region_filter))) for t in targets]
        return [t for t in targets if t.regions]

    def _plan(self, ctx: Any, workload_id: str, state: _Run) -> _Plan:
        targets_all, statuses = self._list_targets(ctx)
        by_key = {t.key: t for t in targets_all}
        try:
            known = self._workloads.list()
        except Exception as exc:  # noqa: BLE001 - without definitions the scan still covers everything it always did
            logger.error('could not read the workload definitions: %s', type(exc).__name__)
            state.workload_errors += 1
            known = [virtual_all()]
        if workload_id:
            chosen = [w for w in known if w.workload_id == workload_id]
            if not chosen:
                raise ValueError('unknown workload')
        else:
            chosen = [w for w in known if w.scan_enabled]
        rotate = not workload_id

        resolver = self._resolver or ScanResolver(getattr(self._factory, 'registry', None), ctx)
        scopes: List[_ScopePlan] = []
        for workload in chosen:
            live = resolver(ctx, workload.accounts, include_pending=False)
            with_pending = resolver(ctx, workload.accounts, include_pending=True)
            waiting = {i for i in with_pending.ids if statuses.get(i) == STATUS_PENDING_ROLE}
            regions_by_key: Dict[str, Tuple[str, ...]] = {}
            no_region = 0
            for key in live.ids:
                target = by_key.get(key)
                if target is None:
                    continue
                regions = tuple(r for r in target.regions if r in set(workload.regions)) if workload.regions else target.regions
                if regions:
                    regions_by_key[key] = regions
                else:
                    no_region += 1
            scopes.append(_ScopePlan(workload, regions_by_key, unmatched=len(with_pending.unmatched),
                                     pending_role=len(waiting), no_region=no_region))

        needed: Dict[Tuple[str, str], Set[str]] = {}
        for scope_plan in scopes:
            for key, regions in scope_plan.regions_by_key.items():
                for region in regions:
                    needed.setdefault((key, region), set()).update(scope_plan.workload.services)
        union = [by_key[key] for key in dict.fromkeys(k for scope_plan in scopes for k in scope_plan.regions_by_key)]
        cursor = self._read_cursor(state) if rotate else ''
        order = _rotate(union, cursor)
        regions = {t.key: tuple(r for r in t.regions if (t.key, r) in needed) for t in order}
        return _Plan(
            scopes=scopes, targets=order, regions=regions,
            needed={key: sorted(services) for key, services in needed.items()},
            observe_pct=min((s.workload.watch_threshold_pct for s in scopes), default=None),
            persist=True, rotate=rotate)

    def _read_cursor(self, state: _Run) -> str:
        try:
            saved = self._workloads.scan_state()
        except Exception as exc:  # noqa: BLE001 - start from the beginning rather than fail the scan
            logger.error('could not read the scan cursor: %s', type(exc).__name__)
            state.workload_errors += 1
            return ''
        return str((saved or {}).get('next_cursor') or '')

    # --------------------------------------------------------------------------------------------- detection

    def _execute(self, plan: _Plan, providers: List[Any], remaining_ms: Optional[Callable[[], int]],
                 guard_ms: int) -> Tuple[Dict[Tuple[str, str, str], UnitResult], _Totals]:
        totals = _Totals()
        results: Dict[Tuple[str, str, str], UnitResult] = {}
        unreachable: set = set()
        slots = {(target.key, region): threading.BoundedSemaphore(MAX_UNITS_PER_ACCOUNT_REGION)
                 for target in plan.targets for region in plan.regions[target.key]}
        keep_ms = int(guard_ms * UNIT_TAIL_KEEP_RATIO)

        def scan(target: Target, region: str, service: str) -> Tuple[UnitResult, str]:
            with slots[(target.key, region)]:
                if target.key in unreachable:
                    return UnitResult(SKIPPED_UNREACHABLE), ''
                deadline = None
                if remaining_ms is not None:
                    left = remaining_ms()
                    if left < guard_ms:
                        return UnitResult(SKIPPED_DEADLINE), ''
                    # The unit stops with the guard's share of the tail still left, whatever its own budget would allow.
                    deadline = time.monotonic() + max(0, left - keep_ms) / 1000.0
                try:
                    return UnitResult(OK, scan=detect.scan_service(
                        self._factory, providers, client_account=target.client_account,
                        account_id=target.account_id, region=region, service_code=service,
                        observe_pct=plan.observe_pct, deadline=deadline)), ''
                except Exception as exc:  # noqa: BLE001 - one failing service must not stop the scan
                    access = _is_account_access_error(exc)
                    if access:
                        unreachable.add(target.key)
                    return UnitResult(ERROR, error=UnitError(_error_code(exc), type(exc).__name__), access_error=access), _describe(exc)

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            jobs = [(target, region, service,
                     pool.submit(contextvars.copy_context().run, scan, target, region, service))
                    for target, region, service in job_order(plan, MAX_WORKERS)]
            for target, region, service, future in jobs:
                outcome, text = future.result()
                results[(target.key, region, service)] = outcome
                if outcome.status == SKIPPED_DEADLINE:
                    totals.tasks_skipped_deadline += 1
                elif outcome.status == SKIPPED_UNREACHABLE:
                    totals.tasks_skipped_unreachable += 1
                elif outcome.status == ERROR:
                    totals.error_count += 1
                    if len(totals.errors) < MAX_RECORDED_ERRORS:
                        totals.errors.append({'account_id': target.account_id, 'region': region,
                                              'service_code': service, 'error': text})
                else:
                    totals.quotas_inspected += outcome.scan.quotas_inspected
                    totals.metric_queries += getattr(outcome.scan, 'metric_queries', 0)
                    totals.found.extend(_Found(target, region, c) for c in outcome.scan.candidates)
        return results, totals

    # --------------------------------------------------------------------------------------- state, snapshots

    def _save_state(self, ctx: Any, started: float, mode: str, next_cursor: str, totals: _Totals, targets: List[Target],
                    completed: int, skipped: List[Target], unreachable: List[Target], state: _Run) -> None:
        try:
            self._workloads.put_scan_state({
                'next_cursor': next_cursor, 'scan_id': ctx.correlation_id, 'scanned_at': int(started), 'mode': mode,
                'truncated': totals.tasks_skipped_deadline > 0, 'targets_planned': len(targets),
                'targets_completed': completed, 'targets_skipped': len(skipped), 'targets_unreachable': len(unreachable),
                'workloads_written': state.snapshots_written})
        except Exception as exc:  # noqa: BLE001 - the scan result and the alerts matter more than its bookkeeping
            logger.error('could not save the scan state: %s', type(exc).__name__)
            state.workload_errors += 1

    def _write_snapshots(self, plan: _Plan, results: Dict[Tuple[str, str, str], UnitResult],
                         admitted_keys: Set[Tuple[str, str, str, str]], ctx: Any, started: float, mode: str,
                         state: _Run) -> None:
        """One snapshot per scope, one scope at a time so that only one previous snapshot is in memory. A failure
        counts but never fails the scan or blocks notification."""
        for scope_plan in plan.scopes:
            workload = scope_plan.workload
            snapshot = previous = None
            try:
                try:
                    previous = self._snapshots.latest(workload.workload_id)
                except SnapshotUnreadable:
                    previous = None          # the new snapshot replaces the unreadable one
                snapshot = build_snapshot(
                    workload, scope_plan.units(), results, list(scope_plan.regions_by_key), scan_id=ctx.correlation_id,
                    scanned_at=int(started), duration_ms=int((self._clock() - started) * 1000), mode=mode,
                    admitted=admitted_keys, previous=previous, now=self._clock(), interval_seconds=self._interval_seconds,
                    entries_unmatched=scope_plan.unmatched, targets_pending_role=scope_plan.pending_role,
                    targets_no_region=scope_plan.no_region)
                failures_before = getattr(self._snapshots, 'failures', 0)
                outcome = self._snapshots.write(snapshot)
                if outcome == 'written':
                    state.snapshots_written += 1
                else:
                    state.snapshots_superseded += 1
                state.snapshots_failed += getattr(self._snapshots, 'failures', 0) - failures_before
                state.workloads.append({
                    'id': workload.workload_id, 'h': HEALTH_LETTER.get(snapshot.health, 'N'),
                    'c': snapshot.counts['critical'], 'w': snapshot.counts['warning'], 't': snapshot.counts['watch'],
                    'p': int(bool(snapshot.coverage.get('partial')))})
            except Exception as exc:  # noqa: BLE001 - see docstring; the message can hold item data, so only the type is logged
                state.snapshots_failed += 1
                logger.error('snapshot of workload %s failed: %s', workload.workload_id, type(exc).__name__)
            finally:
                del snapshot, previous

    def _optional_steps_fit(self, plan: _Plan, remaining_ms: Optional[Callable[[], int]]) -> bool:
        if not plan.persist or remaining_ms is None:
            return True               # an ad-hoc scan has no tail budget; a scan without a clock cannot run out
        needed = SYNC_MIN_REMAINING_MS if self.inline else TAIL_OPTIONAL_MIN_MS
        return remaining_ms() >= needed

    # -------------------------------------------------------------------------------------------- findings

    def _window(self, ranked: List[_Found], totals: _Totals) -> Tuple[List[_Found], int, int]:
        """(the findings to offer the deduper, how many a running cooldown holds, how many are left out of the window).

        The window is filled with findings that can be announced: a read-only look at the cooldown rows drops the ones in their
        cooldown first (a finding is announced once a day, so after a day or two the top of the ranking is all cooldown and the
        findings below it would never be reached). Errors go first, and within a severity the finding that was announced
        longest ago, or never, so that a daily cap that is reached moves down the list on the following days instead of
        announcing the same findings again. Without the look (a deduper that has none, or a failed read) the ranking is the plain
        one: severity, then utilization."""
        look = getattr(self._deduper, 'cooldown_states', None)
        if look is None or not ranked:
            return ranked[:MAX_ADMIT_CANDIDATES], 0, max(0, len(ranked) - MAX_ADMIT_CANDIDATES)
        examined = ranked[:MAX_COOLDOWN_LOOKUPS]
        try:
            states = look([(f.target.account_id, f.region, f.candidate.service_code, f.candidate.quota_code,
                            f.candidate.severity) for f in examined])
        except Exception as exc:  # noqa: BLE001 - the deduper still decides at admission; only the choice of the window is lost
            totals.error_count += 1
            if len(totals.errors) < MAX_RECORDED_ERRORS:
                totals.errors.append({'account_id': '', 'region': '', 'service_code': '',
                                      'error': f'dedupe: cooldown look: {_describe(exc)}'})
            return ranked[:MAX_ADMIT_CANDIDATES], 0, max(0, len(ranked) - MAX_ADMIT_CANDIDATES)

        def state_of(found: _Found) -> Any:
            return states.get((found.target.account_id, found.region, found.candidate.service_code,
                               found.candidate.quota_code))

        waiting = [f for f in examined if not (state_of(f) and state_of(f).held)]
        held = len(examined) - len(waiting)
        waiting.sort(key=lambda f: (f.candidate.severity != 'ERROR', state_of(f).last_admitted if state_of(f) else 0,
                                    -f.candidate.utilization))
        window = waiting[:MAX_ADMIT_CANDIDATES]
        return window, held, len(waiting) - len(window) + (len(ranked) - len(examined))

    def _dedupe(self, totals: _Totals) -> Tuple[List[_Found], Dict[str, int], int]:
        ranked = sorted(totals.found, key=lambda f: (f.candidate.severity != 'ERROR', -f.candidate.utilization))
        window, held, overflow = self._window(ranked, totals)
        admitted: List[_Found] = []
        skipped: Dict[str, int] = {SKIPPED_COOLDOWN: held} if held else {}
        slots = self._slots_left(totals)
        for position, found in enumerate(window):
            if slots == 0:
                # The daily limit is used up: nothing more is offered. Offering the rest would write a cooldown row for each
                # finding and delete it again, and the delete takes the memory of when it was last announced with it.
                skipped[SKIPPED_DAILY_CAP] = skipped.get(SKIPPED_DAILY_CAP, 0) + len(window) - position
                break
            candidate = found.candidate
            try:
                admission = self._deduper.admit(found.target.account_id, found.region,
                                                candidate.service_code, candidate.quota_code, candidate.severity)
            except Exception as exc:  # noqa: BLE001 - without dedupe state, stay silent rather than flood
                totals.error_count += 1
                if len(totals.errors) < MAX_RECORDED_ERRORS:
                    totals.errors.append({'account_id': found.target.account_id, 'region': found.region,
                                          'service_code': candidate.service_code,
                                          'error': f'dedupe: {_describe(exc)}'})
                continue
            if admission.allowed:
                admitted.append(found)
                slots = None if slots is None else slots - 1
            else:
                skipped[admission.reason] = skipped.get(admission.reason, 0) + 1
        return admitted, skipped, overflow

    def _slots_left(self, totals: _Totals) -> Optional[int]:
        """How many findings the daily limit still allows, or None when the deduper cannot say (it then decides per offer)."""
        look = getattr(self._deduper, 'daily_slots_left', None)
        if look is None:
            return None
        try:
            return int(look())
        except Exception as exc:  # noqa: BLE001 - the deduper still enforces the limit at every offer
            logger.warning('could not read the daily notification limit: %s', _describe(exc))
            return None

    def _to_findings(self, ctx: Any, admitted: List[_Found], scopes: List[_ScopePlan], with_trends: bool = True
                     ) -> List[Finding]:
        trends = self._trends(admitted) if with_trends else {}
        findings = []
        for index, found in enumerate(admitted):
            c = found.candidate
            summary = f'{c.quota_name}: {c.usage:g} of {c.limit:g} {c.unit} used ({c.utilization:.1f}%).'
            days = trends.get(index)
            if days is not None and days <= TREND_NOTE_MAX_DAYS:
                summary += f' At the current trend it reaches the limit in about {days:g} days.'
            names = tuple(s.workload.name for s in scopes
                          if not s.workload.virtual and s.contains(found.target.key, found.region, c.service_code)
                          )[:MAX_FINDING_WORKLOADS]
            findings.append(Finding(
                severity=c.severity, title=f'{service_name(c.service_code)}: {c.quota_name}', summary=summary,
                account_id=found.target.account_id, region=found.region, service_code=c.service_code,
                quota_code=c.quota_code, utilization=c.utilization, correlation_id=ctx.correlation_id,
                links=(f'https://{found.region}.console.aws.amazon.com/servicequotas/home/services/'
                       f'{c.service_code}/quotas/{c.quota_code}',), workloads=names))
        return findings

    def _trends(self, admitted: List[_Found]) -> Dict[int, Optional[float]]:
        trends: Dict[int, Optional[float]] = {}
        for index, found in enumerate(admitted[:MAX_PREDICTIONS]):
            if not found.candidate.usage_metric:
                continue
            try:
                cloudwatch = self._factory.client('cloudwatch', account_id=found.target.client_account,
                                                  region=found.region)
                trends[index] = predict.predict_days(cloudwatch, found.candidate)
            except Exception as exc:  # noqa: BLE001 - a missing trend only drops one sentence
                logger.warning('trend prediction failed for %s: %s', found.candidate.quota_code, _describe(exc))
        return trends

    def _summarize(self, findings: List[Finding]) -> Tuple[str, Optional[SummaryResult], str, Optional[Dict[str, str]]]:
        """One model call at most; plain text when none is left in today's budget or it fails.

        The fourth value is {reason, bedrock_error_code} for a failure the Bedrock classifier recognises, else None. A
        failed call gives its slot back, so one bad model setting does not use up the day's summaries."""
        if not findings:
            return '', None, 'no new findings', None
        if not self._budget.try_consume():
            return plain_summary(findings), None, 'daily model budget used; plain summary sent', None
        try:
            result: SummaryResult = self._summarizer_factory().summarize(findings)
        except Exception as exc:  # noqa: BLE001 - alerts must go out even when the model call fails
            logger.warning('summarizing model call failed: %s', _describe(exc))
            self._refund()
            error = scan_model_error(exc)     # {reason, bedrock_error_code}; also an unusable scan model id (ModelConfigError)
            if error is not None:
                return plain_summary(findings), None, f"model call failed ({error['reason']}); plain summary sent", error
            return plain_summary(findings), None, f'model call failed ({type(exc).__name__}); plain summary sent', None
        return result.text, result, 'model summary', None

    def _refund(self) -> None:
        try:
            self._budget.refund()
        except Exception:  # noqa: BLE001 - refund never raises by contract; a fake or a future change must not break the alert
            logger.warning('could not refund the model budget')

    def _notify(self, findings: List[Finding], summary: str) -> List[Dict[str, Any]]:
        if not findings:
            return []
        # Plug-ins receive the summary after the same masking as the chat answer: keys and the account id inside an ARN.
        summary = ResponseSanitizer.sanitize_text(summary, mask_account_ids=False)
        deliveries = []
        for notifier in self._registry.notifiers():
            outcome = notifier.notify(findings, summary)
            deliveries.append({'notifier': notifier.name, 'delivered': outcome.delivered, 'detail': outcome.detail})
        return deliveries

    def _release(self, admitted: List[_Found]) -> int:
        """Give back the cooldown and daily slot of findings that were admitted but never delivered."""
        released = 0
        for found in admitted:
            c = found.candidate
            try:
                self._deduper.release(found.target.account_id, found.region, c.service_code, c.quota_code)
                released += 1
            except Exception as exc:  # noqa: BLE001 - best effort; the worst case is the old 24 h silence
                logger.warning('could not release cooldown for %s: %s', c.quota_code, _describe(exc))
        return released

    # -------------------------------------------------------------------------------------------- reporting

    def record_failure(self, ctx: Any, exc: BaseException) -> None:
        """Audit a scan that died before completing, so a silent schedule failure leaves a trace."""
        self._audit.record(ctx, ACTION_SCAN_COMPLETED, outcome='error', error=type(exc).__name__,
                           details={'completed': False})

    def record_refused(self, ctx: Any, reason: str, requested_by: str = '') -> None:
        """Audit a scan that did not run because another one holds the run lock."""
        self._audit.record(ctx, ACTION_SCAN_COMPLETED, outcome='refused',
                           details={'skipped': reason, 'requested_by': requested_by})

    def _record_audit(self, ctx: Any, result: Dict[str, Any], findings: List[Finding],
                      model_result: Optional[SummaryResult], totals: _Totals, requested_by: str) -> None:
        model = None
        if model_result is not None:
            model = {'model_id': model_result.model_id, 'input_tokens': model_result.input_tokens,
                     'output_tokens': model_result.output_tokens,
                     'cache_read_tokens': model_result.cache_read_tokens,
                     'cache_write_tokens': model_result.cache_write_tokens}
        failed_everything = totals.error_count > 0 and totals.quotas_inspected == 0
        not_delivered = bool(result['notifications']) and not any(d['delivered'] for d in result['notifications']) \
            and result['new_findings'] > 0
        details = {k: v for k, v in result.items() if k not in ('correlation_id', 'duration_ms')}
        details['requested_by'] = requested_by
        details['error_samples'] = totals.errors
        error = 'every service scan failed' if failed_everything else (
            'no notification was delivered' if not_delivered else None)
        self._audit.record(ctx, ACTION_SCAN_COMPLETED, outcome='error' if error else 'success',
                           details=details, model=model, latency_ms=result['duration_ms'], error=error)
        for finding in findings[:self._audit_top_n]:
            self._audit.record(
                ctx, ACTION_FINDING, outcome='success',
                resource={'account_id': finding.account_id, 'region': finding.region,
                          'service_code': finding.service_code, 'quota_code': finding.quota_code},
                details={'severity': finding.severity, 'utilization': finding.utilization, 'title': finding.title})

    @staticmethod
    def _emit_metrics(result: Dict[str, Any], persisted: bool) -> None:
        """One point per scan, no dimensions; emitted last so that a failure above leaves them out."""
        emit_metric('FleetScanTruncated', 1 if result['truncated'] else 0, 'Count')
        emit_metric('FleetScanTargetsPlanned', result['targets_planned'], 'Count')
        emit_metric('FleetScanTargetsSkipped', result['targets_skipped'], 'Count')
        emit_metric('FleetScanTargetsUnreachable', result['targets_unreachable'], 'Count')
        if persisted:
            emit_metric('WorkloadSnapshotsWritten', result['snapshots_written'], 'Count')
            emit_metric('WorkloadSnapshotsFailed', result['snapshots_failed'], 'Count')


def job_order(plan: _Plan, width: int) -> List[Tuple[Target, str, str]]:
    """The (target, Region, service) units in the order they are handed to the workers.

    The units of an account and Region (a group) are read from one service-quotas endpoint with one rate limit, and the
    workers take the next unit as soon as they are free. Listing the groups one after the other would put every worker on
    the same group at the start of the scan. So the groups are taken `width` at a time, in the order of the plan, and inside
    such a chunk one service of each group goes in turn: the first `width` units belong to `width` different groups. A chunk
    is finished before the next begins, which keeps the progress of the scan where the rotation cursor expects it: the
    groups of the first chunks are complete when time runs out, and the cursor is the first group that is not."""
    groups = [(target, region, plan.needed[(target.key, region)]) for target in plan.targets
              for region in plan.regions[target.key]]
    jobs: List[Tuple[Target, str, str]] = []
    for start in range(0, len(groups), max(1, width)):
        chunk = groups[start:start + max(1, width)]
        for round_of_services in itertools.zip_longest(*[services for _, _, services in chunk]):
            jobs.extend((target, region, service) for (target, region, _), service in zip(chunk, round_of_services)
                        if service is not None)
    return jobs


def _target_outcomes(targets: Sequence[Target], results: Dict[Tuple[str, str, str], UnitResult]) -> Dict[str, str]:
    """Per target: 'failed' (an access error, which includes its unreachable units), 'skipped' (a unit was left for
    lack of time and nothing failed) or 'complete'."""
    outcomes = {t.key: 'complete' for t in targets}
    for (key, _region, _service), unit in results.items():
        if unit.access_error or unit.status == SKIPPED_UNREACHABLE:
            outcomes[key] = 'failed'
        elif unit.status == SKIPPED_DEADLINE and outcomes.get(key) == 'complete':
            outcomes[key] = 'skipped'
    return outcomes


def _rotate(targets: List[Target], cursor: str) -> List[Target]:
    """The hub first, outside the rotation; the others sorted by key and started at the first key >= the cursor."""
    hub = [t for t in targets if t.is_hub]
    rest = sorted((t for t in targets if not t.is_hub), key=lambda t: t.key)
    start = next((i for i, t in enumerate(rest) if t.key >= cursor), 0) if cursor else 0
    return hub + rest[start:] + rest[:start]


def system_context(event: Dict[str, Any], lambda_context: Any) -> Any:
    """Synthetic request context for the scan: an approver-level system actor, so the factory sees every account."""
    candidate = event.get('correlation_id') or event.get('id')
    correlation_id = candidate if isinstance(candidate, str) and _CORRELATION_RE.match(candidate) else str(uuid.uuid4())
    actor = Actor(sub=SCAN_ACTOR_SUB, username='fleet-scan', email='',
                  groups=(os.environ.get('INCREASE_APPROVER_GROUP', 'quota-approvers'),),
                  source_ip='', user_agent_hash='')
    return RequestContext(
        correlation_id=correlation_id, request_id=str(getattr(lambda_context, 'aws_request_id', '') or ''),
        actor=actor, method='SCAN', path='/fleet/scan', session_id=str(uuid.uuid4()),
        started_at=time.time(), account_id='', region=default_regions()[0])


def build_scanner() -> FleetScanner:
    import workloads

    factory = get_client_factory()
    return FleetScanner(
        factory=factory, registry=PluginRegistry.from_env(), deduper=ProactiveDeduper(scope='FLEET'), audit=AuditWriter(),
        budget=ModelBudget(factory.client('dynamodb'), os.environ['STATE_TABLE'], max_per_day()),
        summarizer_factory=lambda: StrandsSummarizer(resolve_model_id()),
        hub_account_id=os.environ.get('HUB_ACCOUNT_ID', ''),
        audit_top_n=_env_positive('FLEET_AUDIT_TOP_N', 10), workloads=workloads.workload_store(),
        snapshots=workloads.snapshot_store(), interval_seconds=schedule.interval_seconds())


def _env_positive(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ''))
    except ValueError:
        return default
    return value if value > 0 else default


def _requested_workload(event: Dict[str, Any]) -> str:
    value = event.get('workload_id')
    if value in (None, ''):
        return ''
    if not isinstance(value, str) or not WORKLOAD_ID_RE.match(value):
        raise ValueError('workload_id is not a valid workload id')
    return value


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Lambda entry point. Optional event keys: service_codes, account_ids, regions (an ad-hoc scan: no snapshot),
    workload_id (scan one workload; the cursor stays), correlation_id, requested_by, max_duration_ms (an inline scan from
    the API: stop starting work after this long instead of using the Lambda's own remaining time).

    A workload-mode scan takes the run lock first: when another scan holds it this one returns
    {'skipped': 'scan_running'} without doing anything."""
    event = event or {}
    if event.get('multi_account_quota_agent_action') == 'model_probe' and 'httpMethod' not in event:
        from agent import model_probe
        return model_probe.handle({**event, 'model': event.get('model') or 'scan'}, context)
    ctx = system_context(event, context)
    scanner = build_scanner()
    remaining = getattr(context, 'get_remaining_time_in_millis', None)
    max_duration_ms = _positive_int(event.get('max_duration_ms'))
    if max_duration_ms:
        started = time.monotonic()
        lambda_remaining = remaining

        def remaining() -> int:  # noqa: F811 - deliberately wraps the Lambda's clock with the inline budget
            left = max_duration_ms - int((time.monotonic() - started) * 1000)
            return min(left, lambda_remaining()) if lambda_remaining else left
        scanner.min_remaining_ms = SYNC_MIN_REMAINING_MS
        scanner.inline = True
    token = set_current_context(ctx)
    lock_held = False
    try:
        workload_id = _requested_workload(event)
        requested_by = str(event.get('requested_by') or '')
        if not scanner.is_legacy(event):
            if not scanner.acquire_run_lock(ctx.correlation_id):
                scanner.record_refused(ctx, 'scan_running', requested_by)
                return {'skipped': 'scan_running', 'correlation_id': ctx.correlation_id}
            lock_held = True
        return scanner.run(
            ctx, service_codes=event.get('service_codes') or (), account_ids=event.get('account_ids') or (),
            regions=event.get('regions') or (), remaining_ms=remaining, requested_by=requested_by,
            workload_id=workload_id)
    except Exception as exc:
        scanner.record_failure(ctx, exc)
        raise
    finally:
        if lock_held:
            scanner.release_run_lock(ctx.correlation_id)
        reset_current_context(token)


def _positive_int(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0
