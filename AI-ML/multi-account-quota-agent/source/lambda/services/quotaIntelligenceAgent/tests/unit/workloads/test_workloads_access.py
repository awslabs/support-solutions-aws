# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Visibility and restriction: a viewer never receives a number, id or alias of an account they may not use."""

import json
import re

import pytest

from workloads import access

from .helpers import ACCOUNT_A, ACCOUNT_B, ACCOUNT_C, ORG, OU_DEV, OU_PROD, account, approver_ctx, ctx_for
from .selection_fake import FakeRegistry
from .snapshot_helpers import DEADLINE, NOW, build, candidate, ok, workload


def make_workload(accounts=('*',), groups=(), **changes):
    return workload(accounts=tuple(accounts), allowed_groups=tuple(groups), **changes)


@pytest.fixture
def registry():
    return FakeRegistry([
        account(ACCOUNT_A, 'Team A prod', groups=('team-a',)),
        account(ACCOUNT_B, 'Team B prod', groups=('team-b',)),
        account(ACCOUNT_C, 'Org member', groups=('team-a', 'team-b'), org=ORG, ou_path=(OU_PROD,)),
    ])


def viewer_for(registry, sub='sub-bob', groups=('team-a',)):
    return access.build_viewer(ctx_for(sub, groups), registry)


# ---------------------------------------------------------------------------------------------- visibility

def test_an_approver_sees_every_workload_without_the_account_list_being_read(registry):
    viewer = access.build_viewer(approver_ctx(), registry, need_accounts=False)
    assert viewer.is_approver and viewer.accessible_ids is None and registry.list_calls == 0
    assert access.can_view(make_workload(accounts=(ACCOUNT_B,), groups=('nobody',)), viewer)


def test_one_account_listing_serves_the_whole_request(registry):
    viewer = viewer_for(registry)
    for entries in (('*',), (ACCOUNT_A,), ('self',), (ORG,), (f'{ORG}/{OU_PROD}',)):
        access.can_view(make_workload(accounts=entries), viewer)
    assert registry.list_calls == 1


@pytest.mark.parametrize('entries, visible', [
    (('*',), True), (('self',), True), ((ACCOUNT_A,), True), ((ACCOUNT_B,), False), ((ACCOUNT_B, ACCOUNT_A), True),
    ((ORG,), True), ((f'{ORG}/{OU_PROD}',), True), ((f'{ORG}/{OU_DEV}',), False), (('o-zzzzzzzzzz',), False),
    (('999999999999',), False)])
def test_a_workload_is_visible_when_some_selector_resolves_to_an_account_the_caller_may_use(registry, entries, visible):
    assert access.can_view(make_workload(accounts=entries), viewer_for(registry)) is visible


def test_groups_only_narrow_and_an_empty_list_inherits_account_access(registry):
    team_a = viewer_for(registry, groups=('team-a',))
    assert access.can_view(make_workload(groups=('team-a',)), team_a)
    assert not access.can_view(make_workload(groups=('team-b',)), team_a)
    assert access.can_view(make_workload(groups=('team-b', 'team-a')), team_a)
    stranger = viewer_for(registry, 'sub-eve', ())
    assert access.can_view(make_workload(accounts=('*',)), stranger)           # the hub makes `*` visible to everyone
    assert not access.can_view(make_workload(accounts=(ACCOUNT_A,)), stranger)
    assert not access.can_view(make_workload(accounts=('*',), groups=('team-a',)), stranger)


def test_a_group_never_grants_access_to_accounts(registry):
    stranger = viewer_for(registry, 'sub-eve', ('ops',))
    assert not access.can_view(make_workload(accounts=(ACCOUNT_A, ACCOUNT_B), groups=('ops',)), stranger)


def test_aliases_come_from_the_listing_and_unknown_ids_get_their_last_four_digits(registry):
    viewer = viewer_for(registry)
    assert access.alias_for('self', viewer) == 'This account' and access.alias_for(ACCOUNT_A, viewer) == 'Team A prod'
    assert access.alias_for('777788889999', viewer) == 'Account ...9999'


