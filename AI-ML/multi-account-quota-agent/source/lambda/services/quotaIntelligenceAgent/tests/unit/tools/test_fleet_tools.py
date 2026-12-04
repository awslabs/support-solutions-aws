# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""list_accounts, compare_accounts and fleet_overview: live fan-out, partial failure, caching."""

import contextvars
import json
import threading
import time
from types import SimpleNamespace

import pytest

from accounts.models import AccountAccessError, AccountForbidden
from accounts.factory import reset_client_factory
from tests.fakes.accounts import StaticRegistry
from tools import compare_accounts, fleet_overview
from tools import _fanout
from .fakes import HUB, FakeCloudWatch, FakeFactory, FakeServiceQuotas, hourly, metric_key, quota, spoke

A, B, C = '222222222222', '333333333333', '444444444444'


class RegistryFactory(FakeFactory):
    """The tool tests' fake factory plus the registry the selection code reads (the fleet it serves is `views`)."""

    def __init__(self, accounts=()):
        super().__init__(accounts)
        self.registry = StaticRegistry(lambda: list(self.views.values()))


@pytest.fixture
def factory():
    fake = RegistryFactory()
    reset_client_factory(fake)
    return fake


def call(tool, **kwargs):
    return json.loads(tool(**kwargs))


def populate(factory, account_id, used, limit=100, service='ec2', code='L-A', delay=0.0):
    q = quota(code, 'Running vCPUs', limit, service=service)
    sq = FakeServiceQuotas({service: [q]}, delay=delay)
    cw = FakeCloudWatch({metric_key(q['UsageMetric']): hourly([used])})
    factory.add_client('service-quotas', sq, account_id)
    factory.add_client('cloudwatch', cw, account_id)
    return sq, cw


@pytest.fixture
def fleet(factory):
    for account_id, alias in ((A, 'alpha'), (B, 'bravo'), (C, 'charlie')):
        factory.views[account_id] = spoke(account_id, alias)
    populate(factory, HUB, 20)
    populate(factory, A, 90)
    populate(factory, B, 40)
    populate(factory, C, 70)
    return factory


