# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Both allow-lists are enforced where an account is read, for every caller, the scanner and the factory."""

import pytest
from botocore.client import BaseClient

from accounts.factory import ClientFactory
from accounts.models import SCAN_ACTOR_SUB, AccountAccessError, AccountNotAllowed
from fleet.scanner import FleetScanner
from .conftest import APPROVER, HUB_ID, MEMBER, ORG_A, ORG_B, SPOKE_ID, SSM_PREFIX, FakeSts, make_ctx, member_item, register

M1, M2 = '910000000001', '910000000002'


@pytest.fixture(autouse=True)
def lists(monkeypatch):
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_A)
    monkeypatch.delenv('ALLOWED_SPOKE_ACCOUNT_IDS', raising=False)


@pytest.fixture
def two_members(put_item):
    put_item(member_item(M1, 'alpha member', org_id=ORG_A, status='active'))
    put_item(member_item(M2, 'pending member', org_id=ORG_A, status='pending_role'))


@pytest.fixture
def factory(registry, clock):
    return ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=lambda *a: None)


def scan_targets(factory):
    scanner = FleetScanner(factory=factory, registry=None, deduper=None, audit=None, budget=None, summarizer_factory=None,
                           hub_account_id='111111111111')
    return [t.account_id for t in scanner._targets(make_ctx(SCAN_ACTOR_SUB, ['quota-approvers']), (), ())]


