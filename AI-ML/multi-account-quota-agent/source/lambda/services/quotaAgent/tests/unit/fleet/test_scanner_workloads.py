# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The union scan of the workloads: plan, rotation, tail budget, locks, snapshots and findings."""

import json
import threading
import time
import types
from collections import Counter
from typing import Any, Dict, List, Optional

import pytest

from accounts.models import AccountAccessError
from fleet import scanner as scanner_module
from fleet.scanner import FleetScanner
from plugins import PluginRegistry
from plugins.formatting import finding_line
from tests.unit.fleet import fakes
from tests.unit.fleet.fakes import (HUB, SPOKE, FakeAdmission, FakeAudit, FakeBudget, FakeDeduper, FakeFactory,
                                    RecordingNotifier, RecordingSummarizer, World, quota, spoke_view)
from tests.unit.workloads.helpers import Clock as TimeClock
from workloads import snapshot as snap
from workloads.models import Workload, virtual_all
from workloads.snapshot import SnapshotStore
from workloads.store import WorkloadStore

NOTIFIER = 'module:tests.unit.fleet.fakes:RecordingNotifier'
CORRELATION = 'corr-0001-scan'
OTHER = '555566667777'
BIG = 10 ** 9


def context():
    return scanner_module.system_context({'correlation_id': CORRELATION}, None)


@pytest.fixture(autouse=True)
def _clean_deliveries():
    RecordingNotifier.DELIVERIES.clear()
    yield
    RecordingNotifier.DELIVERIES.clear()


def wl(name: str, services=('ec2',), accounts=('*',), *, level: int = 60, enabled: bool = True, regions=(),
       groups=()) -> Workload:
    slug = name.lower().replace(' ', '-')
    return Workload(workload_id=f'{slug}-ab12', name=name, services=tuple(services), accounts=tuple(accounts),
                    regions=tuple(regions), allowed_groups=tuple(groups), watch_threshold_pct=level,
                    scan_enabled=enabled, revision=1, created_at='2026-10-13T08:00:00Z', created_by='sub-alice',
                    updated_at='2026-10-13T08:00:00Z', updated_by='sub-alice')


NO_ALL = virtual_all({'scan_enabled': False, 'revision': 1})


class Events:
    """A shared log that the fakes below write to, so that tests can assert the order of the scan's steps."""

    def __init__(self):
        self.items: List[str] = []

    def add(self, name: str) -> None:
        self.items.append(name)


class MemoryStore:
    """An in-memory WorkloadStore double: definitions, scan state and the run lock."""

    def __init__(self, workloads, events: Optional[Events] = None, list_error: Optional[Exception] = None):
        self.workloads = list(workloads)
        self.events = events or Events()
        self.list_error = list_error
        self.state: Optional[Dict[str, Any]] = None
        self.states: List[Dict[str, Any]] = []
        self.locked: Optional[str] = None
        self.lock_calls: List[str] = []

    def list(self):
        if self.list_error:
            raise self.list_error
        return list(self.workloads)

    def scan_state(self):
        return self.state

    def put_scan_state(self, state):
        self.events.add('state')
        self.state = dict(state)
        self.states.append(dict(state))

    def acquire_scan_lock(self, scan_id):
        self.lock_calls.append(scan_id)
        if self.locked:
            return False
        self.locked = scan_id
        return True

    def release_scan_lock(self, scan_id):
        if self.locked == scan_id:
            self.locked = None


class MemorySnapshots:
    def __init__(self, events: Optional[Events] = None, fail: Optional[Exception] = None):
        self.events = events or Events()
        self.fail = fail
        self.written: Dict[str, snap.Snapshot] = {}
        self.writes: List[str] = []
        self.failures = 0

    def latest(self, workload_id):
        return self.written.get(workload_id)

    def write(self, snapshot):
        self.events.add('snapshot')
        if self.fail:
            raise self.fail
        self.writes.append(snapshot.workload_id)
        self.written[snapshot.workload_id] = snapshot
        return 'written'


def standard_world(accounts=(SPOKE,), services=('ec2',), with_watch=False) -> World:
    """The hub and the given accounts, each with L-WARN 85, L-OK 10 and L-ERR 96 percent in every service."""
    world = World()
    world.accounts = [fakes.hub_view()] + [spoke_view(a, alias=f'acct {a[-4:]}') for a in accounts]
    for key in [''] + list(accounts):
        for service in services:
            items = [quota('L-WARN', name='Running vCPUs', metric='m-warn'), quota('L-OK', metric='m-ok'),
                     quota('L-ERR', name='Elastic IPs', metric='m-err')]
            if with_watch:
                items.append(quota('L-WATCH', name='Roughly two thirds', metric='m-watch'))
            world.quotas[(key, 'us-east-1', service)] = items
    world.current.update({'m-warn': [85.0], 'm-ok': [10.0], 'm-err': [96.0], 'm-watch': [65.0]})
    return world


def build(world, workloads, *, snapshots=None, store=None, deduper=None, budget=None, summarizer=None, plugins=(NOTIFIER,),
          audit=None, resolver=None, events=None, interval=10800, clock=None):
    audit = audit or FakeAudit()
    summarizer = summarizer or RecordingSummarizer()
    events = events or Events()
    store = store or MemoryStore(workloads, events)
    snapshots = snapshots if snapshots is not None else MemorySnapshots(events)
    scanner = FleetScanner(
        factory=FakeFactory(world), registry=PluginRegistry.from_config([{'id': p} for p in plugins]),
        deduper=deduper or FakeDeduper(), audit=audit, budget=budget or FakeBudget([True]),
        summarizer_factory=lambda: summarizer, hub_account_id=HUB, audit_top_n=10, workloads=store, snapshots=snapshots,
        resolver=resolver, interval_seconds=interval, **({'clock': clock} if clock else {}))
    return scanner, store, snapshots, audit, summarizer


WEB = {'name': 'Web', 'description': '', 'services': ['ec2'], 'accounts': ['*'], 'regions': [], 'allowed_groups': [],
       'watch_threshold_pct': 60, 'scan_enabled': True}


def real_stores(ddb, clock=None):
    """Stores on moto with the virtual workload switched off and one workload, Web, over every account."""
    store, snapshots = WorkloadStore('qs-state', ddb, **({'clock': clock} if clock else {})), SnapshotStore(
        'qs-state', ddb, **({'clock': clock} if clock else {}))
    store.update('sub-alice', 'all', {'scan_enabled': False}, 0)
    return store, snapshots, store.create('sub-alice', dict(WEB))


def run(scanner, **kwargs):
    return scanner.run(context(), **kwargs)


def sole(audit, action='fleet.scan_completed'):
    [event] = audit.of(action)
    return event


class BudgetClock:
    """remaining_ms that allows `calls` unit starts, then reports `after` milliseconds left."""

    def __init__(self, calls: int, after: int = 0):
        self.calls, self.after, self.count = calls, after, 0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            self.count += 1
            return BIG if self.count <= self.calls else self.after


# -------------------------------------------------------------------------------------------- the union