# --------------------------------------------------------------------------------------------- restriction

FLEET = 49


def fleet():
    """A hub plus 49 registered accounts; the viewer's group owns the first two. Every account has distinct numbers."""
    views = [account(f'{100000000000 + i}', f'Acct {i:02d}', groups=('team-a',) if i < 2 else ('team-x',)) for i in range(FLEET)]
    keys = ['self'] + [v.account_id for v in views]
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {}
    for n, unit in enumerate(units):
        rows = [candidate(f'L-{n}-{j}', 99.0 - j) for j in range(1 + n % 3)] + [candidate(f'W-{n}', 82.0)]
        results[unit] = ok(*rows, inspected=1000 + 7 * n, trackable=500 + 3 * n, measured=400 + 2 * n, queries=300 + n)
    return FakeRegistry(views), keys, units, results


def test_a_viewer_gets_counts_recomputed_from_the_accounts_they_may_use():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    viewer = viewer_for(registry)
    mine = ['self'] + keys[1:3]

    restricted, full = access.restrict(snapshot, viewer)

    expected = {'critical': 0, 'warning': 0, 'watch': 0, 'inspected': 0, 'trackable': 0, 'measured': 0, 'metric_queries': 0}
    for n, key in enumerate(keys):
        if key in mine:
            expected['critical'] += 1 + n % 3
            expected['warning'] += 1
            expected['inspected'] += 1000 + 7 * n
            expected['trackable'] += 500 + 3 * n
            expected['measured'] += 400 + 2 * n
            expected['metric_queries'] += 300 + n
    assert restricted.counts == expected and full is False
    assert snapshot.counts['critical'] > restricted.counts['critical'] * 10
    assert {e[0] for e in restricted.data['by_account']['rows']} == set(mine)
    assert {r['account_id'] for r in restricted.data['rows']} == set(mine)
    assert restricted.data['by_account_total'] == 3 and restricted.accounts_n == 3
    assert restricted.data['rows_total'] == expected['critical'] + expected['warning'] + expected['watch']
    assert restricted.data['by_service'] is None and restricted.health == 'CRITICAL' and restricted.max_utilization_pct == 99.0


def test_a_viewer_who_may_use_every_account_gets_the_by_service_table_and_is_full():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    everyone = access.build_viewer(ctx_for('sub-all', ('team-a', 'team-x')), registry)
    restricted, full = access.restrict(snapshot, everyone)
    assert full is True and restricted.data['by_service'] == snapshot.data['by_service']
    assert restricted.counts == snapshot.counts


def test_an_approver_gets_the_snapshot_untouched_and_full():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    restricted, full = access.restrict(snapshot, access.build_viewer(approver_ctx(), registry))
    assert restricted is snapshot and full is True


def test_a_table_cut_at_1500_entries_is_never_called_full_for_a_viewer():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    snapshot.data['by_account_total'] = 2000                      # entries beyond the stored table exist
    everyone = access.build_viewer(ctx_for('sub-all', ('team-a', 'team-x')), registry)
    assert access.restrict(snapshot, everyone)[1] is False


def test_the_coverage_a_viewer_receives_is_recomputed_from_their_own_entries_only():
    registry, keys, units, results = fleet()
    results[units[5]] = DEADLINE                                   # a hidden account was skipped: partial for the fleet
    snapshot = build(workload(), units, results, keys)
    assert snapshot.coverage['partial'] is True
    viewer = viewer_for(registry)
    restricted, _ = access.restrict(snapshot, viewer)
    assert restricted.coverage == {'partial': False, 'targets_expected': 3, 'targets_carried': 0, 'targets_never_scanned': 0}

    first = build(workload(), units, {u: ok(candidate('L-1', 91)) for u in units}, keys)
    results[units[1]] = DEADLINE                                   # now one of the viewer's own accounts is skipped
    second = build(workload(), units, results, keys, previous=first, now=NOW + 60, scanned_at=NOW + 30)
    restricted, _ = access.restrict(second, viewer)
    assert restricted.coverage == {'partial': True, 'targets_expected': 3, 'targets_carried': 1, 'targets_never_scanned': 0}


