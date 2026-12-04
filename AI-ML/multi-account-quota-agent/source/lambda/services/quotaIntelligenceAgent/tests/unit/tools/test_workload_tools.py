# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""list_workloads and workload_overview: read-only, snapshot-backed, and cut down to the accounts the caller may use."""

import json
import time
from types import SimpleNamespace

import pytest

import workloads
from accounts.factory import reset_client_factory
from context import reset_current_context, set_current_context
from tests.unit.workloads.conftest import ddb  # noqa: F401  (fixture shared with the workloads tests)
from tests.unit.workloads.helpers import ACCOUNT_A, ACCOUNT_B, account, approver_ctx, ctx_for
from tests.unit.workloads.selection_fake import FakeRegistry
from tests.unit.workloads.snapshot_helpers import build, candidate, ok
from tools import core_tools
from tools.workloads import list_workloads, workload_overview
from workloads.snapshot import SnapshotStore
from workloads.store import WorkloadStore

NOW = int(time.time())


@pytest.fixture
def world(ddb, monkeypatch):
    """Two registered accounts (team-a, team-b), three workloads and a snapshot for two of them."""
    monkeypatch.setenv('STATE_TABLE', 'qs-state')
    monkeypatch.delenv('FLEET_SCAN_SCHEDULE', raising=False)
    registry = FakeRegistry([account(ACCOUNT_A, 'Team A prod', groups=('team-a',)),
                             account(ACCOUNT_B, 'Team B prod', groups=('team-b',))])
    reset_client_factory(SimpleNamespace(registry=registry, client=lambda *a, **k: (_ for _ in ()).throw(
        AssertionError('the workload tools call no AWS API'))))
    store, snapshots = WorkloadStore('qs-state', ddb), SnapshotStore('qs-state', ddb)
    base = {'description': '', 'regions': [], 'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True}
    both = store.create('sub-alice', {**base, 'name': 'Both teams', 'services': ['ec2', 'sqs'], 'accounts': [ACCOUNT_A, ACCOUNT_B]})
    only_b = store.create('sub-alice', {**base, 'name': 'Team B only', 'services': ['ec2'], 'accounts': [ACCOUNT_B],
                                        'allowed_groups': ['team-b']})
    unscanned = store.create('sub-alice', {**base, 'name': 'Not yet scanned', 'services': ['ec2'], 'accounts': ['self']})
    units = [(k, 'us-east-1', 'ec2') for k in ('self', ACCOUNT_A, ACCOUNT_B)]
    results = {units[0]: ok(candidate('L-H', 91), inspected=30, trackable=20, measured=20),
               units[1]: ok(candidate('L-A', 95, name='Team A quota'), candidate('L-A2', 85), inspected=20, trackable=10, measured=10),
               units[2]: ok(candidate('L-B', 99, name='Team B quota'), inspected=40, trackable=40, measured=40)}
    stored = build(both, units, results, ['self', ACCOUNT_A, ACCOUNT_B], scanned_at=NOW - 3600, now=NOW)
    snapshots.write(stored)
    only = build(only_b, [units[2]], results, [ACCOUNT_B], scanned_at=NOW - 3600, now=NOW, scan_id='scan-0002-abcd')
    snapshots.write(only)
    yield SimpleNamespace(store=store, snapshots=snapshots, both=both, only_b=only_b, unscanned=unscanned)
    reset_client_factory(None)


def call(tool, ctx, **kwargs):
    token = set_current_context(ctx)
    try:
        return json.loads(tool(**kwargs))
    finally:
        reset_current_context(token)


def team_a():
    return ctx_for('sub-bob', ('team-a',))


def test_the_tools_are_the_last_two_core_tools_and_make_no_aws_target():
    assert [t.tool_name for t in core_tools()][-2:] == ['list_workloads', 'workload_overview']
    spec = {t.tool_name: t.tool_spec for t in core_tools()}['workload_overview']
    assert spec['inputSchema']['json']['properties'].keys() == {'workload_id', 'include_trend', 'top_n'}
    assert 'quota_health_summary' in spec['description'] and 'scan_live_quotas' in spec['description']
    assert len(spec['description']) < 700


def test_an_approver_lists_every_workload_with_health_counts_and_age(world):
    result = call(list_workloads, approver_ctx())
    by_id = {w['workload_id']: w for w in result['workloads']}
    assert result['count'] == 4 and set(by_id) == {'all', world.both.workload_id, world.only_b.workload_id, world.unscanned.workload_id}
    both = by_id[world.both.workload_id]
    assert both['health'] == 'CRITICAL' and both['counts']['critical'] == 3 and both['name'] == 'Both teams'
    assert both['scanned_at'].endswith('Z') and both['stale'] is False
    assert by_id[world.unscanned.workload_id] == {'workload_id': world.unscanned.workload_id, 'name': 'Not yet scanned',
                                                  'health': 'NO_DATA', 'counts': None, 'scanned_at': None, 'stale': False}


def test_a_viewer_lists_only_visible_workloads_with_counts_from_their_own_accounts(world):
    result = call(list_workloads, team_a())
    by_id = {w['workload_id']: w for w in result['workloads']}
    assert world.only_b.workload_id not in by_id and world.both.workload_id in by_id
    counts = by_id[world.both.workload_id]['counts']
    assert counts['critical'] == 2 and counts['warning'] == 1 and counts['inspected'] == 50
    text = json.dumps(result)
    assert ACCOUNT_B not in text and 'Team B' not in text


def test_the_overview_returns_the_documented_shape(world):
    result = call(workload_overview, approver_ctx(), workload_id=world.both.workload_id)
    assert result['data_state'] == 'SNAPSHOT' and result['name'] == 'Both teams' and result['health'] == 'CRITICAL'
    assert set(result) == {'workload_id', 'name', 'data_state', 'scanned_at', 'age_seconds', 'stale', 'scope_changed', 'health',
                           'counts', 'coverage', 'closest', 'by_account', 'by_service', 'trend', 'note'}
    assert [row['quota_code'] for row in result['closest']] == ['L-B', 'L-A', 'L-H', 'L-A2']
    assert result['closest'][0]['account_alias'] == 'Team B prod' and result['age_seconds'] >= 3600
    assert [a['account_id'] for a in result['by_account']] == [ACCOUNT_A, ACCOUNT_B, 'self']
    assert result['by_service'][0]['service'] == 'ec2' and result['trend'] is None and result['scope_changed'] is False
    assert 'quota_health_summary' in result['note'] and 'scan_live_quotas' in result['note']


def test_top_n_limits_the_closest_rows_and_has_bounds(world):
    assert len(call(workload_overview, approver_ctx(), workload_id=world.both.workload_id, top_n=2)['closest']) == 2
    for bad in (0, 51, -1, True, 'ten'):
        assert call(workload_overview, approver_ctx(), workload_id=world.both.workload_id, top_n=bad)['error'] == 'invalid_top_n'
    assert call(workload_overview, approver_ctx(), workload_id=world.both.workload_id, top_n=50)['data_state'] == 'SNAPSHOT'


def test_the_trend_is_added_on_request_for_an_approver(world):
    result = call(workload_overview, approver_ctx(), workload_id=world.both.workload_id, include_trend=True)
    assert [point['critical'] for point in result['trend']] == [3] and set(result['trend'][0]) == {'ts', 'critical', 'warning', 'watch'}


def test_a_viewer_with_some_of_the_accounts_gets_restricted_numbers_no_services_and_no_trend(world):
    result = call(workload_overview, team_a(), workload_id=world.both.workload_id, include_trend=True)
    assert result['counts']['critical'] == 2 and result['by_service'] is None and result['trend'] is None
    assert {row['account_id'] for row in result['closest']} == {'self', ACCOUNT_A}
    assert {a['account_id'] for a in result['by_account']} == {'self', ACCOUNT_A}
    assert 'only some of the accounts' in result['note']
    assert result['coverage'] == {'partial': False, 'targets_expected': 2, 'targets_carried': 0, 'targets_never_scanned': 0}
    text = json.dumps(result)
    assert ACCOUNT_B not in text and 'Team B' not in text and 'L-B' not in text


def test_hidden_and_unknown_workloads_give_the_same_error(world):
    hidden = call(workload_overview, team_a(), workload_id=world.only_b.workload_id)
    unknown = call(workload_overview, team_a(), workload_id='nothing-ab12')
    assert hidden == unknown == {'error': 'workload_not_found', 'message': 'Workload not found'}


def test_a_malformed_id_is_refused_without_a_lookup(world):
    assert call(workload_overview, approver_ctx(), workload_id='Not An Id')['error'] == 'invalid_workload_id'
    assert call(workload_overview, approver_ctx(), workload_id='')['error'] == 'invalid_workload_id'


def test_a_workload_without_a_scan_says_so(world):
    result = call(workload_overview, approver_ctx(), workload_id=world.unscanned.workload_id)
    assert result['data_state'] == 'NO_SNAPSHOT' and result['health'] == 'NO_DATA' and 'next scheduled scan' in result['note']


def test_an_old_or_changed_workload_is_flagged_in_the_note(world, monkeypatch):
    monkeypatch.setenv('FLEET_SCAN_SCHEDULE', 'rate(1 minute)')
    world.store.update('sub-alice', world.both.workload_id, {
        'name': 'Both teams', 'description': '', 'services': ['ec2'], 'accounts': [ACCOUNT_A], 'regions': [],
        'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True}, 1)
    result = call(workload_overview, approver_ctx(), workload_id=world.both.workload_id)
    assert result['stale'] is True and result['scope_changed'] is True
    assert 'older than the schedule' in result['note'] and 'changed after this scan' in result['note']


def test_an_unreadable_stored_snapshot_is_reported_as_no_snapshot(world, ddb):
    table = ddb.Table('qs-state')
    key = {'pk': f'WLSNAP#{world.both.workload_id}', 'sk': 'LATEST'}
    table.put_item(Item={**table.get_item(Key=key)['Item'], 'data': b'garbage'})
    assert call(workload_overview, approver_ctx(), workload_id=world.both.workload_id)['data_state'] == 'NO_SNAPSHOT'


def test_the_tools_call_no_aws_api(world):
    # the fake factory in the fixture raises on any client() call
    call(list_workloads, approver_ctx())
    call(workload_overview, team_a(), workload_id=world.both.workload_id)


def test_a_store_failure_gives_the_model_a_plain_error_not_a_stack_trace(world, monkeypatch):
    monkeypatch.setattr(workloads, 'workload_store', lambda: (_ for _ in ()).throw(RuntimeError('table gone 123456789012')))
    for result in (call(list_workloads, approver_ctx()), call(workload_overview, approver_ctx(), workload_id='checkout-ab12')):
        assert result['error'] == 'unavailable' and '123456789012' not in json.dumps(result)