def test_union_scans_a_shared_unit_once():
    world = standard_world()
    first, second = wl('Web', ('ec2', 'lambda')), wl('Data', ('ec2', 'sqs'))
    for key in ('', SPOKE):
        world.quotas[(key, 'us-east-1', 'lambda')] = [quota('L-LAM', metric='m-warn')]
        world.quotas[(key, 'us-east-1', 'sqs')] = [quota('L-SQS', metric='m-ok')]
    scanner, store, snapshots, audit, _ = build(world, [NO_ALL, first, second])

    result = run(scanner)

    assert Counter(world.listed) == Counter({(a, 'us-east-1', s): 1 for a in ('', SPOKE) for s in ('ec2', 'lambda', 'sqs')})
    assert result['tasks_total'] == 6 and result['services'] == 3 and result['accounts_scanned'] == 2
    assert set(snapshots.writes) == {first.workload_id, second.workload_id}
    ec2_rows = [r for r in snapshots.written[first.workload_id].data['rows'] if r['service'] == 'ec2']
    assert {r['account_id'] for r in ec2_rows} == {'self', SPOKE}
    assert [r['quota_code'] for r in snapshots.written[second.workload_id].data['rows'] if r['service'] == 'ec2'] == \
        [r['quota_code'] for r in ec2_rows]


def test_the_union_of_disjoint_scopes_scans_only_what_each_names():
    world = standard_world(accounts=(SPOKE, OTHER), services=('ec2', 'lambda'))
    only_spoke = wl('Spoke only', ('ec2',), (SPOKE,))
    only_hub = wl('Hub only', ('lambda',), ('self',))
    scanner, *_ = build(world, [NO_ALL, only_spoke, only_hub])

    result = run(scanner)

    assert set(world.listed) == {(SPOKE, 'us-east-1', 'ec2'), ('', 'us-east-1', 'lambda')}
    assert result['tasks_total'] == 2 and result['accounts_scanned'] == 2 and result['targets_planned'] == 2


def test_no_custom_workloads_behaves_like_before():
    world = standard_world()
    legacy_scanner = build(world, [])[0]
    legacy_scanner._workloads = None
    legacy = run(legacy_scanner)
    world.listed.clear()
    RecordingNotifier.DELIVERIES.clear()
    scanner, store, snapshots, audit, _ = build(world, [virtual_all()])

    modern = run(scanner)

    for key in ('accounts_scanned', 'regions_scanned', 'services', 'quotas_inspected', 'candidates', 'new_findings',
                'skipped_cooldown', 'skipped_daily_cap', 'model_called', 'model_note', 'errors', 'truncated',
                'released_for_retry', 'tasks_total'):
        assert modern[key] == legacy[key], key
    assert modern['notifications'] == legacy['notifications']
    assert snapshots.writes == ['all'] and set(world.listed) >= {('', 'us-east-1', 'ec2'), (SPOKE, 'us-east-1', 'ec2')}


def test_ad_hoc_event_keys_skip_workloads_and_snapshots():
    world = standard_world()
    events = Events()
    scanner, store, snapshots, audit, _ = build(world, [virtual_all(), wl('Web')], events=events)
    store.list = lambda: (_ for _ in ()).throw(AssertionError('the definitions must not be read'))

    for kwargs in ({'service_codes': ['ec2']}, {'account_ids': [SPOKE]}, {'regions': ['us-east-1']}):
        result = run(scanner, **kwargs)
        assert result['quotas_inspected'] > 0
    assert snapshots.writes == [] and store.states == [] and 'snapshot' not in events.items


def test_a_workload_id_cannot_be_combined_with_ad_hoc_keys():
    scanner, *_ = build(standard_world(), [virtual_all()])
    with pytest.raises(ValueError):
        run(scanner, service_codes=['ec2'], workload_id='all')


def test_a_scanner_without_workload_storage_is_the_ad_hoc_scanner():
    scanner, *_ = build(standard_world(), [])
    scanner._workloads = None
    result = run(scanner)
    assert result['accounts_scanned'] == 2 and result['next_cursor'] == '' and result['workloads'] == []


def test_workload_slices_see_only_their_units():
    world = standard_world(accounts=(SPOKE, OTHER), services=('ec2', 'lambda'))
    for key in ('', SPOKE, OTHER):
        world.quotas[(key, 'us-east-1', 'lambda')] = [quota('L-LAM', name='Concurrent executions', metric='m-err')]
    first = wl('Spoke ec2', ('ec2',), (SPOKE,))
    second = wl('Everything lambda', ('lambda',), ('*',))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, first, second])

    run(scanner)

    one, two = snapshots.written[first.workload_id], snapshots.written[second.workload_id]
    assert {r['account_id'] for r in one.data['rows']} == {SPOKE} and {r['service'] for r in one.data['rows']} == {'ec2'}
    assert {r['account_id'] for r in two.data['rows']} == {'self', SPOKE, OTHER} and {r['service'] for r in two.data['rows']} == {'lambda'}
    assert one.accounts_n == 1 and two.accounts_n == 3
    assert one.counts['critical'] == 1 and one.counts['warning'] == 1 and two.counts['critical'] == 3 and two.counts['warning'] == 0
    assert [e[0] for e in one.data['by_account']['rows']] == [SPOKE]


def test_each_workload_uses_its_own_watch_level_and_the_scan_observes_the_lowest():
    world = standard_world(with_watch=True)
    low, high = wl('Low', level=50), wl('High', level=70)
    scanner, store, snapshots, *_ = build(world, [NO_ALL, low, high])
    run(scanner)
    assert 'L-WATCH' in {r['quota_code'] for r in snapshots.written[low.workload_id].data['rows']}
    assert 'L-WATCH' not in {r['quota_code'] for r in snapshots.written[high.workload_id].data['rows']}
    assert snapshots.written[low.workload_id].counts['watch'] == 2 and snapshots.written[high.workload_id].counts['watch'] == 0


def test_a_workload_with_its_own_regions_scans_only_those_where_the_account_has_them():
    world = standard_world()
    world.accounts = [fakes.hub_view(('us-east-1', 'eu-west-1')), spoke_view(SPOKE, regions=('us-east-1',))]
    world.quotas[('', 'eu-west-1', 'ec2')] = [quota('L-EU', metric='m-err')]
    europe = wl('Europe', regions=('eu-west-1', 'ap-south-1'))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, europe])
    result = run(scanner)
    assert set(world.listed) == {('', 'eu-west-1', 'ec2')}
    snapshot = snapshots.written[europe.workload_id]
    assert snapshot.coverage['targets_expected'] == 1 and snapshot.coverage['targets_no_region'] == 1
    assert result['regions_scanned'] == 1


def test_disabled_workloads_are_not_scanned_but_can_be_scanned_by_name():
    world = standard_world(services=('ec2', 'lambda'))
    off = wl('Off', ('lambda',), enabled=False)
    on = wl('On', ('ec2',))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, off, on])
    run(scanner)
    assert snapshots.writes == [on.workload_id] and {s for (_, _, s) in world.listed} == {'ec2'}
    world.listed.clear()
    result = run(scanner, workload_id=off.workload_id)
    assert {s for (_, _, s) in world.listed} == {'lambda'} and snapshots.writes[-1] == off.workload_id and result['tasks_total'] == 2


def test_the_virtual_workload_can_be_switched_off_and_then_nothing_is_scanned():
    world = standard_world()
    scanner, store, snapshots, *_ = build(world, [NO_ALL])
    result = run(scanner)
    assert world.listed == [] and result['tasks_total'] == 0 and result['accounts_scanned'] == 0 and snapshots.writes == []
    assert result['truncated'] is False and result['next_cursor'] == ''


def test_an_unknown_workload_id_is_refused():
    scanner, *_ = build(standard_world(), [virtual_all()])
    with pytest.raises(ValueError, match='unknown workload'):
        run(scanner, workload_id='nothing-ab12')


# ------------------------------------------------------------------------------------------------ findings

