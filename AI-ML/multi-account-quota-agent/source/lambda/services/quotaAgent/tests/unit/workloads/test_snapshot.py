# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""build_snapshot (pure) and SnapshotStore on moto."""

import json
import zlib
from decimal import Decimal

import pytest
from botocore.exceptions import ClientError

from workloads import snapshot as snap
from workloads.snapshot import SnapshotStore, SnapshotUnreadable

from .helpers import Clock
from .snapshot_helpers import (DEADLINE, NOW, UNREACHABLE, build, candidate, entry_of, failed, ok, rows_of, spread,
                               workload)

A, B, C = '210987654321', '555566667777', '444455556666'


def test_counts_are_sums_of_the_account_entries_and_health_follows_them():
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2'), (A, 'eu-west-1', 'ec2')]
    results = {
        units[0]: ok(candidate('L-1', 95), candidate('L-2', 85), inspected=10, trackable=8, measured=6, queries=8),
        units[1]: ok(candidate('L-3', 65), inspected=20, trackable=10, measured=9, queries=10),
        units[2]: ok(candidate('L-4', 92), inspected=5, trackable=5, measured=5, queries=5),
    }
    snapshot = build(workload(), units, results, ['self', A])

    assert snapshot.counts == {'critical': 2, 'warning': 1, 'watch': 1, 'inspected': 35, 'trackable': 23, 'measured': 20,
                               'metric_queries': 23}
    assert snapshot.health == 'CRITICAL' and snapshot.max_utilization_pct == 95.0
    hub, account = entry_of(snapshot, 'self'), entry_of(snapshot, A)
    assert hub == ['self', 1, 1, 0, 10, 8, 6, 8, 95.0, 0, NOW, 0]
    assert account == [A, 1, 0, 1, 25, 15, 14, 15, 92.0, 0, NOW, 0]
    assert snapshot.data['rows_total'] == 4 and snapshot.accounts_n == 2 and snapshot.data['by_account_total'] == 2
    assert snapshot.closest == {'account_id': 'self', 'service': 'ec2', 'quota_name': 'Quota L-1', 'utilization_pct': 95.0}


@pytest.mark.parametrize('values, health', [
    ([95.0], 'CRITICAL'), ([85.0], 'WARNING'), ([65.0], 'HEALTHY'), ([], 'HEALTHY')])
def test_health_is_critical_then_warning_then_healthy(values, health):
    units = [('self', 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: ok(*[candidate(f'L-{i}', v) for i, v in enumerate(values)])}, ['self'])
    assert snapshot.health == health


def test_nothing_measured_is_no_data_and_never_healthy():
    units = [('self', 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: ok(inspected=40, trackable=0, measured=0, queries=0)}, ['self'])
    assert snapshot.health == 'NO_DATA' and snapshot.counts['inspected'] == 40 and snapshot.counts['measured'] == 0
    assert snap.health_for({'measured': 3, 'critical': 0, 'warning': 0}) == 'HEALTHY'


def test_partial_coverage_never_changes_the_health():
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-1', 65)), units[1]: DEADLINE}
    snapshot = build(workload(), units, results, ['self', A])
    assert snapshot.health == 'HEALTHY' and snapshot.coverage['partial'] is True


