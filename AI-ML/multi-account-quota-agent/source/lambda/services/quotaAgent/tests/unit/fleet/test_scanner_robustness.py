# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How the scan treats time, load and errors: a unit cannot outlive the function, the workers do not pile onto one account,
the error list never holds the text of an exception, and a scan that has no time left still moves the rotation."""

import json
import threading
import time

import pytest

from fleet import detect
from fleet import scanner as scanner_module
from fleet.scanner import Target, _Plan, job_order
from tests.unit.fleet.fakes import HUB, SPOKE, FakeFactory, FakeQuotasClient, World, quota
from tests.unit.fleet.test_scanner_workloads import (NO_ALL, OTHER, BudgetClock, build, run, sole, standard_world, wl)
from workloads.models import virtual_all


# ---------------------------------------------------------------- a unit is bound to the clock of the Lambda

def test_a_unit_that_starts_just_before_the_guard_is_given_only_the_time_that_is_left_for_it(monkeypatch):
    """The listing used to be allowed 600 s whatever the Lambda had left, so a unit that started with 151 s left could be
    killed with the function, and with it the cursor, the snapshots and the audit record."""
    budgets = []

    def spy(sq, account_id, region, service, deadline, refresh=False):
        budgets.append(deadline - time.monotonic())
        return [], 'miss'

    monkeypatch.setattr(detect, 'list_quotas', spy)
    scanner, *_ = build(standard_world(), [virtual_all()])

    run(scanner, remaining_ms=lambda: scanner_module.TAIL_RESERVE_MS + 1_000)

    assert budgets and all(0 < budget <= 61.0 for budget in budgets), budgets      # 151 s left minus 90 s kept for the tail


def test_a_unit_with_plenty_of_time_keeps_its_own_list_budget(monkeypatch):
    budgets = []
    monkeypatch.setattr(detect, 'list_quotas', lambda sq, a, r, s, deadline, refresh=False: budgets.append(
        deadline - time.monotonic()) or ([], 'miss'))
    scanner, *_ = build(standard_world(), [virtual_all()])

    run(scanner, remaining_ms=lambda: 900_000)

    assert budgets and all(detect.LIST_BUDGET_SECONDS - 5 < budget <= detect.LIST_BUDGET_SECONDS for budget in budgets)


def test_the_guard_share_scales_with_the_guard_of_the_kind_of_scan(monkeypatch):
    budgets = []
    monkeypatch.setattr(detect, 'list_quotas', lambda sq, a, r, s, deadline, refresh=False: budgets.append(
        deadline - time.monotonic()) or ([], 'miss'))
    scanner, *_ = build(standard_world(), [virtual_all()])
    scanner.inline = True
    scanner.min_remaining_ms = scanner_module.SYNC_MIN_REMAINING_MS

    run(scanner, remaining_ms=lambda: 25_000)

    assert budgets and all(23.0 < budget <= 25.0 for budget in budgets), budgets      # an inline scan keeps 1.2 s of its 25


def test_a_unit_that_runs_out_of_its_time_ends_as_an_error_unit_and_the_scan_still_saves_its_state(monkeypatch):
    # With the whole guard kept for the tail a unit that starts at the guard has no time of its own: it ends at once.
    monkeypatch.setattr(scanner_module, 'UNIT_TAIL_KEEP_RATIO', 1.0)
    scanner, store, snapshots, audit, _ = build(standard_world(), [NO_ALL, wl('Web')])

    result = run(scanner, remaining_ms=lambda: scanner_module.TAIL_RESERVE_MS)

    assert result['errors'] == result['tasks_total'] == 2 and result['quotas_inspected'] == 0
    assert store.state is not None and snapshots.writes == ['web-ab12']
    errors = snapshots.written['web-ab12'].data['errors']
    assert {e['kind'] for e in errors} == {'TimeoutError'} and not any(e['code'] for e in errors)
    assert sole(audit)['details']['error_samples'][0]['error'].startswith('TimeoutError')


def test_the_cloudwatch_read_and_a_plugin_read_stop_at_the_deadline(monkeypatch):
    past = time.monotonic() - 1
    world = standard_world()
    factory = FakeFactory(world)
    with pytest.raises(TimeoutError):
        detect.scan_service(factory, [], client_account='', account_id=HUB, region='us-east-1', service_code='ec2',
                            deadline=past)

    class Provider:
        def supports(self, service, quota):
            return True

        def get_usage(self, *a, **k):
            raise AssertionError('the provider must not be called after the deadline')

    bare = World()
    bare.quotas[('', 'us-east-1', 'ec2')] = [quota('L-NO-METRIC')]
    with pytest.raises(TimeoutError):
        detect.scan_service(FakeFactory(bare), [Provider()], client_account='', account_id=HUB, region='us-east-1',
                            service_code='ec2', deadline=past - 100)


def test_without_a_deadline_the_scan_of_a_service_is_what_it_was():
    world = standard_world()
    result = detect.scan_service(FakeFactory(world), [], client_account='', account_id=HUB, region='us-east-1',
                                 service_code='ec2')
    assert result.quotas_inspected == 3 and {c.quota_code for c in result.candidates} == {'L-WARN', 'L-ERR'}


# ---------------------------------------------------------------- the order of the units

def plan_of(accounts, services=('ec2', 'lambda', 'sqs'), regions=('us-east-1',)):
    targets = [Target(HUB, '', 'hub', tuple(regions))] + [Target(a, a, a, tuple(regions)) for a in accounts]
    return _Plan(scopes=[], targets=targets, regions={t.key: tuple(regions) for t in targets},
                 needed={(t.key, r): list(services) for t in targets for r in regions}, observe_pct=None,
                 persist=False, rotate=False)


KEYS = [f'{100000000000 + i}' for i in range(1, 20)]


def test_the_first_units_belong_to_different_accounts_so_that_the_workers_do_not_pile_onto_one():
    plan = plan_of(KEYS)

    jobs = job_order(plan, 8)

    first = jobs[:8]
    assert len({(t.key, region) for t, region, _ in first}) == 8
    assert {service for _, _, service in first} == {'ec2'}                             # one service of each, in turn


def test_every_unit_is_in_the_order_exactly_once_and_the_services_of_a_group_keep_their_order():
    plan = plan_of(KEYS, regions=('us-east-1', 'eu-west-1'))

    jobs = job_order(plan, 8)

    expected = {(t.key, r, s) for t in plan.targets for r in plan.regions[t.key] for s in plan.needed[(t.key, r)]}
    assert len(jobs) == len(expected) and {(t.key, r, s) for t, r, s in jobs} == expected
    for target in plan.targets:
        for region in plan.regions[target.key]:
            assert [s for t, r, s in jobs if (t.key, r) == (target.key, region)] == ['ec2', 'lambda', 'sqs']


def test_the_groups_are_taken_a_chunk_at_a_time_in_the_order_of_the_plan_so_the_cursor_still_means_something():
    plan = plan_of(KEYS)
    groups = [(t.key, r) for t in plan.targets for r in plan.regions[t.key]]

    jobs = job_order(plan, 8)

    positions = {}
    for number, (target, region, _service) in enumerate(jobs):
        positions.setdefault((target.key, region), []).append(number)
    for chunk_start in range(0, len(groups), 8):
        chunk, following = groups[chunk_start:chunk_start + 8], groups[chunk_start + 8:chunk_start + 16]
        if following:
            assert max(max(positions[g]) for g in chunk) < min(min(positions[g]) for g in following)


def test_with_one_worker_the_order_is_the_plain_one_group_after_the_other():
    plan = plan_of(KEYS[:3])

    jobs = job_order(plan, 1)

    assert [(t.key, s) for t, _, s in jobs] == [(t.key, s) for t in plan.targets for s in ('ec2', 'lambda', 'sqs')]


def test_fewer_groups_than_workers_still_interleave_the_services_of_the_groups_that_there_are():
    plan = plan_of(KEYS[:2], services=('ec2', 'lambda'))

    assert [(t.key, s) for t, _, s in job_order(plan, 8)] == [
        ('self', 'ec2'), (KEYS[0], 'ec2'), (KEYS[1], 'ec2'), ('self', 'lambda'), (KEYS[0], 'lambda'), (KEYS[1], 'lambda')]


class Gauge:
    """Counts how many list calls run at the same moment per (account, Region), and across everything."""

    def __init__(self, hold):
        self.lock = threading.Lock()
        self.now, self.peak, self.across_now, self.across_peak = {}, {}, 0, 0
        self.hold = hold

    def enter(self, key):
        with self.lock:
            self.now[key] = self.now.get(key, 0) + 1
            self.peak[key] = max(self.peak.get(key, 0), self.now[key])
            self.across_now += 1
            self.across_peak = max(self.across_peak, self.across_now)
        time.sleep(self.hold)
        with self.lock:
            self.now[key] -= 1
            self.across_now -= 1


class GaugedQuotas(FakeQuotasClient):
    def __init__(self, world, key, gauge):
        super().__init__(world, key)
        self._gauge = gauge

    def list_service_quotas(self, **kwargs):
        self._gauge.enter(self._key)
        return super().list_service_quotas(**kwargs)


class GaugedFactory(FakeFactory):
    def __init__(self, world, gauge):
        super().__init__(world)
        self._gauge = gauge

    def client(self, service, *, account_id='', region=''):
        if service == 'service-quotas':
            return GaugedQuotas(self.world, (account_id, region), self._gauge)
        return super().client(service, account_id=account_id, region=region)


def gauged_scan(world, workload_services, *, hold=0.05):
    gauge = Gauge(hold)
    scanner, *_ = build(world, [NO_ALL, wl('Web', workload_services)])
    scanner._factory = GaugedFactory(world, gauge)
    result = run(scanner)
    return gauge, result


def test_one_account_and_region_is_read_by_at_most_two_units_at_a_time():
    """ListServiceQuotas allows 10 calls a second per account and Region; eight workers on one of them offered 32."""
    services = ('ec2', 'lambda', 'sqs', 'dynamodb', 'rds', 'ecs')
    world = standard_world(accounts=(), services=services)

    gauge, result = gauged_scan(world, services)

    assert result['tasks_total'] == 6 and result['errors'] == 0
    assert gauge.peak[('', 'us-east-1')] == scanner_module.MAX_UNITS_PER_ACCOUNT_REGION == 2


def test_the_cap_per_account_does_not_serialize_the_fleet():
    services = ('ec2', 'lambda')
    keys = [f'{100000000000 + i}' for i in range(1, 8)]
    world = standard_world(accounts=keys, services=services)

    gauge, result = gauged_scan(world, services, hold=0.2)

    assert result['tasks_total'] == 16 and result['errors'] == 0
    assert max(gauge.peak.values()) <= 2
    assert gauge.across_peak >= 4                                            # different accounts do run side by side


# ---------------------------------------------------------------- no exception text in the error list

def test_the_error_list_of_a_snapshot_never_holds_the_text_of_the_exception_that_the_scanner_caught():
    """The hub is listed as 'self' to every viewer: a role ARN or the real account id in an error would be theirs to read."""
    world = standard_world()
    leak = f'AccessDenied for arn:aws:iam::{HUB}:role/MultiAccountQuotaAgentSpokeRole while reading {SPOKE}'
    world.quotas[('', 'us-east-1', 'ec2')] = RuntimeError(leak)
    scanner, store, snapshots, audit, _ = build(world, [NO_ALL, wl('Web')])

    run(scanner)

    data = snapshots.written['web-ab12'].data
    assert [e['kind'] for e in data['errors']] == ['RuntimeError'] and data['errors'][0]['account_id'] == 'self'
    stored = json.dumps(data)
    assert HUB not in stored and 'MultiAccountQuotaAgentSpokeRole' not in stored and 'AccessDenied for' not in stored
    # The audit trail is for administrators and keeps up to 200 characters of the message, by design.
    sample = sole(audit)['details']['error_samples'][0]['error']
    assert sample.startswith('RuntimeError: AccessDenied for') and len(sample) <= 200


# ---------------------------------------------------------------- a scan with no time left still rotates fairly

def test_a_scan_that_starts_with_no_time_left_names_a_real_account_as_the_cursor_never_the_hub():
    world = standard_world(accounts=(SPOKE, OTHER))
    scanner, store, *_ = build(world, [virtual_all()])

    result = run(scanner, remaining_ms=lambda: 0)

    assert result['truncated'] is True and world.listed == []
    assert result['next_cursor'] == min(SPOKE, OTHER) == store.state['next_cursor']       # not 'self': that would restart at the top


def test_a_scan_that_cannot_start_a_unit_after_the_first_keeps_walking_the_list(monkeypatch):
    monkeypatch.setattr(scanner_module, 'MAX_WORKERS', 1)                 # one worker: the order of the units is the plan's
    world = standard_world(accounts=(SPOKE, OTHER))
    scanner, store, *_ = build(world, [NO_ALL, wl('Web')])

    result = run(scanner, remaining_ms=BudgetClock(calls=1))              # the hub only

    assert result['next_cursor'] == min(SPOKE, OTHER) and result['targets_completed'] == 1