def test_deduper_is_never_called_with_watch():
    world = standard_world(with_watch=True)
    deduper = FakeDeduper()
    scanner, store, snapshots, *_ = build(world, [virtual_all()], deduper=deduper)
    result = run(scanner)
    assert {call[4] for call in deduper.calls} == {'WARN', 'ERROR'} and result['candidates'] == 4
    snapshot = snapshots.written['all']
    assert snapshot.counts['watch'] == 2 and {r['status'] for r in snapshot.data['rows']} == {'ERROR', 'WARN', 'WATCH'}


def test_new_marks_the_findings_the_deduper_admitted():
    world = standard_world()
    deduper = FakeDeduper({'L-WARN': FakeAdmission(False, 'cooldown')})
    scanner, store, snapshots, *_ = build(world, [virtual_all()], deduper=deduper)
    run(scanner)
    flags = {(r['account_id'], r['quota_code']): r.get('new') for r in snapshots.written['all'].data['rows']}
    assert flags == {('self', 'L-ERR'): True, (SPOKE, 'L-ERR'): True, ('self', 'L-WARN'): None, (SPOKE, 'L-WARN'): None}


def test_finding_carries_workload_names():
    world = standard_world()
    first, second = wl('Checkout'), wl('Payments', accounts=(SPOKE,))
    scanner, *_ = build(world, [virtual_all(), first, second])
    run(scanner)
    [(findings, _)] = RecordingNotifier.DELIVERIES
    names = {(f.account_id, f.quota_code): f.workloads for f in findings}
    assert names[(HUB, 'L-ERR')] == ('Checkout',) and names[(SPOKE, 'L-ERR')] == ('Checkout', 'Payments')
    assert '(workloads: Checkout, Payments)' in finding_line(next(f for f in findings if f.account_id == SPOKE))
    assert '(workloads: Checkout)' in finding_line(next(f for f in findings if f.account_id == HUB))


def test_a_finding_names_at_most_three_workloads_and_never_the_virtual_one():
    world = standard_world()
    many = [wl(f'Team {n}') for n in range(5)]
    scanner, *_ = build(world, [virtual_all()] + many)
    run(scanner)
    [(findings, _)] = RecordingNotifier.DELIVERIES
    assert all(f.workloads == ('Team 0', 'Team 1', 'Team 2') for f in findings)


def test_a_finding_of_the_virtual_workload_alone_carries_no_name():
    scanner, *_ = build(standard_world(), [virtual_all()])
    run(scanner)
    [(findings, _)] = RecordingNotifier.DELIVERIES
    assert all(f.workloads == () for f in findings)
    assert all('(workloads:' not in finding_line(f) for f in findings)


# ------------------------------------------------------------------------------------- snapshots never fail the scan

def test_snapshot_failure_does_not_fail_the_scan_or_notification(caplog):
    world = standard_world()
    snapshots = MemorySnapshots(fail=RuntimeError('state table throttled: item 123456789012 secret'))
    scanner, store, snapshots, audit, _ = build(world, [virtual_all(), wl('Web')], snapshots=snapshots)

    result = run(scanner)

    assert result['snapshots_failed'] == 2 and result['snapshots_written'] == 0 and result['new_findings'] == 4
    assert len(RecordingNotifier.DELIVERIES) == 1 and sole(audit)['outcome'] == 'success'
    assert result['notifications'][0]['delivered'] is True
    assert 'snapshot of workload' in caplog.text and 'secret' not in caplog.text and '123456789012' not in caplog.text


def test_a_failed_summary_write_counts_as_a_failure_but_the_snapshot_still_counts_as_written():
    class SummaryFails(MemorySnapshots):
        def write(self, snapshot):
            self.failures += 1
            return super().write(snapshot)

    scanner, *_ = build(standard_world(), [virtual_all()], snapshots=SummaryFails())
    result = run(scanner)
    assert result['snapshots_written'] == 1 and result['snapshots_failed'] == 1


def test_an_unreadable_previous_snapshot_is_replaced_not_fatal():
    class Unreadable(MemorySnapshots):
        def latest(self, workload_id):
            raise snap.SnapshotUnreadable('bad blob')

    scanner, store, snapshots, *_ = build(standard_world(), [virtual_all()], snapshots=Unreadable())
    result = run(scanner)
    assert result['snapshots_written'] == 1 and result['snapshots_failed'] == 0


def test_a_superseded_snapshot_is_counted_apart():
    class Superseded(MemorySnapshots):
        def write(self, snapshot):
            return 'superseded'

    scanner, *_ = build(standard_world(), [virtual_all()], snapshots=Superseded())
    result = run(scanner)
    assert (result['snapshots_written'], result['snapshots_superseded'], result['snapshots_failed']) == (0, 1, 0)


def test_zero_measured_quotas_is_no_data_not_healthy():
    world = World()
    world.accounts = [fakes.hub_view()]
    world.quotas[('', 'us-east-1', 'mediaconnect')] = [quota('L-1', 50), quota('L-2', 10), quota('L-3', 5)]
    web = wl('Media', ('mediaconnect',), ('self',))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, web])

    result = run(scanner)

    snapshot = snapshots.written[web.workload_id]
    assert snapshot.health == 'NO_DATA' and snapshot.counts['inspected'] == 3 and snapshot.counts['measured'] == 0
    assert snapshot.counts['trackable'] == 0 and snapshot.counts['metric_queries'] == 0
    assert result['workloads'] == [{'id': web.workload_id, 'h': 'N', 'c': 0, 'w': 0, 't': 0, 'p': 0}]


def test_the_scan_result_lists_each_workloads_health_for_the_audit():
    world = standard_world()
    scanner, store, snapshots, audit, _ = build(world, [virtual_all(), wl('Web')])
    result = run(scanner)
    assert {w['id']: (w['h'], w['c'], w['w'], w['t'], w['p']) for w in result['workloads']} == {
        'all': ('C', 2, 2, 0, 0), 'web-ab12': ('C', 2, 2, 0, 0)}
    assert sole(audit)['details']['workloads'] == result['workloads']


# ------------------------------------------------------------------------- pending, unreachable, unmatched

def test_pending_role_targets_are_skipped_and_counted():
    world = standard_world()
    world.accounts.append(spoke_view('600000000001', status='pending_role', alias='waiting', org='o-abcde12345'))
    world.accounts.append(spoke_view('600000000002', alias='member', org='o-abcde12345'))
    world.quotas[('600000000002', 'us-east-1', 'ec2')] = [quota('L-ERR', metric='m-err')]
    org = wl('Organization', accounts=('o-abcde12345', 'o-zzzzzzzzzz'))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, org])

    result = run(scanner)

    assert {key[0] for key in world.listed} == {'600000000002'}
    snapshot = snapshots.written[org.workload_id]
    assert snapshot.coverage['targets_pending_role'] == 1 and snapshot.coverage['entries_unmatched'] == 1
    assert snapshot.coverage['targets_expected'] == 1 and result['accounts_scanned'] == 1


def test_an_explicit_pending_role_id_is_not_scanned_and_counted_too():
    world = standard_world()
    world.accounts.append(spoke_view('600000000001', status='pending_role', org='o-abcde12345'))
    explicit = wl('Explicit', accounts=('600000000001', 'self'))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, explicit])
    run(scanner)
    assert {key[0] for key in world.listed} == {''}
    assert snapshots.written[explicit.workload_id].coverage['targets_pending_role'] == 1


def test_disabled_accounts_are_neither_scanned_nor_counted_as_waiting():
    world = standard_world()
    world.accounts.append(spoke_view('700000000001', status='disabled'))
    scanner, store, snapshots, *_ = build(world, [virtual_all()])
    result = run(scanner)
    assert result['accounts_scanned'] == 2 and snapshots.written['all'].coverage['targets_pending_role'] == 0