def test_watch_rows_are_present_at_the_workloads_level_and_absent_below_it():
    units = [('self', 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-1', 52), candidate('L-2', 58), candidate('L-3', 61), candidate('L-4', 79.9))}
    low = build(workload(watch_threshold_pct=50), units, results, ['self'])
    default = build(workload(watch_threshold_pct=60), units, results, ['self'])
    assert [r[1] for r in rows_of(low)] == ['L-4', 'L-3', 'L-2', 'L-1'] and low.counts['watch'] == 4
    assert [r[1] for r in rows_of(default)] == ['L-4', 'L-3'] and default.counts['watch'] == 2
    assert {r['status'] for r in default.data['rows']} == {'WATCH'}


def test_two_workloads_slice_the_same_results_by_their_own_units_and_level():
    units_all = [('self', 'us-east-1', 'ec2'), ('self', 'us-east-1', 'sqs'), (A, 'us-east-1', 'ec2')]
    results = {units_all[0]: ok(candidate('L-1', 95)), units_all[1]: ok(candidate('L-2', 85, service='sqs')),
               units_all[2]: ok(candidate('L-3', 70))}
    web = build(workload(workload_id='web-ab12', services=('ec2',)), [units_all[0], units_all[2]], results, ['self', A])
    queues = build(workload(workload_id='queues-ab12', services=('sqs',), watch_threshold_pct=75), [units_all[1]],
                   results, ['self'])
    assert [r[1] for r in rows_of(web)] == ['L-1', 'L-3'] and web.counts['critical'] == 1 and web.accounts_n == 2
    assert [r[1] for r in rows_of(queues)] == ['L-2'] and queues.accounts_n == 1
    assert {r['service'] for r in queues.data['rows']} == {'sqs'}


def test_new_marks_only_findings_the_deduper_admitted():
    units = [('self', 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-1', 95), candidate('L-2', 85), candidate('L-3', 70))}
    admitted = {('self', 'us-east-1', 'ec2', 'L-1'), ('self', 'us-east-1', 'ec2', 'L-3')}
    snapshot = build(workload(), units, results, ['self'], admitted=admitted)
    flags = {r['quota_code']: r.get('new') for r in snapshot.data['rows']}
    assert flags == {'L-1': True, 'L-2': None, 'L-3': None}       # a Watch row is never new, even if admitted


def test_the_row_carries_the_documented_fields():
    units = [('self', 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: ok(candidate('L-1', 91.234, name='Running vCPUs', adjustable=False))}, ['self'])
    assert snapshot.data['rows'] == [{
        'account_id': 'self', 'region': 'us-east-1', 'service': 'ec2', 'quota_name': 'Running vCPUs', 'quota_code': 'L-1',
        'current_usage': 91.234, 'limit': 100.0, 'utilization_pct': 91.234, 'status': 'ERROR', 'adjustable': False}]


def test_rows_are_sorted_by_utilization_then_account_region_service_code():
    units = [(A, 'us-east-1', 'ec2'), ('self', 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-B', 90), candidate('L-A', 90)), units[1]: ok(candidate('L-C', 90), candidate('L-D', 99))}
    snapshot = build(workload(), units, results, [A, 'self'])
    assert rows_of(snapshot) == [('self', 'L-D', 99), (A, 'L-A', 90), (A, 'L-B', 90), ('self', 'L-C', 90)]


def test_the_five_worst_rows_of_each_account_are_kept_and_the_counts_stay_exact():
    units = [('self', 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: ok(*[candidate(f'L-{i}', 99 - i * 0.5) for i in range(12)])}, ['self'])
    assert [r[1] for r in rows_of(snapshot)] == [f'L-{i}' for i in range(5)]
    assert snapshot.counts['critical'] == 12 and snapshot.data['rows_total'] == 12


def test_at_most_1500_rows_overall_are_kept_and_the_counts_are_exact():
    keys, units, results = spread([f'{i:012d}' for i in range(400)], 5)
    snapshot = build(workload(), units, results, keys)
    assert len(snapshot.data['rows']) == 1500 and snapshot.counts['critical'] == 2000
    assert snapshot.data['rows_total'] == 2000
    assert max(sum(1 for r in snapshot.data['rows'] if r['account_id'] == k) for k in keys) <= 5


def test_every_account_with_findings_keeps_its_worst_row_when_the_global_cap_bites():
    keys = [f'{i:012d}' for i in range(1000)]
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {u: ok(*[candidate(f'L-{i}', 99.0 - i * 0.1 - n * 1e-4) for i in range(5)]) for n, u in enumerate(units)}
    snapshot = build(workload(), units, results, keys)
    kept = {r['account_id'] for r in snapshot.data['rows']}
    assert len(snapshot.data['rows']) == 1500 and kept == set(keys)
    assert snapshot.counts['critical'] == 5000


def test_the_by_account_table_is_sorted_by_severity_and_capped_at_1500_with_the_true_total():
    keys = [f'{i:012d}' for i in range(1600)]
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {u: ok(candidate('L-1', 95) if n == 1599 else candidate('L-1', 65)) for n, u in enumerate(units)}
    snapshot = build(workload(), units, results, keys)
    table = snapshot.data['by_account']['rows']
    assert len(table) == 1500 and snapshot.data['by_account_total'] == 1600 and snapshot.accounts_n == 1600
    assert table[0][0] == keys[1599] and table[0][1] == 1
    assert [e[0] for e in table[1:4]] == keys[:3]
    assert snapshot.data['by_account']['cols'] == list(snap.COLUMNS)


def test_a_failed_unit_is_an_error_with_a_code_and_a_kind_and_never_a_message():
    units = [('self', 'us-east-1', 'ec2'), ('self', 'us-east-1', 'sqs')]
    results = {units[0]: failed('Throttling', 'ClientError'), units[1]: ok(candidate('L-1', 91))}
    snapshot = build(workload(services=('ec2', 'sqs')), units, results, ['self'])
    assert snapshot.data['errors'] == [{'account_id': 'self', 'region': 'us-east-1', 'service': 'ec2',
                                        'code': 'Throttling', 'kind': 'ClientError'}]
    assert snapshot.coverage['units_error'] == 1 and snapshot.coverage['targets_complete'] == 1
    assert entry_of(snapshot, 'self')[snap.C_ERRORS] == 1 and snapshot.counts['critical'] == 1


def test_errors_are_capped_at_25_and_access_errors_come_first():
    keys = [f'{i:012d}' for i in range(40)]
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {u: failed('Throttling') for u in units}
    results[units[39]] = failed('AccessDenied', access=True)
    snapshot = build(workload(), units, results, keys)
    assert len(snapshot.data['errors']) == 25 and snapshot.data['errors'][0]['code'] == 'AccessDenied'
    assert snapshot.coverage['units_error'] == 40


def test_by_service_counts_only_the_units_refreshed_in_this_scan():
    units = [('self', 'us-east-1', 'ec2'), ('self', 'us-east-1', 'sqs'), (A, 'us-east-1', 'ec2'), (A, 'us-east-1', 'sqs')]
    results = {units[0]: ok(candidate('L-1', 95), inspected=10, trackable=5, measured=5), units[1]: ok(inspected=4, trackable=0, measured=0, queries=0),
               units[2]: DEADLINE, units[3]: DEADLINE}
    snapshot = build(workload(services=('ec2', 'sqs')), units, results, ['self', A])
    by_service = {s['service']: s for s in snapshot.data['by_service']}
    assert by_service['ec2'] == {'service': 'ec2', 'critical': 1, 'warning': 0, 'watch': 0, 'inspected': 10, 'trackable': 5,
                                 'measured': 5, 'errors': 0, 'accounts': 1}
    assert by_service['sqs']['trackable'] == 0 and by_service['sqs']['inspected'] == 4


def test_a_skipped_target_shows_the_previous_entry_and_rows_flagged_stale():
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    first = build(workload(), units, {units[0]: ok(candidate('L-1', 91)), units[1]: ok(candidate('L-2', 96), candidate('L-3', 85))},
                  ['self', A], admitted={(A, 'us-east-1', 'ec2', 'L-2')})
    second = build(workload(), units, {units[0]: ok(candidate('L-1', 65)), units[1]: DEADLINE}, ['self', A],
                   scan_id='scan-0002-abcd', scanned_at=NOW + 3600, previous=first, now=NOW + 3700)

    assert entry_of(second, A) == [A, 1, 1, 0, 10, 8, 6, 8, 96.0, 0, NOW, 1]
    assert entry_of(second, 'self')[snap.C_STALE] == 0 and entry_of(second, 'self')[snap.C_CRITICAL] == 0
    carried = [r for r in second.data['rows'] if r['account_id'] == A]
    assert [r['quota_code'] for r in carried] == ['L-2', 'L-3'] and all('new' not in r for r in carried)
    assert second.counts['critical'] == 1 and second.counts['warning'] == 1
    coverage = second.coverage
    assert (coverage['partial'], coverage['targets_skipped'], coverage['targets_carried'], coverage['targets_never_scanned'],
            coverage['targets_complete'], coverage['units_skipped']) == (True, 1, 1, 0, 1, 1)


def test_the_units_a_skipped_target_did_run_are_discarded_so_data_never_mixes():
    units = [(A, 'us-east-1', 'ec2'), (A, 'us-east-1', 'sqs')]
    results = {units[0]: ok(candidate('L-1', 99)), units[1]: DEADLINE}
    snapshot = build(workload(services=('ec2', 'sqs')), units, results, [A])
    assert entry_of(snapshot, A) == [A, 0, 0, 0, 0, 0, 0, 0, 0.0, 0, None, 1]
    assert snapshot.data['rows'] == [] and snapshot.counts['critical'] == 0 and snapshot.coverage['targets_never_scanned'] == 1
    assert snapshot.data['by_service'] == []


def test_a_failed_target_is_carried_forward_and_carries_its_errors():
    units = [(A, 'us-east-1', 'ec2'), (A, 'us-east-1', 'sqs'), (A, 'eu-west-1', 'ec2')]
    good = {u: ok(candidate('L-1', 93)) for u in units}
    first = build(workload(services=('ec2', 'sqs')), units, good, [A])
    results = {units[0]: failed('AccessDenied', access=True), units[1]: UNREACHABLE, units[2]: UNREACHABLE}
    second = build(workload(services=('ec2', 'sqs')), units, results, [A], scanned_at=NOW + 600, previous=first, now=NOW + 700)

    entry = entry_of(second, A)
    assert entry[snap.C_STALE] == 1 and entry[snap.C_SCANNED] == NOW and entry[snap.C_CRITICAL] == 3
    assert entry[snap.C_ERRORS] == 1
    assert second.coverage['targets_failed'] == 1 and second.coverage['targets_skipped'] == 0
    assert second.coverage['units_unreachable'] == 2 and second.coverage['targets_carried'] == 1
    assert second.coverage['partial'] is False
    assert second.data['errors'][0]['code'] == 'AccessDenied'


def test_a_target_never_scanned_before_shows_zeros_and_no_scan_time():
    units = [(A, 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: failed(access=True)}, [A])
    assert entry_of(snapshot, A) == [A, 0, 0, 0, 0, 0, 0, 0, 0.0, 1, None, 1]
    assert snapshot.coverage['targets_never_scanned'] == 1 and snapshot.coverage['targets_failed'] == 1


@pytest.mark.parametrize('change', ['hash', 'age'])
def test_carry_forward_needs_the_same_scope_and_data_at_most_48_hours_old(change):
    units = [(A, 'us-east-1', 'ec2')]
    first = build(workload(), units, {units[0]: ok(candidate('L-1', 93))}, [A])
    kwargs = {'previous': first, 'now': NOW + 172800}
    current = workload()
    if change == 'hash':
        current = workload(services=('ec2', 'sqs'))
        units = [(A, 'us-east-1', 'ec2'), (A, 'us-east-1', 'sqs')]
    else:
        kwargs['now'] = NOW + 172801
    snapshot = build(current, units, {u: DEADLINE for u in units}, [A], **kwargs)
    assert entry_of(snapshot, A)[snap.C_SCANNED] is None and snapshot.coverage['targets_never_scanned'] == 1


def test_carry_forward_holds_at_exactly_48_hours():
    units = [(A, 'us-east-1', 'ec2')]
    first = build(workload(), units, {units[0]: ok(candidate('L-1', 93))}, [A])
    second = build(workload(), units, {units[0]: DEADLINE}, [A], previous=first, now=NOW + 172800)
    assert entry_of(second, A)[snap.C_SCANNED] == NOW and second.counts['critical'] == 1


def test_a_carried_entry_is_dropped_48_hours_after_its_own_scan_not_after_the_previous_snapshot():
    """Every hourly snapshot is a fresh `previous`, so a bound on the age of the previous snapshot never trips while an
    account stays unreachable: its last numbers (and a stale CRITICAL) used to stay for ever. The bound belongs to the entry."""
    units = [(A, 'us-east-1', 'ec2')]
    previous = build(workload(), units, {units[0]: ok(candidate('L-1', 93))}, [A])
    for hour in range(1, 48):
        at = NOW + hour * 3600
        previous = build(workload(), units, {units[0]: failed('AccessDenied', access=True)}, [A], scanned_at=at,
                         previous=previous, now=at + 5)
        assert entry_of(previous, A)[snap.C_SCANNED] == NOW and previous.counts['critical'] == 1, hour
    assert previous.coverage['targets_carried'] == 1 and previous.health == 'CRITICAL'      # still inside the 48 hours

    at = NOW + 48 * 3600                     # five seconds past the 48 hours of the entry
    previous = build(workload(), units, {units[0]: failed('AccessDenied', access=True)}, [A], scanned_at=at,
                     previous=previous, now=at + 5)

    entry = entry_of(previous, A)
    assert entry[snap.C_SCANNED] is None and entry[snap.C_CRITICAL] == 0
    assert previous.counts['critical'] == 0 and previous.health != 'CRITICAL'
    assert previous.coverage['targets_never_scanned'] == 1 and previous.coverage['targets_carried'] == 0
    assert rows_of(previous) == []
    later = build(workload(), units, {units[0]: DEADLINE}, [A], scanned_at=at + 3600, previous=previous, now=at + 3605)
    assert entry_of(later, A)[snap.C_SCANNED] is None and later.counts['critical'] == 0     # and it stays expired


def test_each_carried_entry_ages_on_its_own_when_the_accounts_were_scanned_at_different_times():
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    first = build(workload(), units, {units[0]: ok(candidate('L-1', 93)), units[1]: ok(candidate('L-2', 91))}, ['self', A])
    # The hub is scanned again 40 hours later; A is skipped each time. 10 hours after that A's entry is 50 hours old.
    middle_at = NOW + 40 * 3600
    middle = build(workload(), units, {units[0]: ok(candidate('L-1', 94)), units[1]: DEADLINE}, ['self', A],
                   scanned_at=middle_at, previous=first, now=middle_at + 5)
    assert entry_of(middle, A)[snap.C_SCANNED] == NOW and middle.counts['critical'] == 2
    last_at = NOW + 50 * 3600
    last = build(workload(), units, {units[0]: ok(candidate('L-1', 95)), units[1]: DEADLINE}, ['self', A],
                 scanned_at=last_at, previous=middle, now=last_at + 5)
    assert entry_of(last, 'self')[snap.C_SCANNED] == last_at
    assert entry_of(last, A)[snap.C_SCANNED] is None and last.counts['critical'] == 1      # only the hub's own finding is left


def test_a_name_or_group_change_keeps_the_scope_hash_so_carry_forward_survives():
    units = [(A, 'us-east-1', 'ec2')]
    first = build(workload(), units, {units[0]: ok(candidate('L-1', 93))}, [A])
    renamed = workload(name='Other name', allowed_groups=('team-a',), scan_enabled=False, revision=9)
    second = build(renamed, units, {units[0]: DEADLINE}, [A], previous=first, now=NOW + 100)
    assert second.counts['critical'] == 1 and second.config_revision == 9


def test_coverage_carries_the_plan_numbers_and_the_unit_totals():
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    snapshot = build(workload(), units, {units[0]: ok(), units[1]: failed('Throttling')}, ['self', A],
                     entries_unmatched=2, targets_pending_role=3, targets_no_region=1)
    assert snapshot.coverage == {
        'partial': False, 'targets_expected': 2, 'targets_complete': 2, 'targets_skipped': 0, 'targets_carried': 0,
        'targets_never_scanned': 0, 'targets_failed': 0, 'targets_pending_role': 3, 'targets_no_region': 1,
        'entries_unmatched': 2, 'units_total': 2, 'units_error': 1, 'units_skipped': 0, 'units_unreachable': 0, 'errors': 1}


def test_the_header_carries_the_scan_identity_and_the_scope():
    units = [('self', 'us-east-1', 'ec2')]
    w = workload()
    snapshot = build(w, units, {units[0]: ok()}, ['self'], mode='manual', duration_ms=987)
    assert (snapshot.scan_id, snapshot.scanned_at, snapshot.duration_ms, snapshot.mode) == ('scan-0001-abcd', NOW, 987, 'manual')
    assert snapshot.config_revision == 4 and snapshot.scope_hash == w.scope_hash()
    assert snapshot.schedule_interval_seconds == 10800 and snapshot.data['v'] == 1


def test_snapshot_never_contains_the_hub_account_id_or_exception_text():
    hub_real = '111122223333'
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-1', 95)),
               units[1]: failed('AccessDenied', 'ClientError', access=True)}
    snapshot = build(workload(), units, results, ['self', A])
    text = json.dumps([snapshot.data, snapshot.counts, snapshot.coverage, snapshot.closest, snapshot.by_account_rows])
    assert hub_real not in text and 'arn:aws' not in text and 'User:' not in text
    assert '"self"' in text and snapshot.data['errors'][0]['kind'] == 'ClientError'


def realistic_world(accounts=1500, rows_per_account=5):
    import random
    rng = random.Random(7)
    keys = [''.join(rng.choice('0123456789') for _ in range(12)) for _ in range(accounts)]
    keys = list(dict.fromkeys(keys))
    units = [(k, rng.choice(['us-east-1', 'eu-west-1']), 'ec2') for k in keys]
    results = {}
    for unit in units:
        results[unit] = ok(*[candidate(f'L-{rng.randrange(10 ** 8):08X}', round(rng.uniform(60, 99.9), 2), name=(
            f'Number of {rng.choice(["instances", "volumes", "rules", "gateways"])} per {rng.choice(["Region", "VPC", "account"])} '
            f'{rng.randrange(10 ** 6)}')) for _ in range(rows_per_account)])
    return keys, units, results


def test_a_snapshot_of_1500_accounts_and_7500_rows_compresses_under_350000_bytes():
    keys, units, results = realistic_world(1500, 5)
    snapshot = build(workload(), units, results, keys)
    blob = snap.encode(snapshot.data)
    assert snapshot.accounts_n == len(keys) and len(blob) <= 350_000
    assert len(snapshot.data['rows']) == 1500 and snapshot.data['rows_total'] == 7500 == sum(snapshot.counts[k] for k in ('critical', 'warning', 'watch'))
    assert len(json.dumps(snapshot.data)) < 1_048_576


def test_fit_halves_the_rows_then_drops_the_by_account_tail_and_keeps_the_totals():
    keys, units, results = realistic_world(300, 5)
    snapshot = build(workload(), units, results, keys)
    data = json.loads(json.dumps(snapshot.data))
    rows_before, table_before = len(data['rows']), len(data['by_account']['rows'])
    blob = snap._fit(data, limit=9_000)
    assert len(blob) <= 9_000 and len(data['rows']) < rows_before and len(data['by_account']['rows']) <= table_before
    assert data['rows_total'] == snapshot.data['rows_total'] and data['by_account_total'] == 300
    assert data['rows'] == snapshot.data['rows'][:len(data['rows'])]            # the highest rows survive
    squeezed = json.loads(json.dumps(snapshot.data))
    assert snap._fit(squeezed, limit=1) and squeezed['rows'] == [] and squeezed['by_account']['rows'] == []


# ------------------------------------------------------------------------------------------ SnapshotStore

@pytest.fixture
def clock():
    return Clock(float(NOW + 60))


@pytest.fixture
def store(ddb, clock):
    return SnapshotStore('qs-state', ddb, clock=clock, sleep=lambda seconds: None)


def sample(w=None, scanned_at=NOW, scan_id='scan-0001-abcd', value=95, **kwargs):
    w = w or workload()
    units = [('self', 'us-east-1', 'ec2'), (A, 'us-east-1', 'ec2')]
    results = {units[0]: ok(candidate('L-1', value)), units[1]: ok(candidate('L-2', 85))}
    return build(w, units, results, ['self', A], scanned_at=scanned_at, scan_id=scan_id, now=scanned_at + 5, **kwargs)


def test_write_stores_latest_summary_and_a_history_point_with_the_documented_ttls(store, state_table):
    snapshot = sample()
    assert store.write(snapshot) == 'written'

    latest = state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'LATEST'})['Item']
    summary = state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'SUMMARY'})['Item']
    history = state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'H#20251009T0853Z'})['Item']
    assert latest['ttl'] == summary['ttl'] == NOW + 7 * 86400 and history['ttl'] == NOW + 30 * 86400
    assert latest['scan_id'] == summary['scan_id'] == 'scan-0001-abcd' and latest['health'] == 'CRITICAL'
    assert json.loads(zlib.decompress(latest['data'].value))['v'] == 1
    assert summary['accounts_n'] == 2 and summary['schedule_interval_seconds'] == 10800
    assert summary['closest']['utilization_pct'] == Decimal('95') and len(zlib.decompress(summary['by_account_z'].value)) > 10
    assert 'data' not in summary and 'by_account_z' not in latest
    assert set(history) == {'pk', 'sk', 'schema_version', 'counts', 'health', 'max_utilization_pct', 'partial', 'scanned_at', 'ttl'}
    assert 'metric_queries' not in history['counts'] and history['partial'] is False


