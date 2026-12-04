# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workload routes through src.lambda_handler.handler, offline.

The world is the one of test_routes_offline.py: moto for DynamoDB, SSM and STS, in-memory Service Quotas and CloudWatch fakes
(every account has one quota at 95 percent and one at 40), the real handler, registry, client factory and scanner.
"""

import json
import re
import time

import boto3
import pytest

import workloads
from api import admin, deps
from api import workloads as workload_routes
from fleet import scanner as fleet_scanner
from tests.integration.test_routes_offline import (ALICE, BOB, CAROL, HUB, OTHER_SPOKE, SPOKE, assert_standard_headers,
                                                   world)  # noqa: F401  (world is a fixture)

BASE = {'name': 'Checkout', 'services': ['ec2'], 'accounts': ['*']}
ID_RE = re.compile(r'(?<!\d)\d{12}(?!\d)')


@pytest.fixture(autouse=True)
def _fresh_workload_caches():
    workloads.clear_caches()
    yield
    workloads.clear_caches()


def create(world, user=ALICE, **changes):
    status, headers, body, _ = world.call('POST', '/workloads', user, {**BASE, **changes})
    assert status == 201, body
    return body['workload']


def dashboard(world, user, workload_id, **query):
    return world.call('GET', f'/workloads/{workload_id}/dashboard', user, query=query or None)


def two_teams(world):
    world.register()                                                              # SPOKE: team-a
    world.register(OTHER_SPOKE, 'Team B prod', groups=('team-b',))                # OTHER_SPOKE: team-b


class ScanClock:
    """The clock of the scans a test starts through the route. A snapshot written in the same second as the stored one is
    'superseded' (the newest scan wins), so a test that scans twice and reads the second result moves the clock on by hand
    instead of waiting for it."""

    def __init__(self):
        self.offset = 0

    def __call__(self):
        return time.time() + self.offset

    def next_second(self):
        self.offset += 2


@pytest.fixture
def scan_clock(monkeypatch):
    clock = ScanClock()
    real_init = fleet_scanner.FleetScanner.__init__

    def init(self, *args, **kwargs):
        kwargs.setdefault('clock', clock)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(fleet_scanner.FleetScanner, '__init__', init)
    return clock


def scan(world):
    status, headers, body, _ = world.call('POST', '/fleet/scan', ALICE, {})
    assert status == 200, body
    return headers['X-Correlation-Id'], body['result']


# ----------------------------------------------------------------------------------------------------- CRUD

def test_an_approver_creates_a_workload_and_it_appears_in_the_list(world):
    status, headers, body, _ = world.call('POST', '/workloads', ALICE, {
        'name': 'Checkout - production', 'description': 'Orders', 'services': ['lambda', 'dynamodb'],
        'accounts': ['self', SPOKE], 'regions': ['us-east-1'], 'allowed_groups': ['team-a'], 'watch_threshold_pct': 55})

    assert status == 201
    assert_standard_headers(headers, body)
    workload = body['workload']
    assert re.fullmatch(r'checkout-production-[0-9a-f]{4}', workload['workload_id']) and workload['revision'] == 1
    assert workload['virtual'] is False and workload['created_by'] == 'sub-alice' and workload['allowed_groups'] == ['team-a']
    assert workload['accounts'] == ['self', SPOKE] and workload['watch_threshold_pct'] == 55 and workload['scan_enabled'] is True
    assert isinstance(body['warnings'], list)

    status, _, listing, _ = world.call('GET', '/workloads', ALICE)
    ids = [w['workload_id'] for w in listing['workloads']]
    assert status == 200 and ids == ['all', workload['workload_id']]
    assert listing['workloads'][0]['name'] == 'All accounts' and listing['workloads'][0]['virtual'] is True
    assert listing['limits'] == {'max_workloads': 50, 'max_services': 60, 'max_account_entries': 200, 'max_regions': 30,
                                 'max_groups': 20, 'watch_min': 50, 'watch_max': 79}
    assert all(w['summary'] is None for w in listing['workloads'])


def test_every_write_is_audited_with_counts_and_without_selectors_or_groups(world):
    workload = create(world, accounts=['self', SPOKE], allowed_groups=['team-a'])
    wid = workload['workload_id']
    status, _, body, _ = world.call('PUT', f'/workloads/{wid}', ALICE, {**BASE, 'accounts': ['self', SPOKE], 'revision': 1,
                                                                        'services': ['ec2', 'sqs'], 'allowed_groups': ['team-a']})
    assert status == 200 and body['workload']['revision'] == 2 and body['workload']['updated_by'] == 'sub-alice'
    assert world.call('DELETE', f'/workloads/{wid}', ALICE)[0] == 200

    for action in ('workloads.created', 'workloads.updated', 'workloads.deleted'):
        [event] = world.audit_items(action)
        assert event['resource']['workload_id'] == wid and event['outcome'] == 'success' and event['actor_sub'] == 'sub-alice'
        text = json.dumps(event, default=str)
        assert SPOKE not in text and 'team-a' not in text
    created, updated, deleted = (world.audit_items(a)[0]['details'] for a in ('workloads.created', 'workloads.updated', 'workloads.deleted'))
    assert created == {'name': 'Checkout', 'services': 1, 'accounts': 2, 'regions': [], 'watch_threshold_pct': 60,
                       'scan_enabled': True, 'revision': 1}
    assert updated['changed'] == ['services'] and updated['revision'] == 2 and deleted['revision'] == 2 and deleted['services'] == 2


def test_put_replaces_the_workload_and_a_stale_revision_is_a_conflict(world):
    workload = create(world)
    wid = workload['workload_id']
    status, _, body, _ = world.call('PUT', f'/workloads/{wid}', ALICE, {**BASE, 'revision': 1, 'name': 'Renamed'})
    assert status == 200 and body['workload']['name'] == 'Renamed'

    status, headers, body, _ = world.call('PUT', f'/workloads/{wid}', ALICE, {**BASE, 'revision': 1})
    assert status == 409 and body['error'] == 'revision_conflict' and body['current_revision'] == 2
    assert_standard_headers(headers, body)


def test_a_duplicate_name_is_a_conflict_in_any_case(world):
    create(world)
    status, _, body, _ = world.call('POST', '/workloads', ALICE, {**BASE, 'name': 'CHECKOUT'})
    assert status == 409 and body['error'] == 'workload_name_taken'


def test_the_fifty_first_workload_is_refused(world):
    for number in range(50):
        create(world, name=f'Workload {number}')
    status, _, body, _ = world.call('POST', '/workloads', ALICE, {**BASE, 'name': 'One too many'})
    assert status == 409 and body['error'] == 'workload_limit_reached' and body['limit'] == 50


def test_invalid_bodies_are_400_with_every_field_error_and_no_type_exists(world):
    status, headers, body, _ = world.call('POST', '/workloads', ALICE, {
        'name': '', 'services': [], 'accounts': ['r-bad'], 'type': 'web-application', 'revision': 3, 'watch_threshold_pct': 49})
    assert status == 400 and body['error'] == 'invalid_workload'
    assert set(body['fields']) == {'name', 'services', 'accounts', 'type', 'revision', 'watch_threshold_pct'}
    assert body['fields']['type'] == 'not supported'
    assert_standard_headers(headers, body)
    assert world.audit_items('workloads.created')[0]['outcome'] == 'error'
    assert world.audit_items('workloads.created')[0]['error'] == 'invalid_workload'

    status, _, body, _ = world.call('PUT', '/workloads/checkout-ab12', ALICE, BASE)
    assert status == 400 and body['fields']['revision'] == 'is required'
    assert world.call('POST', '/workloads', ALICE, None)[0] == 400
    status, _, body, _ = world.call('PUT', '/workloads/Not-An-Id', ALICE, {**BASE, 'revision': 1})
    assert status == 400 and body['error'] == 'invalid_request'
    status, _, body, _ = world.call('POST', '/workloads', ALICE, ['not', 'an', 'object'])
    assert status == 400 and body['error'] == 'invalid_json'


def test_a_well_formed_unknown_service_code_is_saved_with_a_warning_and_a_matchless_selector_too(world, monkeypatch):
    from workloads import services
    monkeypatch.setattr(services, '_listed_codes', lambda factory, clock: frozenset({'ec2', 'medialive'}))
    status, _, body, _ = world.call('POST', '/workloads', ALICE, {
        'name': 'Media', 'services': ['medialive', 'nosuchservice', 'ec2'], 'accounts': ['self', 'o-zzzzzzzzzz']})
    assert status == 201
    assert {(w['code'], w.get('service_code') or w.get('selector')) for w in body['warnings']} == {
        ('unknown_service_code', 'nosuchservice'), ('selector_matches_nothing', 'o-zzzzzzzzzz')}
    assert body['workload']['services'] == ['medialive', 'nosuchservice', 'ec2']


def test_the_service_check_failing_gives_no_warning_and_never_blocks_the_save(world, monkeypatch):
    from workloads import services
    monkeypatch.setattr(services, 'unknown_codes', lambda codes, factory: (_ for _ in ()).throw(RuntimeError('boom')))
    status, _, body, _ = world.call('POST', '/workloads', ALICE, {**BASE, 'services': ['nosuchservice']})
    assert status == 201 and body['warnings'] == []


def test_the_virtual_workload_takes_two_settings_only_and_cannot_be_deleted(world):
    status, _, body, _ = world.call('PUT', '/workloads/all', ALICE, {'scan_enabled': False, 'revision': 0})
    assert status == 200 and body['workload']['revision'] == 1 and body['workload']['scan_enabled'] is False
    assert body['workload']['virtual'] is True and body['workload']['name'] == 'All accounts'
    status, _, body, _ = world.call('PUT', '/workloads/all', ALICE, {'watch_threshold_pct': 70, 'revision': 1, 'name': 'x'})
    assert status == 400 and body['fields'] == {'name': 'not supported'}
    status, _, body, _ = world.call('PUT', '/workloads/all', ALICE, {'watch_threshold_pct': 70, 'revision': 0})
    assert status == 409 and body['current_revision'] == 1
    status, _, body, _ = world.call('DELETE', '/workloads/all', ALICE)
    assert status == 400 and body['error'] == 'workload_protected'
    listing = world.call('GET', '/workloads', ALICE)[2]
    assert listing['workloads'][0]['scan_enabled'] is False


def test_deleting_an_unknown_workload_is_404(world):
    status, _, body, _ = world.call('DELETE', '/workloads/nothing-ab12', ALICE)
    assert status == 404 and body['error'] == 'workload_not_found' and body['message'] == 'Workload not found'


def test_deleting_removes_the_definition_and_its_snapshot(world):
    workload = create(world)
    scan(world)
    wid = workload['workload_id']
    assert dashboard(world, ALICE, wid)[2]['snapshot'] is not None
    assert world.call('DELETE', f'/workloads/{wid}', ALICE)[0] == 200
    assert dashboard(world, ALICE, wid)[0] == 404
    ids = [w['workload_id'] for w in world.call('GET', '/workloads', ALICE)[2]['workloads']]
    assert wid not in ids
    keys = {(i['pk'], i['sk']) for i in world.state_table.scan()['Items']}
    assert (f'WLSNAP#{wid}', 'LATEST') not in keys and (f'WLSNAP#{wid}', 'SUMMARY') not in keys
    assert any(pk == f'WLSNAP#{wid}' and sk.startswith('H#') for pk, sk in keys)       # history expires by TTL


# ----------------------------------------------------------------------------------------------- authorization

@pytest.mark.parametrize('method, path, action', [
    ('POST', '/workloads', 'workloads.create'), ('PUT', '/workloads/checkout-ab12', 'workloads.update'),
    ('DELETE', '/workloads/checkout-ab12', 'workloads.delete')])
def test_a_non_approver_cannot_write_and_the_attempt_is_audited(world, method, path, action):
    status, headers, body, _ = world.call(method, path, BOB, {**BASE, 'revision': 1} if method != 'DELETE' else None)
    assert status == 403 and body['error'] == 'forbidden'
    assert_standard_headers(headers, body)
    [denied] = world.audit_items('auth.denied')
    assert denied['details']['attempted'] == action and denied['actor_sub'] == 'sub-bob'
    assert [w['workload_id'] for w in world.call('GET', '/workloads', ALICE)[2]['workloads']] == ['all']


def test_everyone_reads_the_list_and_a_hidden_workload_is_not_in_it(world):
    two_teams(world)
    create(world, name='Team A', accounts=[SPOKE])
    create(world, name='Team B', accounts=[OTHER_SPOKE], allowed_groups=['team-b'])
    create(world, name='Grouped', accounts=['*'], allowed_groups=['team-b'])

    names = {user['sub']: [w['name'] for w in world.call('GET', '/workloads', user)[2]['workloads']] for user in (ALICE, BOB, CAROL)}

    assert names['sub-alice'] == ['All accounts', 'Grouped', 'Team A', 'Team B']
    assert names['sub-bob'] == ['All accounts', 'Team A']
    assert names['sub-carol'] == ['All accounts']


def test_hidden_equals_unknown_the_same_404_body(world):
    two_teams(world)
    hidden = create(world, name='Team B', accounts=[OTHER_SPOKE])
    by_group = create(world, name='Grouped', accounts=['*'], allowed_groups=['team-b'])

    outcomes = []
    for wid in (hidden['workload_id'], by_group['workload_id'], 'nothing-ab12', 'Not A Valid Id'):
        status, headers, body, _ = dashboard(world, BOB, wid)
        body.pop('correlation_id')
        outcomes.append((status, body))
    assert outcomes[0] == outcomes[1] == outcomes[2] == outcomes[3] == (404, {'error': 'workload_not_found', 'message': 'Workload not found'})


def test_a_viewer_sees_neither_selectors_groups_nor_who_edited(world):
    two_teams(world)
    create(world, name='Team A', accounts=[SPOKE, 'o-abcde12345'], allowed_groups=['team-a'])
    item = next(w for w in world.call('GET', '/workloads', BOB)[2]['workloads'] if w['name'] == 'Team A')
    assert item['accounts'] == [] and item['accounts_visible'] == 1 and item['accounts_all'] is False
    assert not {'allowed_groups', 'created_by', 'updated_by'} & set(item)
    assert 'o-abcde12345' not in json.dumps(item)


# ---------------------------------------------------------------------------------- scan, then the dashboard

def test_a_scan_then_the_dashboard_of_the_virtual_workload(world):
    two_teams(world)
    before = dashboard(world, ALICE, 'all')[2]
    assert before['snapshot'] is None and before['view'] == {'full': True, 'accounts_visible': 3}
    assert before['workload']['workload_id'] == 'all' and before['trend'] == [] and before['trend_restricted'] is False

    correlation, result = scan(world)

    assert result['accounts_scanned'] == 3 and result['snapshots_written'] == 1 and result['truncated'] is False
    status, headers, body, _ = dashboard(world, ALICE, 'all')
    assert status == 200
    assert_standard_headers(headers, body)
    snapshot = body['snapshot']
    assert snapshot['scan_id'] == correlation and snapshot['mode'] == 'manual' and snapshot['health'] == 'CRITICAL'
    assert snapshot['counts']['critical'] == 3 and snapshot['counts']['measured'] == 6 and snapshot['counts']['metric_queries'] == 6
    assert snapshot['scope_changed'] is False and snapshot['stale'] is False and snapshot['age_seconds'] < 120
    assert {row['account_id'] for row in snapshot['rows']} == {'self', SPOKE, OTHER_SPOKE}
    assert {row['quota_code'] for row in snapshot['rows']} == {'L-VCPU'} and snapshot['rows'][0]['utilization_pct'] == 95.0
    assert {e['account_id']: e['alias'] for e in snapshot['by_account']} == {
        'self': 'This account', SPOKE: 'Team A prod', OTHER_SPOKE: 'Team B prod'}
    assert snapshot['by_account_total'] == 3 and snapshot['rows_total'] == 3
    assert all(e['stale'] is False and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', e['scanned_at']) for e in snapshot['by_account'])
    assert snapshot['by_service'][0]['service'] == 'ec2' and snapshot['errors'] == []
    assert snapshot['cost']['metric_queries_per_scan'] == 6 and snapshot['cost']['basis'] == 'modelled'
    assert snapshot['coverage']['partial'] is False and snapshot['coverage']['targets_complete'] == 3
    assert len(body['trend']) == 1 and body['trend'][0]['critical'] == 3 and body['trend_restricted'] is False
    assert dashboard(world, ALICE, 'all')[2]['snapshot'] == snapshot          # a reload shows the same stored snapshot
    state = world.state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'STATE'})['Item']
    assert state['next_cursor'] == '' and state['scan_id'] == correlation and state['targets_planned'] == 3


def test_a_custom_workload_gets_its_own_snapshot_from_the_same_scan(world):
    two_teams(world)
    checkout = create(world, name='Team A only', accounts=[SPOKE])
    both = create(world, name='Two accounts', accounts=[SPOKE, OTHER_SPOKE], watch_threshold_pct=50)
    scan(world)

    one = dashboard(world, ALICE, checkout['workload_id'])[2]['snapshot']
    two = dashboard(world, ALICE, both['workload_id'])[2]['snapshot']
    assert one['counts']['critical'] == 1 and [e['account_id'] for e in one['by_account']] == [SPOKE]
    assert two['counts']['critical'] == 2 and {e['account_id'] for e in two['by_account']} == {SPOKE, OTHER_SPOKE}
    assert dashboard(world, ALICE, 'all')[2]['snapshot']['counts']['critical'] == 3
    summaries = {w['workload_id']: w['summary'] for w in world.call('GET', '/workloads', ALICE)[2]['workloads']}
    assert summaries[checkout['workload_id']]['counts']['critical'] == 1 and summaries['all']['counts']['critical'] == 3
    assert summaries[both['workload_id']]['closest']['utilization_pct'] == 95.0


def test_changing_the_scope_after_a_scan_shows_scope_changed_until_the_next_scan(world, scan_clock):
    two_teams(world)
    workload = create(world, name='Team A only', accounts=[SPOKE])
    wid = workload['workload_id']
    scan(world)
    assert dashboard(world, ALICE, wid)[2]['snapshot']['scope_changed'] is False
    world.call('PUT', f'/workloads/{wid}', ALICE, {**BASE, 'name': 'Team A only', 'accounts': [SPOKE, OTHER_SPOKE], 'revision': 1})
    assert dashboard(world, ALICE, wid)[2]['snapshot']['scope_changed'] is True
    listing = {w['workload_id']: w for w in world.call('GET', '/workloads', ALICE)[2]['workloads']}
    assert listing[wid]['summary']['scope_changed'] is True
    world.call('PUT', f'/workloads/{wid}', ALICE, {**BASE, 'name': 'Renamed only', 'accounts': [SPOKE, OTHER_SPOKE], 'revision': 2})
    assert dashboard(world, ALICE, wid)[2]['snapshot']['scope_changed'] is True       # the same scope hash as the edit before
    scan_clock.next_second()
    scan(world)
    assert dashboard(world, ALICE, wid)[2]['snapshot']['scope_changed'] is False


def test_a_snapshot_older_than_two_scan_intervals_is_stale(world, monkeypatch):
    monkeypatch.setenv('FLEET_SCAN_SCHEDULE', 'rate(1 minute)')
    scan(world)
    table = world.state_table
    for sk in ('LATEST', 'SUMMARY'):
        key = {'pk': 'WLSNAP#all', 'sk': sk}
        item = table.get_item(Key=key)['Item']
        table.put_item(Item={**item, 'scanned_at': int(time.time()) - 3600})
    body = dashboard(world, ALICE, 'all')[2]
    assert body['snapshot']['stale'] is True and body['scan'] == {'interval_seconds': 60}
    assert world.call('GET', '/workloads', ALICE)[2]['workloads'][0]['summary']['stale'] is True


def test_an_unreadable_snapshot_is_null_with_a_flag_and_the_next_scan_replaces_it(world, scan_clock):
    scan(world)
    item = world.state_table.get_item(Key={'pk': 'WLSNAP#all', 'sk': 'LATEST'})['Item']
    world.state_table.put_item(Item={**item, 'data': b'garbage'})
    body = dashboard(world, ALICE, 'all')[2]
    assert body['snapshot'] is None and body['snapshot_unreadable'] is True
    scan_clock.next_second()
    scan(world)
    assert dashboard(world, ALICE, 'all')[2]['snapshot'] is not None


def test_trend_days_is_clamped_never_refused(world):
    scan(world)
    for value in ('0', '-5', '1', '7', '30', '31', '9999', 'abc', ''):
        status, _, body, _ = dashboard(world, ALICE, 'all', trend_days=value)
        assert status == 200 and len(body['trend']) == 1, value
    assert workload_routes._trend_days({'queryStringParameters': {'trend_days': '0'}}) == 1
    assert workload_routes._trend_days({'queryStringParameters': {'trend_days': '99'}}) == 30
    assert workload_routes._trend_days({'queryStringParameters': {'trend_days': 'abc'}}) == 7
    assert workload_routes._trend_days({'queryStringParameters': None}) == 7


# -------------------------------------------------------------------------------------------------- viewers

def test_restricted_viewer_counts_come_from_the_accounts_they_may_use(world):
    two_teams(world)
    scan(world)

    status, headers, body, text = dashboard(world, BOB, 'all')

    assert status == 200
    assert_standard_headers(headers, body)
    snapshot = body['snapshot']
    assert snapshot['counts']['critical'] == 2 and snapshot['counts']['measured'] == 4
    assert {e['account_id'] for e in snapshot['by_account']} == {'self', SPOKE}
    assert snapshot['by_account_total'] == 2 and snapshot['rows_total'] == 2
    assert snapshot['by_service'] is None and snapshot['cost'] is None and body['trend'] is None
    assert body['trend_restricted'] is True and body['view'] == {'full': False, 'accounts_visible': 2}
    assert snapshot['coverage'] == {'partial': False, 'targets_expected': 2, 'targets_carried': 0, 'targets_never_scanned': 0}
    assert OTHER_SPOKE not in text and 'Team B prod' not in text

    carol = dashboard(world, CAROL, 'all')[2]
    assert carol['snapshot']['counts']['critical'] == 1 and carol['view'] == {'full': False, 'accounts_visible': 1}
    assert {e['account_id'] for e in carol['snapshot']['by_account']} == {'self'}


def test_the_list_summary_of_a_viewer_is_recomputed_and_has_no_fleet_wide_numbers(world):
    two_teams(world)
    scan(world)
    approver = world.call('GET', '/workloads', ALICE)[2]
    viewer = world.call('GET', '/workloads', BOB)[2]

    assert approver['scan']['last_scan_truncated'] is False and approver['scan']['targets_planned'] == 3
    assert set(viewer['scan']) == {'schedule', 'interval_seconds', 'last_scan_at'} and viewer['scan']['last_scan_at']
    summary = viewer['workloads'][0]['summary']
    assert summary['counts']['critical'] == 2 and summary['closest'] is None and summary['restricted'] is True
    assert summary['coverage'] == {'partial': False, 'targets_expected': 2, 'targets_carried': 0, 'targets_never_scanned': 0}
    assert approver['workloads'][0]['summary']['closest']['account_id'] in ('self', SPOKE, OTHER_SPOKE)
    assert approver['workloads'][0]['summary']['restricted'] is False and approver['workloads'][0]['summary']['coverage']['targets_expected'] == 3


def test_viewer_never_sees_foreign_accounts_in_any_response(world):
    two_teams(world)
    create(world, name='Both teams', accounts=[SPOKE, OTHER_SPOKE])
    create(world, name='Team B only', accounts=[OTHER_SPOKE], allowed_groups=['team-b'])
    scan(world)
    texts = {}
    for user in (BOB, CAROL):
        collected = [world.call('GET', '/workloads', user)[3]]
        for item in world.call('GET', '/workloads', user)[2]['workloads']:
            collected.append(dashboard(world, user, item['workload_id'])[3])
            collected.append(dashboard(world, user, item['workload_id'], trend_days='30')[3])
        texts[user['sub']] = '\n'.join(collected)

    for text in texts.values():
        assert OTHER_SPOKE not in text and 'Team B prod' not in text and 'ServiceQuotaAgentSpokeRole' not in text
        assert 'o-abcde12345' not in text and 'team-b' not in text
    assert SPOKE in texts['sub-bob'] and SPOKE not in texts['sub-carol'] and 'Team A prod' not in texts['sub-carol']
    assert not ID_RE.findall(texts['sub-carol'].replace(HUB, ''))


def test_no_response_sets_a_workload_id_that_the_caller_may_not_see(world):
    two_teams(world)
    hidden = create(world, name='Team B only', accounts=[OTHER_SPOKE], allowed_groups=['team-b'])
    scan(world)
    assert hidden['workload_id'] not in json.dumps(world.call('GET', '/workloads', BOB)[2])


# ---------------------------------------------------------------------------- POST /fleet/scan

class LambdaRecorder:
    def __init__(self):
        self.calls = []

    def invoke(self, **kwargs):
        self.calls.append(kwargs)


@pytest.fixture
def lambda_recorder(world, monkeypatch):
    """The real api.admin.scan_fleet, with its Lambda client replaced by a recorder; every other client stays real."""
    recorder = LambdaRecorder()
    real_client = boto3.client
    monkeypatch.setattr(admin.boto3, 'client', lambda name, *args, **kwargs: recorder if name == 'lambda' else real_client(name, *args, **kwargs))
    return recorder


@pytest.fixture
def async_scan(lambda_recorder, monkeypatch):
    monkeypatch.setenv('FLEET_SCANNER_FUNCTION', 'qs-scanner')
    return lambda_recorder


def test_scan_now_for_one_workload_is_async_and_carries_the_workload_id(world, async_scan):
    workload = create(world)
    status, headers, body, _ = world.call('POST', '/fleet/scan', ALICE, {'workload_id': workload['workload_id']})

    assert status == 202 and body == {**body, 'status': 'started', 'mode': 'async', 'workload_id': workload['workload_id']}
    [call] = async_scan.calls
    assert call['FunctionName'] == 'qs-scanner' and call['InvocationType'] == 'Event'
    assert json.loads(call['Payload']) == {'source': 'service-quota-agent.api', 'correlation_id': headers['X-Correlation-Id'],
                                           'requested_by': 'sub-alice', 'workload_id': workload['workload_id']}
    [event] = world.audit_items('fleet.scan_requested')
    assert event['details'] == {'mode': 'async', 'workload_id': workload['workload_id']}


def test_second_scan_request_within_two_minutes_is_rejected(world, async_scan):
    workload = create(world)
    other = create(world, name='Other')
    wid = workload['workload_id']
    assert world.call('POST', '/fleet/scan', ALICE, {'workload_id': wid})[0] == 202

    status, headers, body, _ = world.call('POST', '/fleet/scan', ALICE, {'workload_id': wid})

    assert status == 409 and body['error'] == 'scan_already_requested'
    assert_standard_headers(headers, body)
    assert len(async_scan.calls) == 1                                             # nothing was invoked the second time
    assert world.call('POST', '/fleet/scan', ALICE, {'workload_id': other['workload_id']})[0] == 202     # another target
    assert world.call('POST', '/fleet/scan', ALICE, {})[0] == 202                                      # the whole fleet
    assert world.call('POST', '/fleet/scan', ALICE, {})[0] == 409
    assert len(async_scan.calls) == 3
    lock = world.state_table.get_item(Key={'pk': 'WLSCAN', 'sk': f'REQUEST#{wid}'})['Item']
    assert int(lock['ttl']) - int(time.time()) <= 120


def test_an_unknown_workload_id_is_404_before_any_invoke_and_a_malformed_one_is_400(world, async_scan):
    status, _, body, _ = world.call('POST', '/fleet/scan', ALICE, {'workload_id': 'nope-0000'})
    assert status == 404 and body['error'] == 'workload_not_found'
    for bad in ('Not An Id', 7, ['all'], 'x' * 80):
        status, _, body, _ = world.call('POST', '/fleet/scan', ALICE, {'workload_id': bad})
        assert status == 400 and body['error'] == 'invalid_request', bad
    assert async_scan.calls == []
    assert not [i for i in world.state_table.scan()['Items'] if i['pk'] == 'WLSCAN' and i['sk'].startswith('REQUEST#')]


def test_only_approvers_may_scan_now(world, async_scan):
    workload = create(world)
    status, _, body, _ = world.call('POST', '/fleet/scan', BOB, {'workload_id': workload['workload_id']})
    assert status == 403 and async_scan.calls == []


def test_a_sync_scan_of_one_workload_writes_only_its_snapshot_and_keeps_the_cursor(world):
    two_teams(world)
    first = create(world, name='Team A only', accounts=[SPOKE])
    second = create(world, name='Team B only', accounts=[OTHER_SPOKE])
    world.state_table.put_item(Item={'pk': 'WLSCAN', 'sk': 'STATE', 'next_cursor': OTHER_SPOKE, 'scan_id': 'earlier-scan-0001',
                                     'ttl': int(time.time()) + 3600})

    status, headers, body, _ = world.call('POST', '/fleet/scan', ALICE, {'workload_id': first['workload_id']})
    assert status == 200 and body['result']['tasks_total'] == 1 and body['result']['accounts_scanned'] == 1

    snapshot = dashboard(world, ALICE, first['workload_id'])[2]['snapshot']
    assert snapshot['scan_id'] == headers['X-Correlation-Id'] and snapshot['counts']['critical'] == 1
    assert dashboard(world, ALICE, second['workload_id'])[2]['snapshot'] is None
    assert dashboard(world, ALICE, 'all')[2]['snapshot'] is None
    state = world.state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'STATE'})['Item']
    assert state['next_cursor'] == OTHER_SPOKE and state['scan_id'] == 'earlier-scan-0001'


def test_a_sync_scan_does_not_take_the_request_lock(world):
    assert world.call('POST', '/fleet/scan', ALICE, {})[0] == 200
    assert world.call('POST', '/fleet/scan', ALICE, {})[0] == 200
    assert not [i for i in world.state_table.scan()['Items'] if i['sk'].startswith('REQUEST#')]


def test_the_scanner_lock_is_released_after_a_scan(world):
    scan(world)
    assert world.state_table.get_item(Key={'pk': 'WLSCAN', 'sk': 'LOCK'}).get('Item') is None
    scan(world)


# ------------------------------------------------------------------------------------------- the whole class

def test_every_workload_route_answers_a_json_object_with_the_correlation_id(world):
    workload = create(world)
    wid = workload['workload_id']
    for method, path, body in [('GET', '/workloads', None), ('POST', '/workloads', {**BASE, 'name': 'Second'}),
                               ('PUT', f'/workloads/{wid}', {**BASE, 'revision': 1}), ('GET', f'/workloads/{wid}/dashboard', None),
                               ('DELETE', f'/workloads/{wid}', None)]:
        status, headers, parsed, _ = world.call(method, path, ALICE, body)
        assert status in (200, 201) and isinstance(parsed, dict), path
        assert_standard_headers(headers, parsed)


def test_reads_and_writes_do_not_count_against_the_daily_request_cap(world, monkeypatch):
    monkeypatch.setenv('USER_DAILY_MAX_REQUESTS', '1')
    deps.clear_caches()
    workloads.clear_caches()
    for _ in range(3):
        assert world.call('GET', '/workloads', BOB)[0] == 200
    assert create(world)['revision'] == 1
    assert world.call('GET', '/workloads/all/dashboard', BOB)[0] == 200
    assert world.model_calls() == 0
    assert not [i for i in world.state_table.scan()['Items'] if i['pk'].startswith('USAGE#')]


# ---------------------------------------------------------------------------- POST /query and its workload scope

@pytest.fixture
def agent_calls(world, monkeypatch):
    """The real query route; the agent's invoke is wrapped to record the accounts, Regions and workload scope of each turn."""
    from agent.core import QuotaIntelligenceAgent
    original = QuotaIntelligenceAgent.invoke
    seen = []

    def invoke(self, message, session_id, accounts=(), regions=(), workload_scope=None, selection_note=''):
        seen.append({'accounts': list(accounts), 'regions': list(regions), 'workload_scope': workload_scope})
        return original(self, message, session_id, accounts, regions, workload_scope=workload_scope, selection_note=selection_note)

    monkeypatch.setattr(QuotaIntelligenceAgent, 'invoke', invoke)
    return seen