class TestOrganizationAllowList:
    def test_a_member_of_a_listed_organization_reads_as_stored(self, registry, factory, two_members):
        assert registry.get(APPROVER, M1).status == 'active' and registry.get(APPROVER, M2).status == 'pending_role'
        assert factory.resolve(M1, '', APPROVER)[0].account_id == M1

    def test_removing_an_org_from_the_allow_list_stops_use_immediately(self, registry, factory, two_members, monkeypatch, actor):
        actor(APPROVER)
        registry.list_accessible(APPROVER)                                  # warm both caches while the organization is allowed
        registry.get(APPROVER, M1)
        assert M1 in scan_targets(factory)

        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_B)               # a stack update that no longer lists the organization

        view = registry.get(APPROVER, M1)
        assert (view.status, view.disabled_reason) == ('disabled', 'org_not_allowed')
        listed = {v.account_id: v for v in registry.list_accessible(APPROVER)}
        assert listed[M1].status == listed[M2].status == 'disabled'
        assert {listed[M1].disabled_reason, listed[M2].disabled_reason} == {'org_not_allowed'}
        with pytest.raises(AccountAccessError, match='disabled'):
            factory.resolve(M1, '', APPROVER)
        with pytest.raises(AccountAccessError, match='disabled'):
            factory.client('cloudwatch', account_id=M1)
        assert M1 not in scan_targets(factory) and M2 not in scan_targets(factory)

    def test_emptying_the_allow_list_disables_every_member_for_every_caller(self, registry, factory, two_members, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        for ctx in (APPROVER, MEMBER, make_ctx(SCAN_ACTOR_SUB, ['quota-approvers']), make_ctx('system:org-sync', ['quota-approvers'])):
            assert registry.get(ctx, M1).status == 'disabled'
        assert scan_targets(factory) == [HUB_ID]                                  # only the hub is left to scan

    def test_the_stored_item_is_not_rewritten_by_a_read(self, registry, two_members, monkeypatch, aws):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        registry.get(APPROVER, M1)
        registry.list_accessible(APPROVER)
        assert aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{M1}'})['Item']['status'] == 'active'

    def test_adding_the_organization_back_restores_the_stored_status_at_once(self, registry, two_members, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        assert registry.get(APPROVER, M1).status == 'disabled'
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_A)
        assert registry.get(APPROVER, M1).status == 'active'

    def test_the_organization_view_counts_members_as_they_read_now(self, orgs, org, registry, put_item, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', f'{ORG_A},{org.org_id}')
        put_item(member_item(M1, 'm', org_id=ORG_A))
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', org.org_id)
        registry.invalidate_listing()
        assert registry.all_views()[0].status == 'disabled'

    def test_a_viewer_sees_a_disabled_member_not_a_hidden_one(self, registry, two_members, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_B)
        assert registry.get(MEMBER, M1).status == 'disabled'            # still the viewer's account, now unusable


class TestSpokeAllowList:
    @pytest.fixture(autouse=True)
    def spoke_list(self, monkeypatch):
        monkeypatch.setenv('ALLOWED_SPOKE_ACCOUNT_IDS', f'{SPOKE_ID},333333333333')

    def test_manual_account_outside_the_spoke_list_reads_disabled_while_organizations_are_listed(self, registry, put_item):
        put_item({'pk': 'REGISTRY', 'sk': 'ACCOUNT#444444444444', 'account_id': '444444444444', 'alias': 'unlisted',
                  'role_arn': 'arn:aws:iam::444444444444:role/MultiAccountQuotaAgentSpokeRole', 'regions': ['us-east-1'],
                  'allowed_groups': ['team-a'], 'status': 'active', 'tags': {}, 'external_id_param': 'p'})
        put_item({'pk': 'REGISTRY', 'sk': f'ACCOUNT#{SPOKE_ID}', 'account_id': SPOKE_ID, 'alias': 'listed',
                  'role_arn': f'arn:aws:iam::{SPOKE_ID}:role/MultiAccountQuotaAgentSpokeRole', 'regions': ['us-east-1'],
                  'allowed_groups': ['team-a'], 'status': 'active', 'tags': {}, 'external_id_param': 'p'})
        unlisted, listed = registry.get(APPROVER, '444444444444'), registry.get(APPROVER, SPOKE_ID)
        assert (unlisted.status, unlisted.disabled_reason) == ('disabled', 'account_not_allowed')
        assert listed.status == 'active' and listed.disabled_reason == ''

    def test_a_manual_account_that_belongs_to_a_listed_organization_is_allowed(self, registry, put_item):
        put_item(member_item('444444444444', 'converted', source='', org_id=ORG_A))
        put_item(member_item('555555555555', 'converted elsewhere', source='', org_id=ORG_B))
        assert registry.get(APPROVER, '444444444444').status == 'active'
        assert registry.get(APPROVER, '555555555555').status == 'disabled'

    def test_without_listed_organizations_iam_covers_the_list_and_the_registry_adds_nothing(self, registry, put_item, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        put_item({'pk': 'REGISTRY', 'sk': 'ACCOUNT#444444444444', 'account_id': '444444444444', 'alias': 'unlisted',
                  'role_arn': 'arn:aws:iam::444444444444:role/MultiAccountQuotaAgentSpokeRole', 'regions': ['us-east-1'],
                  'allowed_groups': [], 'status': 'active', 'tags': {}, 'external_id_param': 'p'})
        assert registry.get(APPROVER, '444444444444').status == 'active'

    def test_an_empty_spoke_list_leaves_manual_accounts_unrestricted(self, registry, put_item, monkeypatch):
        monkeypatch.delenv('ALLOWED_SPOKE_ACCOUNT_IDS')
        put_item({'pk': 'REGISTRY', 'sk': 'ACCOUNT#444444444444', 'account_id': '444444444444', 'alias': 'unlisted',
                  'role_arn': 'arn:aws:iam::444444444444:role/MultiAccountQuotaAgentSpokeRole', 'regions': ['us-east-1'],
                  'allowed_groups': [], 'status': 'active', 'tags': {}, 'external_id_param': 'p'})
        assert registry.get(APPROVER, '444444444444').status == 'active'

    def test_registering_an_account_that_is_neither_listed_nor_in_an_allowed_organization_is_refused(self, registry, aws):
        with pytest.raises(AccountNotAllowed) as caught:
            registry.register(APPROVER, '444444444444', alias='nope')
        assert 'AllowedSpokeAccountIds' in caught.value.reason
        assert aws.ddb.Table('qs-state').scan()['Items'] == [] and aws.ssm.describe_parameters()['Parameters'] == []
        assert register(registry, SPOKE_ID).created                                  # a listed id is fine

    def test_registering_a_member_of_an_allowed_organization_is_accepted(self, registry, put_item):
        put_item(member_item('444444444444', 'member', org_id=ORG_A))
        assert registry.register(APPROVER, '444444444444', alias='by hand').converted_from_org is True

    @pytest.mark.parametrize('organizations,spokes,account,org_id,expected', [
        ('', '', SPOKE_ID, '', True), ('', SPOKE_ID, '444444444444', '', True),
        (ORG_A, '', '444444444444', '', True), (ORG_A, SPOKE_ID, SPOKE_ID, '', True),
        (ORG_A, SPOKE_ID, '444444444444', '', False), (ORG_A, SPOKE_ID, '444444444444', ORG_A, True),
        (ORG_A, SPOKE_ID, '444444444444', ORG_B, False), (f'{ORG_A},{ORG_B}', SPOKE_ID, '444444444444', ORG_B, True),
    ])
    def test_account_allowed_truth_table(self, registry, monkeypatch, organizations, spokes, account, org_id, expected):
        from accounts.models import AccountView
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', organizations)
        monkeypatch.setenv('ALLOWED_SPOKE_ACCOUNT_IDS', spokes)
        existing = AccountView(account_id=account, alias='x', org_id=org_id) if org_id else None
        assert registry.account_allowed(account, existing) is expected


class TestExternalIdCache:
    @pytest.fixture
    def get_parameter_calls(self, monkeypatch):
        seen = []
        original = BaseClient._make_api_call

        def spy(self, operation_name, api_params):
            if operation_name == 'GetParameter':
                seen.append(api_params.get('Name'))
            return original(self, operation_name, api_params)

        monkeypatch.setattr(BaseClient, '_make_api_call', spy)
        return seen

    def test_external_id_is_read_once_for_members_sharing_a_parameter(self, registry, aws, put_item, get_parameter_calls, clock):
        param = f'{SSM_PREFIX}/accounts/{ORG_A}/external-id'
        aws.ssm.put_parameter(Name=param, Value='org-wide-id-0123456789', Type='SecureString')
        for n in range(1000):
            put_item(member_item(f'{920000000000 + n}', f'm{n:04d}', org_id=ORG_A, external_id_param=param))
        views = [v for v in registry.list_accessible(APPROVER) if v.source == 'org']
        assert len(views) == 1000
        values = {registry.get_external_id(v) for v in views}
        assert values == {'org-wide-id-0123456789'} and get_parameter_calls == [param]

    def test_the_cache_expires_after_five_minutes_and_is_dropped_by_a_denied_assumption(self, registry, aws, put_item,
                                                                                         get_parameter_calls, clock, factory):
        param = f'{SSM_PREFIX}/accounts/{ORG_A}/external-id'
        aws.ssm.put_parameter(Name=param, Value='org-wide-id-0123456789', Type='SecureString')
        put_item(member_item(M1, 'm', org_id=ORG_A, external_id_param=param))
        view = registry.get(APPROVER, M1)
        registry.get_external_id(view)
        clock.now += 299
        registry.get_external_id(view)
        assert len(get_parameter_calls) == 1
        clock.now += 2
        registry.get_external_id(view)
        assert len(get_parameter_calls) == 2
        # a denied assumption means the id may have been rotated: the next assumption reads it again
        from botocore.exceptions import ClientError
        factory._sts = FakeSts(clock, fail_with=ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'x'}}, 'AssumeRole'))
        with pytest.raises(AccountAccessError):
            factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=APPROVER)
        assert len(get_parameter_calls) == 2
        factory._sts = FakeSts(clock)
        factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=APPROVER, fresh=True)
        assert len(get_parameter_calls) == 3

    def test_a_missing_parameter_is_not_cached(self, registry, put_item, get_parameter_calls):
        put_item(member_item(M1, 'm', org_id=ORG_A, external_id_param=f'{SSM_PREFIX}/accounts/{ORG_A}/missing'))
        view = registry.get(APPROVER, M1)
        for _ in range(2):
            with pytest.raises(AccountAccessError):
                registry.get_external_id(view)
        assert len(get_parameter_calls) == 2

    def test_register_and_remove_forget_the_cached_id_of_an_account(self, registry, aws, get_parameter_calls):
        monkey_id = register(registry).external_id
        view = registry.get(APPROVER, SPOKE_ID)
        assert registry.get_external_id(view) == monkey_id
        registry.register(APPROVER, SPOKE_ID, alias='again', rotate_external_id=True)
        assert registry.get_external_id(registry.get(APPROVER, SPOKE_ID)) != monkey_id