def test_latest_round_trips_the_snapshot(store):
    snapshot = sample()
    store.write(snapshot)
    read = store.latest('checkout-ab12')
    assert read.scan_id == snapshot.scan_id and read.scanned_at == NOW and read.counts == snapshot.counts
    assert read.data == json.loads(json.dumps(snapshot.data)) and read.health == 'CRITICAL'
    assert read.coverage == snapshot.coverage and read.accounts_n == 2 and read.by_account_rows == snapshot.by_account_rows
    assert read.closest == snapshot.closest and read.max_utilization_pct == 95.0
    assert store.latest('nothing-ab12') is None


def test_summaries_come_from_the_summary_items_in_one_batch(ddb, clock):
    operations = []
    ddb.meta.client.meta.events.register('before-call.dynamodb.*', lambda model, **kw: operations.append(model.name))
    store = SnapshotStore('qs-state', ddb, clock=clock, sleep=lambda seconds: None)
    for name in ('a-ab12', 'b-ab12'):
        store.write(sample(workload(workload_id=name)))
    operations.clear()

    found = store.summaries(['a-ab12', 'b-ab12', 'a-ab12', 'missing-ab12'])

    assert set(found) == {'a-ab12', 'b-ab12'} and operations == ['BatchGetItem']
    summary = found['a-ab12']
    assert summary.data is None and summary.accounts_n == 2 and len(summary.by_account_rows) == 2
    assert summary.counts['critical'] == 1 and summary.closest['account_id'] == 'self'