def test_query_with_a_workload_id_scopes_the_agent_and_is_audited(world, agent_calls):
    two_teams(world)
    workload = create(world, name='Team A prod', accounts=[SPOKE, 'self'], regions=['us-east-1'])

    status, headers, body, _ = world.call('POST', '/query', BOB, {'message': 'How is this workload doing?',
                                                                'workload_id': workload['workload_id']})

    assert status == 200 and body['response']
    [call] = agent_calls
    assert set(call['accounts']) == {SPOKE, 'self'} and call['regions'] == ['us-east-1']
    scope = call['workload_scope']
    assert scope.workload_id == workload['workload_id'] and scope.name == 'Team A prod' and scope.regions == ('us-east-1',)
    assert 'Team A prod' in scope.prompt_line() and SPOKE not in scope.prompt_line()
    [event] = world.audit_items('chat.query')
    assert event['details']['workload_id'] == workload['workload_id'] and event['outcome'] == 'success'


def test_query_without_a_workload_id_is_unchanged(world, agent_calls):
    status, _, _, _ = world.call('POST', '/query', BOB, {'message': 'plain question'})
    assert status == 200 and agent_calls[0]['workload_scope'] is None and agent_calls[0]['accounts'] == []
    assert 'workload_id' not in world.audit_items('chat.query')[0]['details']


