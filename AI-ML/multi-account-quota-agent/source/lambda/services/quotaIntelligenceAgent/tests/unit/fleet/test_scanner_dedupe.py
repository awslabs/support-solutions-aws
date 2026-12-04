# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the scan offers to the deduper: findings that a cooldown holds do not use up the window, the one waiting longest
goes first, and a scan that has to hold findings back says so.

The deduper decides with a conditional write per finding (about 25 ms each), so the scan offers it at most
MAX_ADMIT_CANDIDATES findings. Before this change the window was filled with the highest ranked findings, most of them in
their cooldown, and everything below about rank 100 was never announced.
"""

from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

from src.dedupe import ProactiveDeduper
from src.fleet.scanner import MAX_ADMIT_CANDIDATES, FleetScanner
from src.plugins import PluginRegistry
from tests.unit.fleet.fakes import (HUB, FakeAdmission, FakeAudit, FakeBudget, FakeDeduper, FakeFactory, RecordingNotifier,
                                    RecordingSummarizer, World, quota)
from tests.unit.fleet.test_scanner import NOTIFIER, Ctx

STACK_LIMIT = 50


def world_of(count, base=89.0, step=0.01):
    """`count` quotas of one service whose utilization falls with the number: L-0000 is the highest."""
    world = World()
    world.accounts = world.accounts[:1]
    world.quotas[('', 'us-east-1', 'ec2')] = [quota(f'L-{i:04d}', metric=f'm-{i}') for i in range(count)]
    world.current.update({f'm-{i}': [base - i * step] for i in range(count)})
    return world


def scanner_for(world, deduper, *, budget=None, summarizer=None):
    return FleetScanner(
        factory=FakeFactory(world), registry=PluginRegistry.from_config([{'id': NOTIFIER}]), deduper=deduper,
        audit=FakeAudit(), budget=budget or FakeBudget([]), summarizer_factory=lambda: summarizer or RecordingSummarizer(),
        hub_account_id=HUB, audit_top_n=0)


def run(scanner):
    return scanner.run(Ctx(), service_codes=['ec2'])


def codes(deduper):
    return [call[3] for call in deduper.calls]


@pytest.fixture(autouse=True)
def _clean():
    RecordingNotifier.DELIVERIES.clear()
    yield
    RecordingNotifier.DELIVERIES.clear()


def test_findings_in_their_cooldown_are_dropped_before_the_window_and_counted():
    world = world_of(700)
    deduper = FakeDeduper(held={f'L-{i:04d}' for i in range(200)})
    result = run(scanner_for(world, deduper))

    assert codes(deduper) == [f'L-{i:04d}' for i in range(200, 200 + MAX_ADMIT_CANDIDATES)]    # the next 300, not the held ones
    assert result['skipped_cooldown'] == 200 and result['skipped_overflow'] == 200 and result['new_findings'] == 300
    assert deduper.looks == [700]                                                             # one look at every finding


def test_nothing_held_keeps_the_ranking_of_before():
    world = world_of(350)
    deduper = FakeDeduper()
    result = run(scanner_for(world, deduper))

    assert codes(deduper) == [f'L-{i:04d}' for i in range(MAX_ADMIT_CANDIDATES)]
    assert result['skipped_overflow'] == 50 and result['skipped_cooldown'] == 0


def test_within_a_severity_the_finding_waiting_longest_is_offered_first_and_an_error_goes_before_a_warning():
    world = World()
    world.accounts = world.accounts[:1]
    world.quotas[('', 'us-east-1', 'ec2')] = [quota(c, metric=f'm-{c}') for c in ('L-A', 'L-B', 'L-C', 'L-D', 'L-E')]
    world.current.update({'m-L-A': [88.0], 'm-L-B': [87.0], 'm-L-C': [86.0], 'm-L-D': [95.0], 'm-L-E': [85.0]})
    deduper = FakeDeduper(last_admitted={'L-A': 5000, 'L-C': 1000, 'L-D': 9000, 'L-E': 3000})     # L-B was never announced

    run(scanner_for(world, deduper))

    assert codes(deduper) == ['L-D', 'L-B', 'L-C', 'L-E', 'L-A']


def test_when_the_look_fails_the_scan_goes_on_with_the_ranking_of_before():
    world = world_of(5)
    deduper = FakeDeduper(look_raises=RuntimeError('dynamodb is down'))

    result = run(scanner_for(world, deduper))

    assert codes(deduper) == [f'L-{i:04d}' for i in range(5)] and result['new_findings'] == 5
    assert result['errors'] == 1


def test_a_deduper_without_the_look_is_used_as_it_is():
    class Plain:
        def __init__(self):
            self.calls = []

        def admit(self, *args):
            self.calls.append(args)
            return FakeAdmission(True)

        def release(self, *args):
            pass

    plain = Plain()
    result = run(scanner_for(world_of(4), plain))

    assert len(plain.calls) == 4 and result['new_findings'] == 4


def test_findings_held_back_by_the_daily_cap_are_named_in_the_summary_the_notifiers_get():
    world = world_of(6)
    deduper = FakeDeduper(decisions={f'L-{i:04d}': FakeAdmission(False, 'daily_cap') for i in (3, 4, 5)})
    result = run(scanner_for(world, deduper, budget=FakeBudget([True]), summarizer=RecordingSummarizer('Model summary.')))

    [(findings, summary)] = RecordingNotifier.DELIVERIES
    assert len(findings) == 3 and result['skipped_daily_cap'] == 3
    assert summary.startswith('Model summary. ')
    assert '3 more findings are waiting for the daily limit of notifications' in summary
    assert 'the dashboard lists all of them' in summary


def test_the_plain_summary_says_it_too_and_so_does_a_scan_that_offered_only_part_of_its_findings():
    world = world_of(MAX_ADMIT_CANDIDATES + 20)
    run(scanner_for(world, FakeDeduper()))              # no model budget: the plain summary goes out

    [(findings, summary)] = RecordingNotifier.DELIVERIES
    assert len(findings) == MAX_ADMIT_CANDIDATES
    assert summary.startswith(f'{MAX_ADMIT_CANDIDATES} quota finding(s) across 1 account(s)')
    assert '20 more findings are waiting for the daily limit of notifications' in summary


def test_once_the_daily_limit_is_used_up_nothing_more_is_offered_to_the_deduper():
    """An offer after the limit writes a cooldown row and deletes it again; the delete also erases when the finding was
    last announced, which the rotation needs."""
    deduper = FakeDeduper(slots=3)
    result = run(scanner_for(world_of(8), deduper))

    assert codes(deduper) == ['L-0000', 'L-0001', 'L-0002']
    assert result['new_findings'] == 3 and result['skipped_daily_cap'] == 5
    assert '5 more findings are waiting' in RecordingNotifier.DELIVERIES[0][1]


def test_a_limit_that_is_already_used_up_means_no_offer_and_no_notification_but_the_count_is_kept():
    deduper = FakeDeduper(slots=0)
    result = run(scanner_for(world_of(6), deduper))

    assert deduper.calls == [] and result['new_findings'] == 0 and result['skipped_daily_cap'] == 6
    assert RecordingNotifier.DELIVERIES == []


def test_an_unreadable_limit_falls_back_to_deciding_at_every_offer():
    deduper = FakeDeduper()
    deduper.daily_slots_left = lambda: (_ for _ in ()).throw(RuntimeError('dynamodb is down'))

    result = run(scanner_for(world_of(4), deduper))

    assert len(deduper.calls) == 4 and result['new_findings'] == 4


def test_nothing_is_added_when_nothing_was_held_back():
    run(scanner_for(world_of(3), FakeDeduper(), budget=FakeBudget([True]), summarizer=RecordingSummarizer('Model summary.')))

    assert RecordingNotifier.DELIVERIES[0][1] == 'Model summary.'


# ---------------------------------------------------------------- the whole thing against the real deduper
# A large fleet (hundreds of findings, a window of 300, a cap of 50 a day, a scan every 3 hours) scaled down: 45 findings, a
# window of 30 and a cap of 10. The dynamics are the same and the run is short.

DAY0 = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()
WINDOW = 30
CAP = 10


class Clock:
    def __init__(self):
        self.now = DAY0

    def __call__(self):
        return self.now


@pytest.fixture
def state_table():
    with mock_aws():
        ddb = boto3.resource('dynamodb', region_name='us-east-1')
        ddb.create_table(
            TableName='state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}])
        yield ddb


def simulate(state_table, monkeypatch, *, findings, days, interval_hours=3):
    """Run the scan every `interval_hours` for `days` days against the real deduper; {quota code: [announcement times]}."""
    monkeypatch.setenv('PROACTIVE_DAILY_MAX', str(CAP))
    monkeypatch.setattr('src.fleet.scanner.MAX_ADMIT_CANDIDATES', WINDOW)
    clock = Clock()
    deduper = ProactiveDeduper('state', state_table, clock, scope='FLEET')
    scanner = scanner_for(world_of(findings, base=89.0, step=0.02), deduper)
    announced = {}
    for _ in range(days * 24 // interval_hours):
        RecordingNotifier.DELIVERIES.clear()
        run(scanner)
        for batch, _summary in RecordingNotifier.DELIVERIES:
            for finding in batch:
                announced.setdefault(finding.quota_code, []).append(clock.now)
        clock.now += interval_hours * 3600
    return announced


def per_day(announced):
    counts = {}
    for times in announced.values():
        for moment in times:
            day = int((moment - DAY0) // 86400)
            counts[day] = counts.get(day, 0) + 1
    return counts


def test_every_finding_is_announced_in_turn_when_there_are_more_than_the_window_and_the_daily_cap_allow(state_table, monkeypatch):
    announced = simulate(state_table, monkeypatch, findings=45, days=6)

    assert set(announced) == {f'L-{i:04d}' for i in range(45)}                   # none starves, also the ones below the window
    for code, times in announced.items():
        assert all(later - earlier >= 86400 for earlier, later in zip(times, times[1:])), (code, times)
    assert max(per_day(announced).values()) <= CAP                                # the daily cap still holds


def test_a_fleet_that_needs_many_days_is_worked_through_in_rotation_and_repeats_only_after_a_full_pass(state_table, monkeypatch):
    announced = simulate(state_table, monkeypatch, findings=35, days=9)

    assert set(announced) == {f'L-{i:04d}' for i in range(35)}
    first_round = {code: times[0] for code, times in announced.items()}
    repeats = [times[1] for times in announced.values() if len(times) > 1]
    assert repeats and min(repeats) > max(first_round.values()) - 86400            # nobody is announced twice before all were once
    assert max(per_day(announced).values()) <= CAP