def test_summaries_retry_unprocessed_keys_three_times_with_back_off(ddb, clock):
    class Flaky:
        def __init__(self, real):
            self.real, self.calls = real, 0

        def Table(self, name):
            return self.real.Table(name)

        def batch_get_item(self, RequestItems):
            self.calls += 1
            table = next(iter(RequestItems))
            if self.calls <= 3:
                return {'Responses': {table: []}, 'UnprocessedKeys': {table: RequestItems[table]}}
            return self.real.batch_get_item(RequestItems=RequestItems)

    real_store = SnapshotStore('qs-state', ddb, clock=clock, sleep=lambda s: None)
    real_store.write(sample())
    pauses = []
    flaky = Flaky(ddb)
    store = SnapshotStore('qs-state', flaky, clock=clock, sleep=pauses.append)
    assert set(store.summaries(['checkout-ab12'])) == {'checkout-ab12'} and flaky.calls == 4 and len(pauses) == 3
    assert pauses == sorted(pauses) and pauses[0] > 0

    always = Flaky(ddb)
    always.calls = -100
    gave_up = SnapshotStore('qs-state', always, clock=clock, sleep=lambda s: None)
    assert gave_up.summaries(['checkout-ab12']) == {} and always.calls == -96


def test_more_than_a_hundred_summaries_use_several_batches(ddb, clock):
    sizes = []

    class Counting:
        def __init__(self, real):
            self.real = real

        def Table(self, name):
            return self.real.Table(name)

        def batch_get_item(self, RequestItems):
            sizes.append(len(next(iter(RequestItems.values()))['Keys']))
            return self.real.batch_get_item(RequestItems=RequestItems)

    store = SnapshotStore('qs-state', Counting(ddb), clock=clock, sleep=lambda s: None)
    assert store.summaries([f'w{i}-ab12' for i in range(250)]) == {} and sizes == [100, 100, 50]