def test_an_org_selector_follows_members_added_between_two_scans():
    world = standard_world()
    org = wl('Organization', accounts=('o-abcde12345',))
    world.accounts.append(spoke_view('600000000001', org='o-abcde12345'))
    scanner, store, snapshots, *_ = build(world, [NO_ALL, org])
    run(scanner)
    assert snapshots.written[org.workload_id].accounts_n == 1
    world.accounts.append(spoke_view('600000000002', org='o-abcde12345'))
    run(scanner)
    assert snapshots.written[org.workload_id].accounts_n == 2


def access_error(account_id):
    error = AccountAccessError(account_id, 'role cannot be assumed')
    return error


def test_unreachable_target_does_not_pin_the_cursor(monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys = [f'{100000000000 + i}' for i in range(1, 5)]
    world = standard_world(accounts=keys, services=('ec2', 'lambda'))
    for service in ('ec2', 'lambda'):
        world.quotas[(keys[0], 'us-east-1', service)] = access_error(keys[0])
    web = wl('Web', ('ec2', 'lambda'))
    scanner, store, snapshots, audit, _ = build(world, [NO_ALL, web])

    # hub 2 units, the unreachable account 1 unit (its second unit is skipped as unreachable), the next account 2 units:
    # then time runs out, so the cursor must name the first account left for lack of time, not the unreachable one.
    result = run(scanner, remaining_ms=BudgetClock(calls=5))

    assert result['targets_unreachable'] == 1 and result['targets_skipped'] == 2
    assert result['next_cursor'] == keys[2] and store.state['next_cursor'] == keys[2]
    assert result['truncated'] is True and result['skipped_target_sample'] == [keys[2], keys[3]]
    coverage = snapshots.written[web.workload_id].coverage
    assert coverage['targets_failed'] == 1 and coverage['targets_skipped'] == 2 and coverage['units_unreachable'] == 1

    # With time to spare the unreachable account alone neither truncates the scan nor moves the cursor.
    second = standard_world(services=('ec2', 'lambda'))
    for service in ('ec2', 'lambda'):
        second.quotas[(SPOKE, 'us-east-1', service)] = access_error(SPOKE)
    scanner, store, snapshots, audit, _ = build(second, [NO_ALL, web])
    result = run(scanner)
    assert result['truncated'] is False and result['next_cursor'] == '' and result['targets_unreachable'] == 1
    assert result['targets_skipped'] == 0 and result['targets_completed'] == 1 and result['errors'] >= 1
    assert store.state['next_cursor'] == '' and store.state['truncated'] is False and store.state['targets_unreachable'] == 1
    assert sole(audit)['details']['targets_unreachable'] == 1


def test_a_failed_target_shows_its_previous_numbers_flagged_stale_in_the_next_snapshot(ddb):
    world = standard_world()
    clock = TimeClock(time.time())
    store, snapshots, web = real_stores(ddb, clock)
    scanner, *_ = build(world, [], store=store, snapshots=snapshots, clock=clock)
    run(scanner)
    fresh = snapshots.latest(web.workload_id)
    assert {e[0]: e[snap.C_STALE] for e in fresh.data['by_account']['rows']} == {'self': 0, SPOKE: 0}

    clock.advance(10800)
    world.quotas[(SPOKE, 'us-east-1', 'ec2')] = access_error(SPOKE)
    run(scanner)
    later = snapshots.latest(web.workload_id)
    entry = next(e for e in later.data['by_account']['rows'] if e[0] == SPOKE)
    assert entry[snap.C_STALE] == 1 and entry[snap.C_SCANNED] == fresh.scanned_at and entry[snap.C_CRITICAL] == 1
    assert later.counts['critical'] == 2 and later.coverage['targets_failed'] == 1 and later.coverage['partial'] is False


# ------------------------------------------------------------------------------------ fairness and rotation

def fleet_of(count):
    keys = [f'{100000000000 + i}' for i in range(1, count + 1)]
    return keys, standard_world(accounts=keys)


def test_truncated_scans_rotate_and_cover_every_target(ddb, monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(6)
    clock = TimeClock(time.time())
    store, snapshots, web = real_stores(ddb, clock)
    scanner, *_ = build(world, [], store=store, snapshots=snapshots, clock=clock)
    covered, cursors = set(), []

    for _ in range(3):                            # the hub plus six accounts, three units a run: ceil(6 / 2) runs
        world.listed.clear()
        result = run(scanner, remaining_ms=BudgetClock(calls=3))
        scanned = [account or 'self' for (account, _, _) in world.listed]
        assert scanned[0] == 'self' and len(scanned) == 3
        assert result['truncated'] is True and result['targets_skipped'] == 4 and result['targets_planned'] == 7
        covered |= set(scanned)
        cursors.append(store.scan_state()['next_cursor'])
        clock.advance(10800)

    assert covered == {'self'} | set(keys)
    assert cursors == [keys[2], keys[4], keys[0]]
    final = snapshots.latest(web.workload_id)
    assert {e[0] for e in final.data['by_account']['rows']} == {'self'} | set(keys)
    assert all(e[snap.C_SCANNED] is not None for e in final.data['by_account']['rows'])
    assert final.coverage['targets_never_scanned'] == 0 and final.coverage['targets_carried'] == 4
    assert final.counts['critical'] == 7                          # every account's numbers, fresh or carried


def test_the_first_run_leaves_the_accounts_it_never_reached_as_never_scanned(ddb, monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(5)
    store, snapshots, web = real_stores(ddb)
    scanner, *_ = build(world, [], store=store, snapshots=snapshots)
    run(scanner, remaining_ms=BudgetClock(calls=3))
    first = snapshots.latest(web.workload_id)
    assert first.coverage['partial'] is True and first.coverage['targets_never_scanned'] == 3
    assert first.coverage['targets_skipped'] == 3 and first.coverage['targets_complete'] == 3
    assert sorted(e[0] for e in first.data['by_account']['rows'] if e[snap.C_SCANNED] is None) == keys[2:]


def test_a_cursor_that_names_a_removed_account_starts_at_the_next_key(ddb, monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(4)
    store, snapshots, _ = real_stores(ddb)
    store.put_scan_state({'next_cursor': '100000000002x'})
    scanner, *_ = build(world, [], store=store, snapshots=snapshots)
    run(scanner)
    assert [a or 'self' for (a, _, _) in world.listed] == ['self', keys[2], keys[3], keys[0], keys[1]]


def test_a_complete_scan_resets_the_cursor(ddb):
    keys, world = fleet_of(3)
    store, snapshots, _ = real_stores(ddb)
    store.put_scan_state({'next_cursor': keys[1]})
    scanner, *_ = build(world, [], store=store, snapshots=snapshots)
    result = run(scanner)
    state = store.scan_state()
    assert result['next_cursor'] == '' and state['next_cursor'] == '' and state['truncated'] is False
    assert state['targets_planned'] == 4 and state['targets_completed'] == 4 and state['scan_id'] == CORRELATION


def test_scoped_manual_scan_writes_one_snapshot_and_keeps_the_cursor(ddb):
    keys, world = fleet_of(3)
    store, snapshots, second = real_stores(ddb)
    first = store.create('sub-alice', {**WEB, 'name': 'One', 'accounts': ['self']})
    store.put_scan_state({'next_cursor': keys[1], 'scan_id': 'earlier-scan-0001'})
    scanner, *_ = build(world, [], store=store, snapshots=snapshots)

    result = run(scanner, requested_by='sub-alice', workload_id=first.workload_id)

    state = store.scan_state()
    assert state['next_cursor'] == keys[1] and state['scan_id'] == 'earlier-scan-0001' and result['next_cursor'] == ''
    assert snapshots.latest(first.workload_id).scan_id == CORRELATION and snapshots.latest(second.workload_id) is None
    assert snapshots.latest(first.workload_id).mode == 'manual' and result['tasks_total'] == 1


def test_the_hub_is_scanned_first_in_every_order(monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(3)
    scanner, *_ = build(world, [virtual_all()])
    scanner._workloads.state = {'next_cursor': keys[1]}
    run(scanner)
    assert world.listed[0][0] == ''


def test_a_scan_state_read_failure_starts_at_the_beginning():
    keys, world = fleet_of(2)
    scanner, store, snapshots, *_ = build(world, [virtual_all()])
    store.scan_state = lambda: (_ for _ in ()).throw(RuntimeError('boom'))
    result = run(scanner)
    assert result['workload_errors'] == 1 and result['accounts_scanned'] == 3 and snapshots.writes == ['all']


def test_a_scan_state_write_failure_never_fails_the_scan():
    scanner, store, snapshots, *_ = build(standard_world(), [virtual_all()])
    store.put_scan_state = lambda state: (_ for _ in ()).throw(RuntimeError('boom'))
    result = run(scanner)
    assert result['workload_errors'] == 2 and result['new_findings'] == 4 and snapshots.writes == ['all']


def test_store_error_falls_back_to_all_scope():
    world = standard_world()
    scanner, store, snapshots, audit, _ = build(world, [], store=MemoryStore([], list_error=RuntimeError('table gone')))
    result = run(scanner)
    assert result['workload_errors'] == 1 and result['accounts_scanned'] == 2 and result['new_findings'] == 4
    assert [w['id'] for w in result['workloads']] == ['all'] and sole(audit)['details']['workload_errors'] == 1


# --------------------------------------------------------------------------------------------- the tail budget

def test_tail_is_budgeted_and_cursor_is_saved_before_notify(monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys = ('100000000001', '100000000002')

    def scan_with(summarizer=None):
        RecordingNotifier.DELIVERIES.clear()
        world = standard_world(accounts=keys, services=('ec2', 'lambda'))
        events = Events()
        scanner, store, snapshots, audit, summarizer = build(world, [NO_ALL, wl('Web', ('ec2', 'lambda'))], events=events,
                                                             summarizer=summarizer)
        original = scanner._notify
        scanner._notify = lambda findings, summary: (events.add('notify'), original(findings, summary))[1]
        return scanner, store, snapshots, audit, summarizer, events

    # The clock sits at 30 seconds after detection (six units): the state and the snapshot are written first, then
    # neither the trend nor the model step starts, and the plain summary is still delivered.
    scanner, store, snapshots, audit, summarizer, events = scan_with()
    result = run(scanner, remaining_ms=BudgetClock(calls=6, after=30_000))
    assert events.items == ['state', 'snapshot', 'state', 'notify']
    assert result['tail_cut'] is True and result['model_called'] is False and summarizer.calls == []
    assert result['model_note'] == 'time budget; plain summary sent' and scanner._budget.calls == 0
    [(findings, summary)] = RecordingNotifier.DELIVERIES
    assert len(findings) == 12 and summary.startswith('12 quota finding(s) across 3 account(s)')
    assert sole(audit)['details']['tail_cut'] is True and snapshots.writes == ['web-ab12'] and store.state is not None

    # With time left but a model call that raises, the cursor and the snapshot exist before the call and the alert goes out.
    scanner, store, snapshots, audit, summarizer, events = scan_with(RecordingSummarizer(raises=TimeoutError('slow')))
    result = run(scanner, remaining_ms=BudgetClock(calls=6, after=BIG))
    assert events.items == ['state', 'snapshot', 'state', 'notify'] and len(summarizer.calls) == 1
    assert result['model_called'] is False and 'model call failed (TimeoutError)' in result['model_note']
    assert result['tail_cut'] is False and store.state is not None and snapshots.writes == ['web-ab12']
    assert len(RecordingNotifier.DELIVERIES) == 1

    # Just below sixty seconds: no model call; at sixty seconds: the call is made.
    scanner, *_ , summarizer, _ = scan_with()
    run(scanner, remaining_ms=BudgetClock(calls=6, after=scanner_module.TAIL_OPTIONAL_MIN_MS - 1))
    assert summarizer.calls == []
    scanner, *_ , summarizer, _ = scan_with()
    run(scanner, remaining_ms=BudgetClock(calls=6, after=scanner_module.TAIL_OPTIONAL_MIN_MS))
    assert len(summarizer.calls) == 1


def test_no_trend_and_no_model_call_below_sixty_seconds_and_both_at_sixty():
    for left, expected in ((scanner_module.TAIL_OPTIONAL_MIN_MS - 1, False), (scanner_module.TAIL_OPTIONAL_MIN_MS, True)):
        world = standard_world()
        world.history['m-err'] = [60.0 + i * 0.5 for i in range(72)]
        RecordingNotifier.DELIVERIES.clear()
        scanner, *_ = build(world, [virtual_all()])
        result = run(scanner, remaining_ms=BudgetClock(calls=46, after=left))
        trend_read = any(c.get('ScanBy') == 'TimestampAscending' for c in world.metric_calls)
        assert result['model_called'] is expected and trend_read is expected and result['tail_cut'] is (not expected)
        assert result['new_findings'] == 4 and len(RecordingNotifier.DELIVERIES) == 1


def test_detection_stops_one_hundred_fifty_seconds_before_the_end_of_a_workload_scan():
    world = standard_world()
    scanner, *_ = build(world, [virtual_all()])
    result = run(scanner, remaining_ms=lambda: scanner_module.TAIL_RESERVE_MS - 1)
    assert world.listed == [] and result['truncated'] is True and result['tasks_total'] == 46
    world.listed.clear()
    result = run(scanner, remaining_ms=lambda: scanner_module.TAIL_RESERVE_MS)
    assert world.listed and result['truncated'] is False


def test_an_ad_hoc_scan_keeps_its_sixty_second_guard_and_an_inline_scan_its_two_second_guard():
    world = standard_world()
    scanner, *_ = build(world, [virtual_all()])
    ad_hoc = run(scanner, service_codes=['ec2'], remaining_ms=lambda: 59_999)
    assert ad_hoc['truncated'] is True and world.listed == []
    scanner.inline = True
    scanner.min_remaining_ms = scanner_module.SYNC_MIN_REMAINING_MS
    inline = run(scanner, remaining_ms=lambda: 25_000)
    assert inline['truncated'] is False and inline['model_called'] is True and inline['tail_cut'] is False
    short = run(scanner, remaining_ms=lambda: 1_999)
    assert short['truncated'] is True


def test_the_cursor_and_the_snapshots_exist_even_when_the_model_call_raises():
    world = standard_world()
    events = Events()
    scanner, store, snapshots, audit, _ = build(world, [virtual_all()], events=events,
                                                summarizer=RecordingSummarizer(raises=TimeoutError('slow')))
    result = run(scanner)
    assert store.state is not None and snapshots.writes == ['all'] and result['model_called'] is False
    assert 'model call failed (TimeoutError)' in result['model_note'] and result['model_error'] is None
    assert len(RecordingNotifier.DELIVERIES) == 1


def test_admit_is_bounded_to_300_candidates():
    world = World()
    world.accounts = [fakes.hub_view()]
    world.quotas[('', 'us-east-1', 'ec2')] = [quota(f'L-{i:03d}', metric=f'm-{i:03d}') for i in range(350)]
    world.current.update({f'm-{i:03d}': [90.0 + (i % 10) * 0.5] for i in range(350)})
    deduper = FakeDeduper()
    scanner, store, snapshots, audit, _ = build(world, [virtual_all()], deduper=deduper)

    result = run(scanner)

    assert len(deduper.calls) == 300 and result['skipped_overflow'] == 50 and result['candidates'] == 350
    assert result['new_findings'] == 300 and sole(audit)['details']['skipped_overflow'] == 50
    snapshot = snapshots.written['all']
    assert snapshot.counts['critical'] == 350 and len(snapshot.data['rows']) == 5          # five per account stay visible
    assert len({call[3] for call in deduper.calls}) == 300


def test_the_bound_applies_to_ad_hoc_scans_too():
    world = World()
    world.accounts = [fakes.hub_view()]
    world.quotas[('', 'us-east-1', 'ec2')] = [quota(f'L-{i:03d}', metric=f'm-{i:03d}') for i in range(320)]
    world.current.update({f'm-{i:03d}': [95.0] for i in range(320)})
    deduper = FakeDeduper()
    scanner, *_ = build(world, [])
    scanner._workloads = None
    scanner._deduper = deduper
    assert run(scanner, service_codes=['ec2'])['skipped_overflow'] == 20 and len(deduper.calls) == 300


# ------------------------------------------------------------------------------------- audit, metrics, model

def emitted_metrics(capsys):
    out = {}
    for line in capsys.readouterr().out.splitlines():
        if line.startswith('{"_aws"'):
            record = json.loads(line)
            for metric in record['_aws']['CloudWatchMetrics'][0]['Metrics']:
                out[metric['Name']] = record[metric['Name']]
                assert record['_aws']['CloudWatchMetrics'][0]['Dimensions'] == [[]]
    return out


def test_truncation_metric_and_audit_fields(capsys, monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(4)
    scanner, store, snapshots, audit, _ = build(world, [NO_ALL, wl('Web')])

    result = run(scanner, remaining_ms=BudgetClock(calls=3))

    details = sole(audit)['details']
    assert details['truncated'] is True and details['targets_planned'] == 5 and details['targets_completed'] == 3
    assert details['targets_skipped'] == 2 and details['targets_unreachable'] == 0
    assert details['skipped_target_sample'] == keys[2:] and details['next_cursor'] == keys[2] == result['next_cursor']
    assert details['tasks_total'] == 5 and details['tail_cut'] is True and details['skipped_overflow'] == 0
    assert details['snapshots_written'] == 1 and details['snapshots_superseded'] == 0 and details['snapshots_failed'] == 0
    assert details['workloads'][0]['id'] == 'web-ab12' and details['workload_errors'] == 0
    assert emitted_metrics(capsys) == {
        'FleetScanTruncated': 1, 'FleetScanTargetsPlanned': 5, 'FleetScanTargetsSkipped': 2,
        'FleetScanTargetsUnreachable': 0, 'WorkloadSnapshotsWritten': 1, 'WorkloadSnapshotsFailed': 0}


def test_a_complete_scan_reports_not_truncated(capsys):
    scanner, *_ = build(standard_world(), [virtual_all()])
    run(scanner)
    metrics = emitted_metrics(capsys)
    assert metrics['FleetScanTruncated'] == 0 and metrics['FleetScanTargetsSkipped'] == 0


def test_an_ad_hoc_scan_emits_the_fleet_metrics_but_not_the_snapshot_ones(capsys):
    scanner, *_ = build(standard_world(), [])
    scanner._workloads = None
    run(scanner)
    assert set(emitted_metrics(capsys)) == {'FleetScanTruncated', 'FleetScanTargetsPlanned', 'FleetScanTargetsSkipped',
                                           'FleetScanTargetsUnreachable'}


def test_the_skipped_sample_holds_at_most_25_ids(monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(40)
    scanner, *_ = build(world, [NO_ALL, wl('Web')])
    result = run(scanner, remaining_ms=BudgetClock(calls=1))
    assert result['targets_skipped'] == 40 and len(result['skipped_target_sample']) == 25
    assert result['skipped_target_sample'] == keys[:25]


def test_a_classified_model_failure_keeps_the_plain_summary_adds_model_error_and_refunds_the_slot():
    """A real botocore ClientError (AccessDeniedException) is classified by the shared Bedrock classifier, not by a fake."""
    from botocore.exceptions import ClientError
    denied = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'not authorized'}}, 'Converse')
    budget = FakeBudget([True])
    scanner, store, snapshots, audit, _ = build(standard_world(), [virtual_all()], budget=budget,
                                                summarizer=RecordingSummarizer(raises=denied))

    result = run(scanner)

    assert result['model_error'] == {'reason': 'access_denied', 'bedrock_error_code': 'AccessDeniedException'}
    assert result['model_note'] == 'model call failed (access_denied); plain summary sent' and budget.refunds == 1
    assert RecordingNotifier.DELIVERIES[0][1].startswith('4 quota finding(s)')
    assert sole(audit)['details']['model_error'] == result['model_error'] and sole(audit)['model'] is None


def test_an_unusable_scan_model_id_is_reported_as_the_reason_not_as_an_exception_name():
    """MODEL_ID and PROACTIVE_MODEL_ID both unusable: the summarizer cannot even be built (A's ModelConfigError)."""
    from agent.model_config import ModelConfigError
    budget = FakeBudget([True])
    scanner, store, snapshots, audit, _ = build(standard_world(), [virtual_all()], budget=budget,
                                                summarizer=RecordingSummarizer(raises=ModelConfigError('not_configured')))

    result = run(scanner)

    assert result['model_error'] == {'reason': 'not_configured', 'bedrock_error_code': ''}
    assert result['model_note'] == 'model call failed (not_configured); plain summary sent' and budget.refunds == 1
    assert sole(audit)['details']['model_error'] == result['model_error']


def test_an_unclassified_model_failure_keeps_the_exception_name_and_still_refunds():
    budget = FakeBudget([True])
    scanner, *_ = build(standard_world(), [virtual_all()], budget=budget,
                        summarizer=RecordingSummarizer(raises=TimeoutError('slow')))
    result = run(scanner)
    assert result['model_error'] is None and result['model_note'] == 'model call failed (TimeoutError); plain summary sent'
    assert budget.refunds == 1


def test_a_budget_without_refund_never_breaks_the_alert():
    class Old:
        calls = 0

        def try_consume(self):
            return True

    scanner, *_ = build(standard_world(), [virtual_all()], budget=Old(), summarizer=RecordingSummarizer(raises=ValueError('x')))
    assert run(scanner)['new_findings'] == 4


def test_a_successful_model_call_is_not_refunded():
    budget = FakeBudget([True])
    scanner, *_ = build(standard_world(), [virtual_all()], budget=budget)
    result = run(scanner)
    assert result['model_called'] is True and result['model_error'] is None and budget.refunds == 0


def test_the_budget_slot_is_consumed_only_by_a_call_that_is_made():
    budget = FakeBudget([True, True])
    scanner, *_ = build(standard_world(), [NO_ALL, wl('Web')], budget=budget)
    run(scanner, remaining_ms=BudgetClock(calls=2, after=30_000))
    assert budget.calls == 0
    run(scanner, remaining_ms=BudgetClock(calls=2, after=BIG))
    assert budget.calls == 1


# -------------------------------------------------------------------------------------------------- handler

@pytest.fixture
def patched(monkeypatch):
    holder = {}
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: holder['scanner'])
    return holder


def lambda_context(remaining=300_000):
    return types.SimpleNamespace(aws_request_id='req-1', get_remaining_time_in_millis=lambda: remaining)


def test_handler_scans_the_named_workload_as_manual_and_validates_the_id(patched):
    web = wl('Web')
    scanner, store, snapshots, audit, _ = build(standard_world(), [NO_ALL, web])
    patched['scanner'] = scanner

    result = scanner_module.handler({'workload_id': web.workload_id, 'requested_by': 'sub-alice',
                                     'correlation_id': 'feedface-0001'}, lambda_context())

    assert result['correlation_id'] == 'feedface-0001' and snapshots.written[web.workload_id].scan_id == 'feedface-0001'
    assert snapshots.written[web.workload_id].mode == 'manual' and store.states == []
    assert store.lock_calls == ['feedface-0001'] and store.locked is None
    for bad in ('Web-AB12', 'x', 'new', 'a' * 50, 42, ['all']):
        with pytest.raises(ValueError):
            scanner_module.handler({'workload_id': bad}, lambda_context())
    assert audit.of('fleet.scan_completed')[-1]['outcome'] == 'error'


def test_handler_scheduled_scan_is_not_manual(patched):
    scanner, store, snapshots, *_ = build(standard_world(), [virtual_all()])
    patched['scanner'] = scanner
    scanner_module.handler({'id': '5c3f9e1a-0000-4000-8000-123456789abc'}, lambda_context())
    assert snapshots.written['all'].mode == 'scheduled' and snapshots.written['all'].scan_id == '5c3f9e1a-0000-4000-8000-123456789abc'


def test_handler_unknown_workload_is_audited_and_raised_and_the_lock_is_released(patched):
    scanner, store, snapshots, audit, _ = build(standard_world(), [virtual_all()])
    patched['scanner'] = scanner
    with pytest.raises(ValueError, match='unknown workload'):
        scanner_module.handler({'workload_id': 'nothing-ab12'}, lambda_context())
    assert audit.of('fleet.scan_completed')[0]['outcome'] == 'error' and store.locked is None


def test_ad_hoc_handler_calls_take_no_lock(patched):
    scanner, store, *_ = build(standard_world(), [virtual_all()])
    patched['scanner'] = scanner
    scanner_module.handler({'service_codes': ['ec2']}, lambda_context())
    assert store.lock_calls == []


def test_the_inline_handler_marks_the_scanner_inline_and_still_calls_the_model(patched):
    scanner, store, snapshots, audit, _ = build(standard_world(), [virtual_all()])
    patched['scanner'] = scanner
    result = scanner_module.handler({'max_duration_ms': 25_000, 'requested_by': 'sub-alice'}, lambda_context(25_000))
    assert scanner.inline is True and result['model_called'] is True and snapshots.writes == ['all']


def test_concurrent_full_scans_do_not_both_run(ddb, patched, monkeypatch):
    world = standard_world()
    entered, release = threading.Event(), threading.Event()
    original = fakes.FakeQuotasClient.list_service_quotas

    def blocking(self, ServiceCode, MaxResults=100, NextToken=None):
        entered.set()
        assert release.wait(10)
        return original(self, ServiceCode, MaxResults, NextToken)

    monkeypatch.setattr(fakes.FakeQuotasClient, 'list_service_quotas', blocking)
    store, snapshots = WorkloadStore('qs-state', ddb), SnapshotStore('qs-state', ddb)
    first, _, _, audit_one, _ = build(world, [], store=store, snapshots=snapshots)
    second, _, _, audit_two, _ = build(world, [], store=store, snapshots=snapshots)
    outcomes = {}
    patched['scanner'] = first
    worker = threading.Thread(target=lambda: outcomes.update(first=scanner_module.handler(
        {'correlation_id': 'scan-first-0001'}, lambda_context())))
    worker.start()
    assert entered.wait(10)

    patched['scanner'] = second
    refused = scanner_module.handler({'correlation_id': 'scan-second-0002', 'requested_by': 'sub-alice'}, lambda_context())

    assert refused == {'skipped': 'scan_running', 'correlation_id': 'scan-second-0002'}
    [event] = audit_two.of('fleet.scan_completed')
    assert event['outcome'] == 'refused' and event['details']['skipped'] == 'scan_running'
    assert snapshots.latest('all') is None
    release.set()
    worker.join(30)
    assert outcomes['first']['correlation_id'] == 'scan-first-0001' and snapshots.latest('all').scan_id == 'scan-first-0001'

    monkeypatch.setattr(fakes.FakeQuotasClient, 'list_service_quotas', original)
    patched['scanner'] = second
    third = scanner_module.handler({'correlation_id': 'scan-third-0003'}, lambda_context())
    assert third['correlation_id'] == 'scan-third-0003' and 'skipped' not in third


def test_the_lock_is_released_when_the_scan_fails(patched, ddb):
    store = WorkloadStore('qs-state', ddb)
    scanner, _, snapshots, audit, _ = build(standard_world(), [], store=store, snapshots=SnapshotStore('qs-state', ddb))
    scanner._factory.accounts_for_ctx = lambda ctx: (_ for _ in ()).throw(RuntimeError('registry down'))
    patched['scanner'] = scanner
    with pytest.raises(RuntimeError):
        scanner_module.handler({'correlation_id': 'scan-fail-0001'}, lambda_context())
    assert store.acquire_scan_lock('scan-next-0002') is True


def test_a_model_probe_event_is_answered_before_anything_else(monkeypatch):
    from agent import model_probe
    seen = []
    monkeypatch.setattr(model_probe, 'handle', lambda event, context: seen.append(event) or {'ok': True, 'role': event['model']})
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: (_ for _ in ()).throw(AssertionError('no scan')))

    assert scanner_module.handler({'multi_account_quota_agent_action': 'model_probe'}, None) == {'ok': True, 'role': 'scan'}
    assert scanner_module.handler({'multi_account_quota_agent_action': 'model_probe', 'model': 'chat'}, None)['role'] == 'chat'
    assert seen[0]['multi_account_quota_agent_action'] == 'model_probe'
    monkeypatch.setattr(scanner_module, 'build_scanner', lambda: (_ for _ in ()).throw(RuntimeError('reached the scan')))
    with pytest.raises(RuntimeError, match='reached the scan'):
        scanner_module.handler({'multi_account_quota_agent_action': 'model_probe', 'httpMethod': 'POST'}, None)


def test_the_scheduled_event_runs_in_workload_mode_without_any_key():
    scanner, *_ = build(standard_world(), [virtual_all()])
    assert scanner.is_legacy({}) is False
    assert scanner.is_legacy({'service_codes': ['ec2']}) and scanner.is_legacy({'account_ids': ['x']}) and scanner.is_legacy({'regions': ['r']})
    scanner._workloads = None
    assert scanner.is_legacy({}) is True


# -------------------------------------------------------------------------------- a thousand real targets

class _CountingSts:
    """moto's STS that remembers every AssumeRole call."""

    def __init__(self, real):
        self._real, self.assume_calls = real, []

    def assume_role(self, **kwargs):
        self.assume_calls.append(kwargs['RoleArn'])
        return self._real.assume_role(**kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _CountingSsm:
    def __init__(self, real):
        self._real, self.reads = real, 0

    def get_parameter(self, **kwargs):
        self.reads += 1
        return self._real.get_parameter(**kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _EmptyQuotas:
    def list_service_quotas(self, ServiceCode, MaxResults=100, NextToken=None):
        return {'Quotas': []}


def scan_a_thousand_members(ddb, monkeypatch):
    """The real ClientFactory and AccountRegistry over moto: 1,000 organization members sharing one external id."""
    import boto3
    from accounts.factory import ClientFactory
    from accounts.registry import AccountRegistry
    from context import reset_current_context, set_current_context

    parameter = '/multi-account-quota-agent/test/accounts/o-abcde12345/external-id'
    ssm = _CountingSsm(boto3.client('ssm', region_name='us-east-1'))
    ssm.put_parameter(Name=parameter, Value='0123456789abcdef', Type='SecureString')
    sts = _CountingSts(boto3.client('sts', region_name='us-east-1'))
    with ddb.Table('qs-state').batch_writer() as batch:
        for number in range(1000):
            account_id = f'{300000000000 + number}'
            batch.put_item(Item={
                'pk': 'REGISTRY', 'sk': f'ACCOUNT#{account_id}', 'account_id': account_id, 'alias': f'Member {number:04d}',
                'role_arn': f'arn:aws:iam::{account_id}:role/MultiAccountQuotaAgentSpokeRole', 'external_id_param': parameter,
                'regions': ['us-east-1'], 'allowed_groups': [], 'status': 'active', 'schema_version': 1})
    monkeypatch.setenv('HUB_ACCOUNT_ID', '123456789012')
    monkeypatch.setenv('HUB_AGENT_ROLE_ARN', 'arn:aws:iam::123456789012:role/MultiAccountQuotaAgentRole')
    monkeypatch.setenv('DEFAULT_REGION', 'us-east-1')
    registry = AccountRegistry(table_name='qs-state', ddb_resource=ddb, ssm_client=ssm, sts_client=sts)
    factory = ClientFactory(registry=registry, sts_client=sts, audit=lambda *args: None)
    built = []

    def build_client(service, region, credentials=None):
        built.append(service)
        if service == 'service-quotas':
            return _EmptyQuotas()
        raise AssertionError(f'unexpected client {service}')

    monkeypatch.setattr(ClientFactory, '_build', staticmethod(build_client))
    web = wl('Web')
    scanner = FleetScanner(factory=factory, registry=PluginRegistry.from_config([]), deduper=FakeDeduper(),
                           audit=FakeAudit(), budget=FakeBudget([]), summarizer_factory=lambda: None, hub_account_id=HUB,
                           workloads=MemoryStore([NO_ALL, web]), snapshots=MemorySnapshots())
    ctx = context()
    token = set_current_context(ctx)
    try:
        result = scanner.run(ctx)
    finally:
        reset_current_context(token)
    return result, sts, ssm, scanner._snapshots.written[web.workload_id]


def test_a_thousand_target_scan_assumes_each_role_once(ddb, monkeypatch):
    result, sts, ssm, snapshot = scan_a_thousand_members(ddb, monkeypatch)

    assert result['accounts_scanned'] == 1001 and result['errors'] == 0 and result['truncated'] is False
    assert len(sts.assume_calls) == 1000 == len(set(sts.assume_calls))
    assert snapshot.accounts_n == 1001 and snapshot.coverage['targets_complete'] == 1001


def test_a_thousand_members_of_one_organization_read_the_shared_external_id_once(ddb, monkeypatch):
    result, sts, ssm, snapshot = scan_a_thousand_members(ddb, monkeypatch)
    assert len(sts.assume_calls) == 1000 and ssm.reads == 1


def test_the_audit_details_of_the_biggest_scan_fit_the_audit_item_without_being_shrunk(monkeypatch):
    """50 workloads, 25 skipped ids and 25 error samples are the most a scan record can carry."""
    from audit import events
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)
    keys, world = fleet_of(60)
    for key in keys[:30]:
        world.quotas[(key, 'us-east-1', 'ec2')] = RuntimeError('x' * 400)
    workloads = [NO_ALL] + [wl(f'Team {n:02d}') for n in range(50)]
    scanner, store, snapshots, audit, _ = build(world, workloads)

    result = run(scanner, remaining_ms=BudgetClock(calls=30))

    details = sole(audit)['details']
    assert len(details['workloads']) == 50 and len(details['skipped_target_sample']) == 25 and len(details['error_samples']) == 25
    text, shrunk = events.fit_json(details, events.MAX_DETAILS_BYTES)
    assert shrunk is False and len(text.encode()) < events.MAX_DETAILS_BYTES
    assert result['snapshots_written'] == 50


def test_the_result_counts_the_metric_series_read_once_per_shared_unit():
    world = standard_world()
    scanner, store, snapshots, audit, _ = build(world, [NO_ALL, wl('One'), wl('Two')])
    result = run(scanner)
    # three quotas with a usage metric per account, two accounts, each shared unit read a single time
    assert result['metric_queries'] == 6 and sole(audit)['details']['metric_queries'] == 6
    assert snapshots.written['one-ab12'].counts['metric_queries'] == 6 == snapshots.written['two-ab12'].counts['metric_queries']


def test_the_scan_touches_the_state_table_only_through_query_get_batchget_put_and_delete(ddb):
    operations = []
    ddb.meta.client.meta.events.register('before-call.dynamodb.*', lambda model, **kw: operations.append(model.name))
    keys, world = fleet_of(3)
    store, snapshots, _ = real_stores(ddb)
    scanner, *_ = build(world, [], store=store, snapshots=snapshots)

    run(scanner, requested_by='sub-alice')
    scanner_module.FleetScanner.acquire_run_lock(scanner, 'scan-lock-0001')
    scanner_module.FleetScanner.release_run_lock(scanner, 'scan-lock-0001')

    assert set(operations) <= {'Query', 'GetItem', 'BatchGetItem', 'PutItem', 'DeleteItem'}, set(operations)
    assert {'Query', 'GetItem', 'PutItem', 'DeleteItem'} <= set(operations)


def target(key):
    return scanner_module.Target(HUB if key == 'self' else key, '' if key == 'self' else key, key, ('us-east-1',))


@pytest.mark.parametrize('cursor, expected', [
    ('', ['self', 'a1', 'a2', 'a3', 'a4']), ('a2', ['self', 'a2', 'a3', 'a4', 'a1']), ('a25', ['self', 'a3', 'a4', 'a1', 'a2']),
    ('a4', ['self', 'a4', 'a1', 'a2', 'a3']), ('zzz', ['self', 'a1', 'a2', 'a3', 'a4']), ('self', ['self', 'a1', 'a2', 'a3', 'a4'])])
def test_the_hub_leads_and_the_others_start_at_the_first_key_at_or_after_the_cursor(cursor, expected):
    shuffled = [target(k) for k in ('a3', 'a1', 'self', 'a4', 'a2')]
    assert [t.key for t in scanner_module._rotate(shuffled, cursor)] == expected


def test_a_target_is_failed_before_skipped_before_complete_whatever_the_order_of_its_units():
    targets = [target('self'), target('a1'), target('a2'), target('a3')]
    ok_unit = UnitResultFor('ok')
    results = {
        ('self', 'r', 's1'): ok_unit, ('self', 'r', 's2'): ok_unit,
        ('a1', 'r', 's1'): UnitResultFor('skipped_deadline'), ('a1', 'r', 's2'): UnitResultFor('error', access=True),
        ('a2', 'r', 's1'): UnitResultFor('error', access=True), ('a2', 'r', 's2'): UnitResultFor('skipped_deadline'),
        ('a3', 'r', 's1'): UnitResultFor('error'), ('a3', 'r', 's2'): UnitResultFor('skipped_deadline')}
    assert scanner_module._target_outcomes(targets, results) == {'self': 'complete', 'a1': 'failed', 'a2': 'failed', 'a3': 'skipped'}


def UnitResultFor(status, access=False):
    return snap.UnitResult(status, access_error=access)