def test_a_summary_is_restricted_the_same_way_and_loses_the_closest_quota():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    summary = access.Snapshot(**{**snapshot.__dict__, 'data': None})
    restricted = access.restrict_summary(summary, viewer_for(registry))
    direct, _ = access.restrict(snapshot, viewer_for(registry))
    assert restricted.counts == direct.counts and restricted.health == direct.health and restricted.closest is None
    assert restricted.coverage == direct.coverage and restricted.accounts_n == 3
    assert access.is_restricted(summary, restricted, viewer_for(registry)) is True
    approver = access.build_viewer(approver_ctx(), registry)
    assert access.restrict_summary(summary, approver) is summary and not access.is_restricted(summary, summary, approver)


def test_a_viewer_who_may_use_every_account_of_the_snapshot_is_not_told_that_the_view_is_restricted():
    """The banner 'You see only part of this workload' belongs to a viewer who keeps fewer accounts than the snapshot has."""
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    summary = access.Snapshot(**{**snapshot.__dict__, 'data': None})
    everyone = access.build_viewer(ctx_for('sub-all', ('team-a', 'team-x')), registry)

    seen = access.restrict_summary(summary, everyone)

    assert seen.accounts_n == summary.accounts_n == FLEET + 1
    assert access.is_restricted(summary, seen, everyone) is False


def test_one_account_short_is_restricted_and_the_count_decides_not_the_group_names():
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    summary = access.Snapshot(**{**snapshot.__dict__, 'data': None})
    almost = access.build_viewer(ctx_for('sub-most', ('team-a',)), registry)
    seen = access.restrict_summary(summary, almost)
    assert len(seen.by_account_rows) == 3 and access.is_restricted(summary, seen, almost) is True
    assert access.is_restricted(summary, replace_rows(seen, summary.accounts_n - 1), almost) is True
    assert access.is_restricted(summary, replace_rows(seen, summary.accounts_n), almost) is False


def replace_rows(snapshot, count):
    from dataclasses import replace
    return replace(snapshot, by_account_rows=[['x'] * 12 for _ in range(count)])


def test_the_error_list_of_a_viewer_names_only_their_accounts():
    registry, keys, units, results = fleet()
    from .snapshot_helpers import failed
    results[units[2]] = failed('Throttling')
    results[units[30]] = failed('Throttling')
    snapshot = build(workload(), units, results, keys)
    restricted, _ = access.restrict(snapshot, viewer_for(registry))
    assert [e['account_id'] for e in restricted.data['errors']] == [keys[2]]


def test_at_most_200_rows_go_to_a_viewer():
    keys = ['self']
    registry = FakeRegistry([])
    units = [('self', 'us-east-1', 'ec2'), ('self', 'eu-west-1', 'ec2'), ('self', 'ap-south-1', 'ec2')]
    results = {u: ok(*[candidate(f'L-{u[1]}-{i}', 99 - i * 0.01) for i in range(5)]) for u in units}
    snapshot = build(workload(), units, results, keys)
    snapshot.data['rows'] = [dict(snapshot.data['rows'][0], quota_code=f'Q-{i}', utilization_pct=99 - i / 100) for i in range(400)]
    restricted, _ = access.restrict(snapshot, access.build_viewer(ctx_for('sub-eve', ()), registry))
    assert len(restricted.data['rows']) == 200