def test_the_newest_scan_wins_and_an_older_one_is_superseded(store, state_table):
    assert store.write(sample(scanned_at=NOW + 600, scan_id='scan-new-0001', value=99)) == 'written'
    assert store.write(sample(scanned_at=NOW, scan_id='scan-old-0001', value=91)) == 'superseded'
    assert store.write(sample(scanned_at=NOW + 600, scan_id='scan-new-0001', value=99)) == 'superseded'
    assert store.latest('checkout-ab12').scan_id == 'scan-new-0001'
    assert store.summaries(['checkout-ab12'])['checkout-ab12'].scan_id == 'scan-new-0001'
    assert not state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'H#20251009T0853Z'}).get('Item')


def test_a_later_scan_replaces_both_items_and_adds_a_history_point(store, state_table):
    store.write(sample(scanned_at=NOW, scan_id='scan-0001-aaaa'))
    store.write(sample(scanned_at=NOW + 10800, scan_id='scan-0002-bbbb', value=65))
    assert store.latest('checkout-ab12').scan_id == 'scan-0002-bbbb'
    points = store.history('checkout-ab12', 7)
    assert [p['scanned_at'] for p in points] == [NOW, NOW + 10800]
    assert [p['counts']['critical'] for p in points] == [1, 0]


def test_a_duplicate_history_minute_is_ignored(store):
    store.write(sample(scanned_at=NOW, scan_id='scan-0001-aaaa'))
    assert store.write(sample(scanned_at=NOW + 1, scan_id='scan-0002-bbbb')) == 'written'
    assert len(store.history('checkout-ab12', 1)) == 1


