# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import pytest

from src.plugins.builtin.trusted_advisor import UNAVAILABLE_REASON, TrustedAdvisorPlugin


def _checks(stubber, ids=('chk1',)):
    stubber.add_response('describe_trusted_advisor_checks', {'checks': [
        {'id': i, 'name': f'limit {i}', 'description': 'd', 'category': 'service_limits', 'metadata': []}
        for i in ids] + [
        {'id': 'cost1', 'name': 'idle', 'description': 'd', 'category': 'cost_optimizing', 'metadata': []}]},
        {'language': 'en'})


def _result(stubber, check_id, resources):
    stubber.add_response('describe_trusted_advisor_check_result', {'result': {
        'checkId': check_id, 'timestamp': '2026-10-09T10:00:00Z', 'status': 'warning',
        'resourcesSummary': {'resourcesProcessed': 9, 'resourcesFlagged': len(resources),
                             'resourcesIgnored': 0, 'resourcesSuppressed': 0},
        'categorySpecificSummary': {}, 'flaggedResources': resources}},
        {'checkId': check_id, 'language': 'en'})


def _resource(region, service, limit_name, limit, usage, status, suppressed=False, rid='r'):
    return {'status': 'warning', 'region': region, 'resourceId': rid, 'isSuppressed': suppressed,
            'metadata': [region, service, limit_name, limit, usage, status]}


@pytest.fixture
def plugin(factory):
    return TrustedAdvisorPlugin({}, factory=factory)


def test_returns_flagged_limits_sorted_red_first_then_utilization(factory, plugin):
    support = factory.add('support')
    _checks(support, ('a', 'b'))
    _result(support, 'a', [_resource('us-east-1', 'EC2', 'Running On-Demand Standard instances', '1,000', '850', 'Yellow')])
    _result(support, 'b', [
        _resource('us-west-2', 'VPC', 'VPCs per Region', '5', '5', 'Red'),
        _resource('us-east-1', 'IAM', 'Roles', '1000', '10', 'Green'),
        _resource('us-east-1', 'RDS', 'DB instances', '40', '39', 'Yellow', suppressed=True),
    ])

    out = json.loads(plugin.service_limits(account_id='111122223333'))

    assert out['status'] == 'OK' and out['source'] == 'trusted_advisor'
    assert out['checks_examined'] == 2 and out['checks_failed'] == 0 and out['flagged_count'] == 2
    assert [(r['service'], r['status'], r['utilization_pct']) for r in out['flagged']] == [
        ('VPC', 'Red', 100.0), ('EC2', 'Yellow', 85.0)]
    assert factory.calls[0] == ('support', '111122223333', 'us-east-1')


def test_region_filter(factory, plugin):
    support = factory.add('support')
    _checks(support)
    _result(support, 'chk1', [_resource('us-east-1', 'EC2', 'x', '10', '9', 'Yellow'),
                              _resource('eu-west-1', 'EC2', 'x', '10', '9', 'Yellow')])
    out = json.loads(plugin.service_limits(region='eu-west-1'))
    assert [r['region'] for r in out['flagged']] == ['eu-west-1']


def test_unlimited_or_unparseable_values_do_not_crash(factory, plugin):
    support = factory.add('support')
    _checks(support)
    _result(support, 'chk1', [_resource('us-east-1', 'S3', 'Buckets', 'Unlimited', '3', 'Yellow')])
    [row] = json.loads(plugin.service_limits())['flagged']
    assert row['utilization_pct'] is None and row['limit'] is None and row['usage'] == 3.0


def test_malformed_metadata_rows_are_ignored(factory, plugin):
    support = factory.add('support')
    _checks(support)
    _result(support, 'chk1', [{'status': 'warning', 'region': 'r', 'resourceId': 'x', 'metadata': ['short']}])
    assert json.loads(plugin.service_limits())['flagged'] == []


def test_basic_support_plan_degrades_with_clear_message(factory, plugin):
    support = factory.add('support')
    support.add_client_error('describe_trusted_advisor_checks', service_error_code='SubscriptionRequiredException',
                             service_message='AWS Premium Support Subscription is required', http_status_code=400)
    out = json.loads(plugin.service_limits())
    assert out == {'status': 'UNAVAILABLE', 'reason': UNAVAILABLE_REASON}
    assert 'support plan' in out['reason']


def test_subscription_error_on_a_result_call_also_degrades(factory, plugin):
    support = factory.add('support')
    _checks(support)
    support.add_client_error('describe_trusted_advisor_check_result',
                             service_error_code='SubscriptionRequiredException', http_status_code=400)
    assert json.loads(plugin.service_limits())['status'] == 'UNAVAILABLE'


def test_one_failing_check_is_counted_not_fatal(factory, plugin):
    support = factory.add('support')
    _checks(support, ('a', 'b'))
    support.add_client_error('describe_trusted_advisor_check_result', service_error_code='InternalServerError',
                             http_status_code=500)
    _result(support, 'b', [_resource('us-east-1', 'EC2', 'x', '10', '9', 'Yellow')])
    out = json.loads(plugin.service_limits())
    assert out['status'] == 'OK' and out['checks_failed'] == 1 and out['flagged_count'] == 1


def test_access_denied_is_reported_as_error_code(factory, plugin):
    support = factory.add('support')
    support.add_client_error('describe_trusted_advisor_checks', service_error_code='AccessDeniedException',
                             http_status_code=403)
    assert json.loads(plugin.service_limits()) == {'status': 'ERROR', 'error_code': 'AccessDeniedException'}


def test_account_access_error_from_the_factory_becomes_compact_json():
    class AccountAccessError(Exception):
        def __init__(self, account_id, reason):
            super().__init__(reason)
            self.account_id, self.reason = account_id, reason

    class DenyingFactory:
        def client(self, service, *, account_id='', region=''):
            raise AccountAccessError(account_id, 'role not assumable')

    out = json.loads(TrustedAdvisorPlugin({}, factory=DenyingFactory()).service_limits('999988887777'))
    assert out == {'status': 'ACCOUNT_ACCESS_ERROR', 'account_id': '999988887777', 'reason': 'role not assumable'}


def test_unexpected_errors_are_not_swallowed():
    class BrokenFactory:
        def client(self, service, *, account_id='', region=''):
            raise RuntimeError('programming error')

    with pytest.raises(RuntimeError):
        TrustedAdvisorPlugin({}, factory=BrokenFactory()).service_limits()


def test_tool_is_a_strands_tool_that_delegates(factory, plugin):
    support = factory.add('support')
    _checks(support)
    _result(support, 'chk1', [_resource('us-east-1', 'EC2', 'x', '10', '10', 'Red')])
    [tool_fn] = plugin.tools()
    assert tool_fn.tool_name == 'trusted_advisor_service_limits'
    assert set(tool_fn.tool_spec['inputSchema']['json']['properties']) == {'account_id', 'region'}
    assert json.loads(tool_fn(account_id='', region=''))['flagged'][0]['status'] == 'Red'


def test_metadata_and_required_iam(plugin):
    assert (plugin.id, plugin.kind) == ('trusted_advisor', 'tool')
    [statement] = plugin.required_iam
    assert set(statement['Action']) == {'support:DescribeTrustedAdvisorChecks',
                                        'support:DescribeTrustedAdvisorCheckResult'}