def test_query_hidden_and_unknown_workloads_are_the_same_404_before_the_model(world, agent_calls):
    two_teams(world)
    hidden = create(world, name='Team B', accounts=[OTHER_SPOKE], allowed_groups=['team-b'])
    outcomes = []
    for wid in (hidden['workload_id'], 'nothing-ab12'):
        status, _, body, _ = world.call('POST', '/query', BOB, {'message': 'question', 'workload_id': wid})
        body.pop('correlation_id')
        outcomes.append((status, body))
    assert outcomes[0] == outcomes[1] == (404, {'error': 'workload_not_found', 'message': 'Workload not found'})
    assert agent_calls == [] and world.model_calls() == 0


def test_query_accounts_are_intersected_with_the_workload_and_an_empty_intersection_is_400(world, agent_calls):
    two_teams(world)
    workload = create(world, name='Team A only', accounts=[SPOKE])
    wid = workload['workload_id']

    status, _, _, _ = world.call('POST', '/query', ALICE, {'message': 'question', 'workload_id': wid, 'accounts': [SPOKE, OTHER_SPOKE]})
    assert status == 200 and agent_calls[0]['accounts'] == [SPOKE]

    status, _, body, _ = world.call('POST', '/query', ALICE, {'message': 'question', 'workload_id': wid, 'accounts': [OTHER_SPOKE]})
    assert status == 400 and body['error'] == 'invalid_request'
    assert body['message'] == 'None of the selected accounts are part of this workload.'
    status, _, body, _ = world.call('POST', '/query', ALICE, {'message': 'question', 'workload_id': 'Not An Id'})
    assert status == 400 and body['error'] == 'invalid_request'
    assert len(agent_calls) == 1 and world.model_calls() == 2          # one successful turn: a tool call and the answer


def test_latest_is_read_only_by_the_dashboard_route_and_the_chat_tools(world, monkeypatch):
    """The list reads SUMMARY items (one BatchGetItem), never a LATEST item, which can be 350,000 bytes."""
    from botocore.client import BaseClient
    two_teams(world)
    create(world, name='Team A only', accounts=[SPOKE])
    scan(world)
    seen = []
    original = BaseClient._make_api_call

    def spy(self, operation_name, api_params):
        if operation_name in ('GetItem', 'BatchGetItem', 'Query'):
            seen.append((operation_name, json.dumps(api_params, default=str)))
        return original(self, operation_name, api_params)

    monkeypatch.setattr(BaseClient, '_make_api_call', spy)

    for user in (ALICE, BOB):
        assert world.call('GET', '/workloads', user)[0] == 200
    list_reads = [(op, text) for op, text in seen if 'WLSNAP' in text]
    assert list_reads and all(op == 'BatchGetItem' and 'SUMMARY' in text and 'LATEST' not in text for op, text in list_reads)

    seen.clear()
    assert dashboard(world, BOB, 'all')[0] == 200
    assert any(op == 'GetItem' and 'LATEST' in text for op, text in seen)
