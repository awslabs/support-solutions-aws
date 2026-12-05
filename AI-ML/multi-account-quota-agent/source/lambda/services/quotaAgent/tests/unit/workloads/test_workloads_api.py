# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The helpers of api/workloads.py that other routes call, the error mapping and the size of the dashboard body."""

import json

import pytest

import workloads
from api import deps
from api import workloads as routes
from api.http import ApiError
from workloads import access
from workloads.models import WorkloadError, WorkloadScope
from workloads.store import WorkloadStore

from .helpers import ACCOUNT_A, ACCOUNT_B, account, approver_ctx, ctx_for
from .selection_fake import FakeRegistry
from .snapshot_helpers import NOW, build, workload
from .test_snapshot import realistic_world

BASE = {'name': 'Checkout', 'description': '', 'services': ['ec2', 'sqs'], 'accounts': [ACCOUNT_A, ACCOUNT_B],
        'regions': [], 'allowed_groups': [], 'watch_threshold_pct': 60, 'scan_enabled': True}


@pytest.fixture
def world(ddb, monkeypatch):
    registry = FakeRegistry([account(ACCOUNT_A, 'Team A prod', groups=('team-a',)),
                             account(ACCOUNT_B, 'Team B prod', groups=('team-b',))])
    store = WorkloadStore('qs-state', ddb)
    monkeypatch.setattr(deps, 'account_registry', lambda: registry)
    monkeypatch.setattr(workloads, 'workload_store', lambda: store)
    return store


def team_a():
    return ctx_for('sub-bob', ('team-a',))


# ----------------------------------------------------------------------------------------------- the mapping

def test_a_workload_error_becomes_an_api_error_with_its_fields_and_extras():
    error = routes.to_api_error(WorkloadError(409, 'revision_conflict', 'changed', current_revision=4))
    assert isinstance(error, ApiError) and (error.status, error.error, error.message) == (409, 'revision_conflict', 'changed')
    assert error.extra == {'current_revision': 4}
    invalid = routes.to_api_error(WorkloadError(400, 'invalid_workload', 'bad', {'name': 'is required'}))
    assert invalid.extra == {'fields': {'name': 'is required'}}


# ---------------------------------------------------------------------------------------------- chat scope

def test_no_workload_id_leaves_the_request_as_it_was(world):
    assert routes.chat_scope(team_a(), {}, [ACCOUNT_A], ['us-east-1']) == (None, [ACCOUNT_A], ['us-east-1'])
    assert routes.chat_scope(team_a(), {'workload_id': None}, [], []) == (None, [], [])
    assert routes.chat_scope(team_a(), {'workload_id': ''}, [], []) == (None, [], [])


def test_a_workload_gives_the_agent_its_accounts_and_regions(world):
    created = world.create('sub-alice', {**BASE, 'accounts': [ACCOUNT_A, 'self'], 'regions': ['us-east-1']})
    scope, accounts, regions = routes.chat_scope(team_a(), {'workload_id': created.workload_id}, [], [])
    assert isinstance(scope, WorkloadScope) and scope.name == 'Checkout' and scope.regions == ('us-east-1',)
    assert set(accounts) == {'self', ACCOUNT_A} and regions == ['us-east-1']
    assert scope.prompt_line().startswith('The user is working on the workload "Checkout"') and ACCOUNT_A not in scope.prompt_line()


def test_the_requests_regions_win_over_the_workloads(world):
    created = world.create('sub-alice', {**BASE, 'regions': ['us-east-1']})
    _, _, regions = routes.chat_scope(team_a(), {'workload_id': created.workload_id}, [], ['eu-west-1'])
    assert regions == ['eu-west-1']


def test_named_accounts_are_intersected_with_the_workloads_accessible_accounts(world):
    created = world.create('sub-alice', {**BASE, 'accounts': [ACCOUNT_A, ACCOUNT_B]})
    body = {'workload_id': created.workload_id}
    _, accounts, _ = routes.chat_scope(approver_ctx(), body, [ACCOUNT_A, '555500000000'], [])
    assert accounts == [ACCOUNT_A]
    _, accounts, _ = routes.chat_scope(approver_ctx(), body, [ACCOUNT_B, ACCOUNT_A, ACCOUNT_A], [])
    assert accounts == [ACCOUNT_B, ACCOUNT_A]


def test_no_named_account_in_the_workload_is_a_bad_request(world):
    created = world.create('sub-alice', {**BASE, 'accounts': [ACCOUNT_A]})
    with pytest.raises(ApiError) as caught:
        routes.chat_scope(approver_ctx(), {'workload_id': created.workload_id}, [ACCOUNT_B], [])
    assert caught.value.status == 400 and caught.value.error == 'invalid_request'
    assert caught.value.message == 'None of the selected accounts are part of this workload.'


def test_the_hub_in_a_request_is_matched_as_self(world):
    created = world.create('sub-alice', {**BASE, 'accounts': ['self', ACCOUNT_A]})
    _, accounts, _ = routes.chat_scope(team_a(), {'workload_id': created.workload_id}, [''], [])
    assert accounts == ['self']


def test_a_workload_of_more_than_25_accounts_gives_the_agent_none_and_the_note_the_count(ddb, monkeypatch):
    views = [account(f'{400000000000 + i}', f'Acct {i:02d}', groups=('team-a',)) for i in range(30)]
    registry, store = FakeRegistry(views), WorkloadStore('qs-state', ddb)
    monkeypatch.setattr(deps, 'account_registry', lambda: registry)
    monkeypatch.setattr(workloads, 'workload_store', lambda: store)
    created = store.create('sub-alice', {**BASE, 'accounts': ['*']})
    scope, accounts, _ = routes.chat_scope(team_a(), {'workload_id': created.workload_id}, [], [])
    assert accounts == [] and len(scope.accounts_in_scope) == 31 and '31 accounts in scope' in scope.prompt_line()
    exactly = store.create('sub-alice', {**BASE, 'name': 'Twenty five', 'accounts': [v.account_id for v in views[:25]]})
    assert len(routes.chat_scope(team_a(), {'workload_id': exactly.workload_id}, [], [])[1]) == 25