def test_viewer_with_few_accounts_sees_their_own_critical_rows_when_the_fleet_has_thousands():
    keys = [f'{300000000000 + i}' for i in range(1000)]
    mine = keys[-3:]                                                  # the lowest-ranked ids under every tie break
    views = [account(k, f'Acct {k[-4:]}', groups=('team-a',) if k in mine else ('team-x',)) for k in keys]
    units = [(k, 'us-east-1', 'ec2') for k in keys]
    results = {u: ok(*[candidate(f'L-{i}', 99.0 - i * 0.01) for i in range(5)]) for u in units}
    snapshot = build(workload(), units, results, keys)
    assert snapshot.counts['critical'] == 5000 and len(snapshot.data['rows']) == 1500

    restricted, full = access.restrict(snapshot, access.build_viewer(ctx_for('sub-bob', ('team-a',)), FakeRegistry(views)))

    assert restricted.counts['critical'] == 15 and not full
    assert {r['account_id'] for r in restricted.data['rows']} == set(mine)
    assert len(restricted.data['rows']) >= 3


# ---------------------------------------------------------------------------------- the sweep over responses

def integers(value, found=None):
    found = set() if found is None else found
    if isinstance(value, bool):
        return found
    if isinstance(value, int):
        found.add(value)
    elif isinstance(value, dict):
        for v in value.values():
            integers(v, found)
    elif isinstance(value, (list, tuple)):
        for v in value:
            integers(v, found)
    return found


def shape(snapshot, viewer, full):
    """What the API sends for a snapshot (api/workloads builds the same fields from these)."""
    return {
        'counts': snapshot.counts, 'health': snapshot.health, 'max': snapshot.max_utilization_pct,
        'coverage': snapshot.coverage, 'rows': snapshot.data['rows'], 'rows_total': snapshot.data['rows_total'],
        'by_account': [access.entry_dict(e, viewer) for e in snapshot.data['by_account']['rows']],
        'by_account_total': snapshot.data['by_account_total'], 'by_service': snapshot.data['by_service'],
        'errors': snapshot.data['errors'], 'view': {'full': full, 'accounts_visible': len(snapshot.data['by_account']['rows'])},
        'closest': snapshot.closest}


@pytest.mark.parametrize('sub, groups, own', [
    ('sub-bob', ('team-a',), 2), ('sub-grp', ('team-a', 'team-y'), 2), ('sub-hub', (), 0), ('sub-eve', ('ops',), 0)])
def test_viewer_never_sees_foreign_accounts_in_any_response(sub, groups, own):
    registry, keys, units, results = fleet()
    snapshot = build(workload(), units, results, keys)
    viewer = access.build_viewer(ctx_for(sub, groups), registry)
    mine = {'self'} | set(keys[1:1 + own])
    hidden = set(keys) - mine

    restricted, full = access.restrict(snapshot, viewer)
    body = shape(restricted, viewer, full)
    text = json.dumps(body)

    for account_id in hidden:
        assert account_id not in text
    for number in range(own, FLEET):
        assert f'Acct {number:02d}' not in text

    hidden_totals = {k: sum(e[i] for e in snapshot.data['by_account']['rows'] if e[0] in hidden)
                     for k, i in (('critical', 1), ('warning', 2), ('watch', 3), ('inspected', 4), ('trackable', 5),
                                  ('measured', 6), ('queries', 7))}
    global_totals = {k: snapshot.counts[k] for k in ('critical', 'warning', 'inspected', 'trackable', 'measured', 'metric_queries')}
    forbidden = {50, 49, 47, 48, snapshot.accounts_n, snapshot.data['by_account_total'], snapshot.data['rows_total'],
                 *hidden_totals.values(), *global_totals.values()}
    forbidden = {n for n in forbidden if n > 5}                  # a legitimate 0, 1 or 2 may equal a small total
    leaked = integers(body) & forbidden
    assert not leaked, leaked
    assert body['by_account_total'] == len(mine) and body['view']['accounts_visible'] == len(mine)
    assert {a['account_id'] for a in body['by_account']} == mine


def test_the_workload_object_a_viewer_gets_has_no_selector_or_group():
    text = json.dumps(make_workload(accounts=(ACCOUNT_B, f'{ORG}/{OU_DEV}'), groups=('team-b',)).public(False, accounts_visible=2))
    assert ACCOUNT_B not in text and ORG not in text and 'team-b' not in text and 'sub-alice' not in text
    assert not re.search(r'\d{12}', text)