def test_history_is_oldest_first_limited_to_the_window_and_the_item_count(store, clock):
    start = NOW - 10 * 86400
    for i in range(0, 10 * 24, 6):
        store.write(sample(scanned_at=start + i * 3600, scan_id=f'scan-{i:04d}-abcd'))
    clock.now = float(NOW)
    week = store.history('checkout-ab12', 7)
    assert week and [p['scanned_at'] for p in week] == sorted(p['scanned_at'] for p in week)
    assert min(p['scanned_at'] for p in week) >= NOW - 7 * 86400
    assert len(store.history('checkout-ab12', 1)) == 4 or len(store.history('checkout-ab12', 1)) == 5
    assert len(store.history('checkout-ab12', 30)) == 40 and len(store.history('checkout-ab12', 99)) == 40


def test_a_snapshot_past_its_ttl_reads_as_absent_even_before_dynamodb_deletes_it(store, clock):
    store.write(sample())
    clock.now = float(NOW + 7 * 86400 + 1)
    assert store.latest('checkout-ab12') is None and store.summaries(['checkout-ab12']) == {}
    assert store.history('checkout-ab12', 30)[0]['scanned_at'] == NOW          # history lives 30 days


def test_an_unreadable_blob_or_an_unknown_version_raises_unreadable(store, state_table):
    store.write(sample())
    key = {'pk': 'WLSNAP#checkout-ab12', 'sk': 'LATEST'}
    item = state_table.get_item(Key=key)['Item']
    state_table.put_item(Item={**item, 'data': b'not zlib'})
    with pytest.raises(SnapshotUnreadable):
        store.latest('checkout-ab12')
    state_table.put_item(Item={**item, 'data': zlib.compress(json.dumps({'v': 2, 'rows': []}).encode())})
    with pytest.raises(SnapshotUnreadable):
        store.latest('checkout-ab12')
    state_table.put_item(Item={**item, 'data': zlib.compress(b'{broken')})
    with pytest.raises(SnapshotUnreadable):
        store.latest('checkout-ab12')