class TestCompareAccounts:
    def test_specific_quota_sorted_by_utilization(self, fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert [(r['account_id'], r['utilization_pct']) for r in result['accounts']] == [
            (A, 90.0), (C, 70.0), (B, 40.0), (HUB, 20.0)]
        assert result['complete'] is True and result['errors'] == []
        assert result['accounts'][0]['account_alias'] == 'alpha' and result['accounts'][0]['status'] == 'ERROR'

    def test_service_level_compares_the_top_quota_of_each_account(self, fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2')
        top = result['accounts'][0]
        assert top['account_id'] == A and top['utilization_pct'] == 90.0 and top['top_quota']['quota_code'] == 'L-A'
        assert top['quotas_at_or_above_80_pct'] == 1

    def test_one_failing_account_does_not_hide_the_others(self, fleet):
        fleet.denied[B] = AccountAccessError(B, 'The Multi-Account Quota Agent role could not be assumed in this account.')
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert [r['account_id'] for r in result['accounts']] == [A, C, HUB]
        assert result['errors'] == [{'account_id': B, 'region': 'us-east-1', 'error_type': 'AccountAccessError',
                                     'message': 'The Multi-Account Quota Agent role could not be assumed in this account.'}]
        assert result['complete'] is False

    def test_unexpected_exception_in_one_account_is_isolated(self, fleet):
        fleet.clients[(C, 'cloudwatch')] = FakeCloudWatch(fail=RuntimeError('boom'))
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert len(result['accounts']) == 3 and result['errors'][0]['account_id'] == C
        assert result['errors'][0]['error_type'] == 'RuntimeError'

    def test_requested_ids_the_caller_cannot_use_are_reported_uniformly(self, fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A',
                      account_ids=[A, '999999999999'])
        assert [r['account_id'] for r in result['accounts']] == [A]
        assert result['errors'][0]['account_id'] == '999999999999' and 'not registered' in result['errors'][0]['message']

    def test_slow_account_is_cut_off_by_the_time_budget(self, fleet, monkeypatch):
        monkeypatch.setenv('SCAN_BUDGET_SECONDS', '0.3')
        release, finished = threading.Event(), []

        def blocked(**kwargs):
            release.wait(10)
            finished.append(True)

        fleet.clients[(B, 'service-quotas')] = SimpleNamespace(get_service_quota=blocked)
        try:
            result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
            assert finished == []                  # the call came back while the slow read was still blocked: no clock bound
        finally:
            release.set()
        assert any(e['account_id'] == B and e['error_type'] == 'TimeoutError' for e in result['errors'])
        assert len(result['accounts']) == 3

    def test_at_most_25_accounts_per_call(self, factory):
        for n in range(30):
            account_id = f'{500000000000 + n}'
            factory.views[account_id] = spoke(account_id, f'acct{n:02d}')
            populate(factory, account_id, 10 + n)
        populate(factory, HUB, 5)
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert result['units_compared'] == 25 and result['truncated'] is True and result['complete'] is False

    def test_regions_argument_is_applied_to_every_account_and_validated_per_account(self, fleet):
        fleet.views[A] = spoke(A, 'alpha', regions=('us-east-1', 'eu-west-1'))
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A',
                      account_ids=[A, B], regions=['eu-west-1'])
        assert [(r['account_id'], r['region']) for r in result['accounts']] == [(A, 'eu-west-1')]
        assert result['errors'][0]['account_id'] == B and 'not enabled' in result['errors'][0]['message']

    def test_worker_threads_carry_the_callers_identity(self, fleet, monkeypatch):
        var = contextvars.ContextVar('who', default=None)
        monkeypatch.setattr('accounts.authz.current_context', var.get)
        var.set(SimpleNamespace(actor=SimpleNamespace(sub='caller-7', groups=())))
        call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert set(fleet.seen_actors) == {'caller-7'}

    def test_outliers_are_flagged_against_the_median(self, fleet):
        for account_id in (HUB, B, C):
            populate(fleet, account_id, 10)
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert [o['account_id'] for o in result['outliers']] == [A]

    def test_account_without_usage_data_is_listed_separately(self, fleet):
        fleet.clients[(B, 'cloudwatch')] = FakeCloudWatch()
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert [r['account_id'] for r in result['no_usage_data']] == [B]
        assert B not in [r['account_id'] for r in result['accounts']]

    def test_invalid_service_code(self, fleet):
        assert call(compare_accounts.compare_accounts, service_code='bad code')['error'] == 'invalid_service_code'


class TestFleetOverview:
    def test_ranks_findings_across_accounts(self, fleet):
        result = call(fleet_overview.fleet_overview, service_codes=['ec2'], min_utilization=60, top_n=2)
        assert [(f['account_id'], f['utilization_pct']) for f in result['top']] == [(A, 90.0), (C, 70.0)]
        assert result['total_findings'] == 2 and result['complete'] is True and result['cached'] is False
        assert [a['account_id'] for a in result['accounts']][:2] == [A, C]
        assert result['top'][0]['account_alias'] == 'alpha'

    def test_failed_account_is_reported_and_result_is_incomplete(self, fleet):
        fleet.denied[A] = AccountAccessError(A, 'cannot assume')
        result = call(fleet_overview.fleet_overview, service_codes=['ec2'])
        assert [f['account_id'] for f in result['top']] == [C]
        assert result['errors'][0]['account_id'] == A and result['complete'] is False

    def test_catalog_defaults_when_no_services_are_given(self, fleet, monkeypatch):
        monkeypatch.setenv('SCAN_SERVICES', 'ec2')
        assert call(fleet_overview.fleet_overview)['services_scanned'] == ['ec2']

    def test_result_is_cached_for_five_minutes(self, fleet, state_table):
        first = call(fleet_overview.fleet_overview, service_codes=['ec2'])
        listed = len(fleet.clients[(A, 'service-quotas')].list_calls)
        second = call(fleet_overview.fleet_overview, service_codes=['ec2'])
        assert second['cached'] is True and second['top'] == first['top']
        assert len(fleet.clients[(A, 'service-quotas')].list_calls) == listed
        (item,) = [i for i in state_table.scan()['Items'] if i['pk'].startswith('FLEET#')]
        assert item['sk'] == 'RESULT' and 250 < int(item['ttl']) - time.time() <= 300

    def test_cache_key_depends_on_inputs_and_on_the_callers_accessible_accounts(self, fleet, state_table):
        call(fleet_overview.fleet_overview, service_codes=['ec2'])
        assert call(fleet_overview.fleet_overview, service_codes=['ec2'], min_utilization=10)['cached'] is False
        del fleet.views[C]
        assert call(fleet_overview.fleet_overview, service_codes=['ec2'])['cached'] is False
        keys = {i['pk'] for i in state_table.scan()['Items'] if i['pk'].startswith('FLEET#')}
        assert len(keys) == 3

    def test_incomplete_results_are_not_cached(self, fleet, state_table):
        fleet.denied[A] = AccountAccessError(A, 'cannot assume')
        call(fleet_overview.fleet_overview, service_codes=['ec2'])
        assert not [i for i in state_table.scan()['Items'] if i['pk'].startswith('FLEET#')]

    @pytest.mark.parametrize('kwargs,error', [
        ({'top_n': 0}, 'invalid_top_n'), ({'top_n': 101}, 'invalid_top_n'),
        ({'min_utilization': -1}, 'invalid_min_utilization'), ({'service_codes': ['no way']}, 'invalid_service_code'),
    ])
    def test_input_validation(self, fleet, kwargs, error):
        assert call(fleet_overview.fleet_overview, **kwargs)['error'] == error


def test_worker_split_stays_near_eight_threads():
    assert _fanout.worker_split(1) == (1, 8)
    assert _fanout.worker_split(4) == (4, 2)
    assert _fanout.worker_split(40) == (8, 1)


def test_account_forbidden_is_an_account_access_error():
    assert issubclass(AccountForbidden, AccountAccessError)


# ------------------------------------------------------------------------------------ selectors

from accounts.models import AccountView  # noqa: E402
from tools import quota_details  # noqa: E402

ORG = 'o-aaaaaaaaaa'
OTHER_ORG = 'o-bbbbbbbbbb'
PROD, DEV, SUB = 'ou-ab12-11111111', 'ou-ab12-22222222', 'ou-ab12-33333333'


def org_member(account_id, alias, org_id=ORG, ou_path=(PROD,), **kwargs):
    return AccountView(account_id=account_id, alias=alias, role_arn=f'arn:aws:iam::{account_id}:role/R', regions=('us-east-1',),
                       source='org', org_id=org_id, ou_id=ou_path[-1], ou_path=tuple(ou_path), **kwargs)


@pytest.fixture
def org_fleet(factory):
    members = {
        '600000000001': org_member('600000000001', 'prod one', ou_path=(PROD,)),
        '600000000002': org_member('600000000002', 'prod two', ou_path=(PROD, SUB)),
        '600000000003': org_member('600000000003', 'dev one', ou_path=(DEV,)),
        '600000000004': org_member('600000000004', 'other org', org_id=OTHER_ORG, ou_path=(PROD,)),
        '600000000005': org_member('600000000005', 'pending', ou_path=(PROD,), status='pending_role'),
    }
    factory.views.update(members)
    for n, account_id in enumerate(members):
        populate(factory, account_id, 30 + n * 10)
    populate(factory, HUB, 20)
    return factory


class TestSelectors:
    def test_an_organization_expands_to_its_active_members_and_reports_how_many_matched(self, org_fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[ORG])
        assert sorted(r['account_id'] for r in result['accounts']) == ['600000000001', '600000000002', '600000000003']
        assert result['matched'] == 3 and result['truncated'] is False and result['complete'] is True

    def test_an_ou_path_includes_the_units_below_it(self, org_fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[f'{ORG}/{PROD}'])
        assert sorted(r['account_id'] for r in result['accounts']) == ['600000000001', '600000000002'] and result['matched'] == 2
        narrower = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[f'{ORG}/{SUB}'])
        assert [r['account_id'] for r in narrower['accounts']] == ['600000000002']

    def test_selectors_mix_with_account_ids_and_a_bad_one_is_reported_while_the_rest_run(self, org_fleet):
        result = call(fleet_overview.fleet_overview, service_codes=['ec2'], min_utilization=0,
                      account_ids=[f'{ORG}/{DEV}', '600000000004', 'o-neverheard1', 'not a selector', f'{ORG}/ou-zz99-99999999'])
        assert sorted(a['account_id'] for a in result['accounts']) == ['600000000003', '600000000004']
        bad = {e['account_id']: e['message'] for e in result['errors']}
        assert set(bad) == {'o-neverheard1', 'not a selector', f'{ORG}/ou-zz99-99999999'}
        assert set(bad.values()) == {'The account is not registered or you do not have access to it.'}
        assert result['matched'] == 2 and result['complete'] is False

    def test_a_cap_of_twenty_five_reports_matched_above_used(self, factory):
        for n in range(40):
            account_id = f'{700000000000 + n}'
            factory.views[account_id] = org_member(account_id, f'm{n:02d}')
            populate(factory, account_id, 10 + n)
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[ORG])
        assert result['units_compared'] == 25 and result['matched'] == 40 and result['truncated'] is True
        overview = call(fleet_overview.fleet_overview, service_codes=['ec2'], min_utilization=0, account_ids=[ORG], top_n=5)
        assert overview['matched'] == 40 and overview['truncated'] is True and overview['complete'] is False

    def test_a_result_that_only_covers_part_of_the_fleet_is_cached_too_and_says_so(self, factory, state_table):
        """It used to be recomputed on every call: forty accounts match, twenty-five are read, and the same question a minute
        later read the CloudWatch metrics (a billed API) again for all of them."""
        for n in range(40):
            account_id = f'{700000000000 + n}'
            factory.views[account_id] = org_member(account_id, f'm{n:02d}')
            populate(factory, account_id, 10 + n)
        ask = dict(service_codes=['ec2'], min_utilization=0, account_ids=[ORG], top_n=5)

        first = call(fleet_overview.fleet_overview, **ask)
        reads = sum(len(client.list_calls) for (account, service), client in factory.clients.items() if service == 'service-quotas')
        second = call(fleet_overview.fleet_overview, **ask)

        assert first['truncated'] is True and first['complete'] is False and first['cached'] is False
        assert second['cached'] is True and second['truncated'] is True and second['complete'] is False
        assert second['matched'] == 40 and second['top'] == first['top']
        assert sum(len(client.list_calls) for (account, service), client in factory.clients.items()
                   if service == 'service-quotas') == reads
        assert len([i for i in state_table.scan()['Items'] if i['pk'].startswith('FLEET#')]) == 1

    def test_a_partial_result_with_a_failed_account_is_still_not_cached(self, factory, state_table):
        for n in range(30):
            account_id = f'{700000000000 + n}'
            factory.views[account_id] = org_member(account_id, f'm{n:02d}')
            populate(factory, account_id, 10 + n)
        factory.denied['700000000001'] = AccountAccessError('700000000001', 'cannot assume')

        result = call(fleet_overview.fleet_overview, service_codes=['ec2'], min_utilization=0, account_ids=[ORG])

        assert result['truncated'] is True and result['errors']
        assert not [i for i in state_table.scan()['Items'] if i['pk'].startswith('FLEET#')]

    def test_the_star_selector_and_no_selector_mean_every_usable_account(self, org_fleet):
        star = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=['*'])
        none = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A')
        assert sorted(r['account_id'] for r in star['accounts']) == sorted(r['account_id'] for r in none['accounts'])
        assert HUB in {r['account_id'] for r in star['accounts']} and '600000000005' not in {r['account_id'] for r in star['accounts']}

    def test_a_pending_member_named_by_id_is_still_tried(self, org_fleet):
        result = call(compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=['600000000005'])
        assert [r['account_id'] for r in result['accounts']] == ['600000000005']

    def test_fleet_overview_takes_regions_and_includes_them_in_the_cache_key(self, org_fleet, state_table):
        view = org_fleet.views['600000000001']
        org_fleet.views['600000000001'] = AccountView(**{**view.__dict__, 'regions': ('us-east-1', 'eu-west-1')})
        ask = dict(service_codes=['ec2'], min_utilization=0, account_ids=['600000000001'])
        first = call(fleet_overview.fleet_overview, regions=['eu-west-1'], **ask)
        assert first['cached'] is False and first['complete'] is True and first['accounts'][0]['regions_scanned'] == 1
        assert {(c[1], c[2]) for c in org_fleet.calls if c[1] == '600000000001'} == {('600000000001', 'eu-west-1')}
        assert call(fleet_overview.fleet_overview, regions=['eu-west-1'], **ask)['cached'] is True
        assert call(fleet_overview.fleet_overview, regions=['us-east-1'], **ask)['cached'] is False
        assert call(fleet_overview.fleet_overview, **ask)['accounts'][0]['regions_scanned'] == 2           # its own two Regions

    def test_regions_are_validated(self, org_fleet):
        assert call(fleet_overview.fleet_overview, regions=['mars-1'])['error'] == 'invalid_region'

    def test_single_account_tools_keep_the_twelve_digit_or_self_rule(self, org_fleet):
        for bad in (ORG, f'{ORG}/{PROD}', '*'):
            result = call(quota_details.get_quota_details, service_code='ec2', quota_code='L-A', account_id=bad)
            assert result['status'] == 'ACCOUNT_ACCESS_ERROR', bad

    def test_the_selection_helpers_return_the_pieces(self, org_fleet):
        selected = _fanout.select([ORG, 'bad one'])
        assert [v.account_id for v in selected.views] == ['600000000003', '600000000001', '600000000002']      # listing order
        assert selected.matched == 3 and selected.truncated is False and len(selected.errors) == 1
        views, errors, truncated = _fanout.select_accounts([ORG])
        assert len(views) == 3 and errors == [] and truncated is False
        assert _fanout.select(['nonsense']).views == [] and _fanout.select(['nonsense']).matched == 0