def test_hidden_unknown_and_malformed_workloads(world):
    hidden = world.create('sub-alice', {**BASE, 'name': 'Hidden', 'accounts': [ACCOUNT_B], 'allowed_groups': ['team-b']})
    for value in (hidden.workload_id, 'nothing-ab12'):
        with pytest.raises(ApiError) as caught:
            routes.chat_scope(team_a(), {'workload_id': value}, [], [])
        assert (caught.value.status, caught.value.error, caught.value.message) == (404, 'workload_not_found', 'Workload not found')
    for value in ('Not An Id', 5, ['all'], 'x' * 90):
        with pytest.raises(ApiError) as caught:
            routes.chat_scope(team_a(), {'workload_id': value}, [], [])
        assert caught.value.status == 400 and caught.value.error == 'invalid_request'


# ---------------------------------------------------------------------------------------------- scan helper

def test_prepare_scan_validates_and_only_the_async_path_takes_the_request_lock(world):
    created = world.create('sub-alice', BASE)
    wid = created.workload_id
    assert routes.prepare_scan(approver_ctx(), {}, lock=False) == '' and routes.prepare_scan(approver_ctx(), {}, lock=False) == ''
    assert routes.prepare_scan(approver_ctx(), {'workload_id': wid}, lock=False) == wid
    assert routes.prepare_scan(approver_ctx(), {'workload_id': wid}, lock=True) == wid
    with pytest.raises(ApiError) as caught:
        routes.prepare_scan(approver_ctx(), {'workload_id': wid}, lock=True)
    assert caught.value.status == 409 and caught.value.error == 'scan_already_requested'
    assert routes.prepare_scan(approver_ctx(), {}, lock=True) == '' and routes.prepare_scan(approver_ctx(), {'workload_id': ''}, lock=False) == ''
    with pytest.raises(ApiError) as caught:
        routes.prepare_scan(approver_ctx(), {}, lock=True)
    assert caught.value.status == 409


def test_prepare_scan_refuses_unknown_and_malformed_ids_before_taking_a_lock(world):
    with pytest.raises(ApiError) as unknown:
        routes.prepare_scan(approver_ctx(), {'workload_id': 'nope-0000'}, lock=True)
    with pytest.raises(ApiError) as malformed:
        routes.prepare_scan(approver_ctx(), {'workload_id': 'Nope'}, lock=True)
    assert (unknown.value.status, unknown.value.error) == (404, 'workload_not_found')
    assert (malformed.value.status, malformed.value.error) == (400, 'invalid_request')
    assert routes.prepare_scan(approver_ctx(), {'workload_id': 'all'}, lock=True) == 'all'       # the virtual workload exists


# ------------------------------------------------------------------------------------------ the body size

def test_a_dashboard_of_1500_accounts_stays_under_one_mebibyte_and_sends_200_rows():
    keys, units, results = realistic_world(1500, 5)
    snapshot = build(workload(), units, results, keys)
    registry = FakeRegistry([account(k, f'Account number {i:04d}', groups=('team-a',)) for i, k in enumerate(keys)])
    viewer = access.build_viewer(approver_ctx(), registry)

    seen, full = access.restrict(snapshot, viewer)
    body = routes.snapshot_body(seen, workload(), viewer, full, 10800, NOW + 60)

    text = json.dumps({'workload': workload().public(True), 'view': {'full': True, 'accounts_visible': 1500}, 'snapshot': body,
                       'trend': [{'ts': '2026-10-13T08:00:00Z', 'critical': 1, 'warning': 2, 'watch': 3,
                                  'max_utilization_pct': 99.0, 'partial': False}] * 720})
    assert len(text.encode()) < 1_048_576
    assert len(body['rows']) == 200 and body['rows_total'] == 7500 and len(body['by_account']) == 1500
    assert body['by_account_total'] == 1500 and body['cost']['basis'] == 'modelled'
    assert body['cost']['scans_per_month'] == 240.0 and body['cost']['usd_per_month'] == round(
        snapshot.counts['metric_queries'] * 240 * 0.01 / 1000, 2)


def test_the_cost_is_unknown_without_a_scan_interval_and_absent_for_a_viewer():
    keys, units, results = realistic_world(20, 2)
    snapshot = build(workload(), units, results, keys)
    registry = FakeRegistry([account(k, f'Acct {i}', groups=('team-a',)) for i, k in enumerate(keys)])
    approver = access.build_viewer(approver_ctx(), registry)
    viewer = access.build_viewer(ctx_for('sub-bob', ('team-a',)), registry)
    cost = routes.snapshot_body(snapshot, workload(), approver, True, None, NOW)['cost']
    assert cost == {'metric_queries_per_scan': snapshot.counts['metric_queries'], 'scans_per_month': None,
                    'usd_per_month': None, 'basis': 'modelled'}
    seen, full = access.restrict(snapshot, viewer)
    assert routes.snapshot_body(seen, workload(), viewer, full, 10800, NOW)['cost'] is None


def test_an_inline_full_scan_needs_nothing_from_the_store(monkeypatch):
    monkeypatch.setattr(workloads, 'workload_store', lambda: (_ for _ in ()).throw(AssertionError('the store must not be read')))
    assert routes.prepare_scan(approver_ctx(), {}, lock=False) == ''
    assert routes.prepare_scan(approver_ctx(), {'workload_id': ''}, lock=False) == ''