def test_an_unreadable_summary_is_left_out_of_the_batch(store, state_table):
    store.write(sample())
    item = state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'SUMMARY'})['Item']
    state_table.put_item(Item={**item, 'by_account_z': b'garbage'})
    assert store.summaries(['checkout-ab12']) == {}


def test_a_failed_summary_write_is_logged_counted_and_does_not_undo_latest(ddb, clock, state_table, caplog):
    class FailingSummary:
        def __init__(self, real):
            self.real = real

        def Table(self, name):
            table = self.real.Table(name)
            original = table.put_item

            def put_item(**kwargs):
                if kwargs['Item']['sk'] == 'SUMMARY':
                    raise ClientError({'Error': {'Code': 'ProvisionedThroughputExceededException', 'Message': 'x'}}, 'PutItem')
                return original(**kwargs)

            table.put_item = put_item
            return table

    store = SnapshotStore('qs-state', FailingSummary(ddb), clock=clock, sleep=lambda s: None)
    assert store.write(sample()) == 'written' and store.failures == 1
    assert store.latest('checkout-ab12') is not None
    assert 'summary write failed' in caplog.text and 'L-1' not in caplog.text and 'checkout' in caplog.text


def test_a_failed_latest_write_raises_so_the_scanner_can_count_it(ddb, clock):
    class Failing:
        def Table(self, name):
            class T:
                @staticmethod
                def put_item(**kwargs):
                    raise ClientError({'Error': {'Code': 'ProvisionedThroughputExceededException', 'Message': 'x'}}, 'PutItem')
            return T()

    store = SnapshotStore('qs-state', Failing(), clock=clock)
    with pytest.raises(ClientError):
        store.write(sample())


def test_delete_removes_latest_and_summary_and_leaves_history(store, state_table):
    store.write(sample())
    store.delete('checkout-ab12')
    assert store.latest('checkout-ab12') is None and store.summaries(['checkout-ab12']) == {}
    assert len(store.history('checkout-ab12', 1)) == 1
    store.delete('checkout-ab12')                         # nothing left: still silent


def test_the_snapshot_store_issues_only_get_put_delete_query_and_batch_get(ddb, clock):
    operations = []
    ddb.meta.client.meta.events.register('before-call.dynamodb.*', lambda model, **kw: operations.append(model.name))
    store = SnapshotStore('qs-state', ddb, clock=clock, sleep=lambda s: None)
    store.write(sample()), store.latest('checkout-ab12'), store.summaries(['checkout-ab12'])
    store.history('checkout-ab12', 7), store.delete('checkout-ab12')
    assert set(operations) == {'PutItem', 'GetItem', 'BatchGetItem', 'Query', 'DeleteItem'}


def test_a_snapshot_over_the_item_cap_is_refused_before_any_write(store, state_table):
    import random
    import string
    rng = random.Random(3)
    snapshot = sample()
    snapshot.data['rows'] = [{'x': ''.join(rng.choice(string.ascii_letters + string.digits) for _ in range(100))}
                             for _ in range(8000)]
    with pytest.raises(ValueError):
        store.write(snapshot)
    assert state_table.get_item(Key={'pk': 'WLSNAP#checkout-ab12', 'sk': 'LATEST'}).get('Item') is None


def test_the_store_needs_a_table():
    with pytest.raises(ValueError):
        SnapshotStore()


def test_the_summary_of_1500_accounts_stays_within_the_list_read_budget():
    """A list of 50 workloads of 1,500 accounts reads at most 50 x 30 KB."""
    keys, units, results = realistic_world(1500, 5)
    snapshot = build(workload(), units, results, keys)
    table = SnapshotStore._summary_blob(snapshot.by_account_rows)
    header = json.dumps({k: v for k, v in SnapshotStore._header(snapshot).items()}, default=str)
    assert len(snapshot.by_account_rows) == 1500 and len(table) + len(header) < 30_000
