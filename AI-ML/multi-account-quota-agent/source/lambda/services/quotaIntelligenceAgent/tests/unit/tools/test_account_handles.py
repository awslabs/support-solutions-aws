# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The tools take the names that the deployment notes use: the alias and the label exactly as printed, for the account of an
organization as well, and refuse a name that the caller may not use like an unknown id.

The real registry (moto) and the real factory resolve the names; only the AWS clients behind them are fakes."""

import dataclasses
import json

import pytest

from accounts import authz  # noqa: F401
from accounts.factory import ClientFactory, reset_client_factory
from accounts.models import NOT_AVAILABLE_REASON
from agent import core
from agent.prompts import AccountLabel
from context import Actor, RequestContext, reset_current_context, set_current_context
from data.models import AgentConfig
from tests.fakes.model import ScriptedModel, text_turn, tool_turn
from tests.unit.accounts.conftest import (  # noqa: F401  (fixtures of the registry tests)
    APPROVER as _APPROVER_NS, MEMBER as _MEMBER_NS, ORG_A, OU_PROD, aws, clock, env, orgs_on, put_item, put_org, register, registry,
    member_item)
from tools import analyze_trend, compare_accounts, core_tools, fleet_overview, live_quota_scanner, quota_details, throttle_events
from tools import _fanout
from .fakes import FakeCloudWatch, FakeServiceQuotas, hourly, metric_key, quota

TEAM_A, TEAM_B = '222222222222', '333333333333'
M_PROD, M_ROOT, M_DEV = '930000000001', '930000000002', '930000000003'
LABEL_PROD = f'Acme / {OU_PROD} (…0001)'


def actor_ctx(sub, groups, selected=()):
    base = RequestContext.system()
    return dataclasses.replace(base, actor=Actor(sub=sub, username=sub, email='', groups=tuple(groups), source_ip='',
                                                 user_agent_hash=''), selected_accounts=tuple(selected))


APPROVER = actor_ctx('approver-1', ['quota-approvers'])
VIEWER = actor_ctx('viewer-1', ['team-a'])


class FakeLogs:
    def __init__(self):
        self.calls = []

    def describe_log_groups(self, **kwargs):
        self.calls.append(kwargs)
        return {'logGroups': []}

    def get_paginator(self, name):
        calls = self.calls

        class Pages:
            def paginate(self, **kwargs):
                calls.append(kwargs)
                return iter([{'logGroups': []}])
        return Pages()


class FakeClientsFactory(ClientFactory):
    """The real resolution of accounts, with fake clients behind it."""

    def __init__(self, registry, clients):
        super().__init__(registry=registry, sts_client=object(), clock=lambda: 1.0, audit=lambda *a: None)
        self.clients = clients
        self.reads = []

    def client_for_account(self, view, service, region, *, ctx=None, fresh=False):
        self.reads.append((view.account_id, service))
        return self.clients[(view.account_id, service)]


@pytest.fixture
def world(registry, put_item, put_org, orgs_on, monkeypatch):
    import tools._metrics as metrics
    metrics.reset_usage_providers()
    metrics._providers = []
    put_org(ORG_A, 'Acme', {OU_PROD: 'Production'})
    register(registry, TEAM_A, 'Team A prod', allowed_groups=['team-a'])
    register(registry, TEAM_B, 'Team B prod', allowed_groups=['team-b'])
    put_item(member_item(M_PROD, 'AWS name of prod', org_id=ORG_A, ou_path=(OU_PROD,), groups=('team-a',)))
    put_item(member_item(M_ROOT, 'AWS name of root', org_id=ORG_A, ou_path=(), groups=('team-a',)))
    put_item(member_item(M_DEV, 'AWS name of dev', org_id=ORG_A, ou_path=(), groups=('team-b',)))
    clients = {}
    used = {'self': 20, TEAM_A: 90, TEAM_B: 40, M_PROD: 70, M_ROOT: 30, M_DEV: 10}
    for account_id, percent in used.items():
        q = quota('L-A', 'Running vCPUs', 100, service='ec2')
        clients[(account_id, 'service-quotas')] = FakeServiceQuotas({'ec2': [q]})
        clients[(account_id, 'cloudwatch')] = FakeCloudWatch({metric_key(q['UsageMetric']): hourly([percent])})
        clients[(account_id, 'logs')] = FakeLogs()
    factory = FakeClientsFactory(registry, clients)
    reset_client_factory(factory)
    yield factory
    reset_client_factory()


def run_as(ctx, tool, **kwargs):
    token = set_current_context(ctx)
    try:
        return json.loads(tool(**kwargs))
    finally:
        reset_current_context(token)


class TestSingleAccountTools:
    def test_the_label_of_an_organization_member_exactly_as_the_notes_print_it_reaches_the_account(self, world):
        """The live failure: analyze_throttle_events answered ACCOUNT_ACCESS_ERROR for this exact text."""
        result = run_as(APPROVER, throttle_events.analyze_throttle_events, account_id=LABEL_PROD, region='us-east-1')

        assert result.get('status') != 'ACCOUNT_ACCESS_ERROR', result
        assert result['error'] == 'no_log_groups' and ('930000000001', 'logs') in world.reads

    @pytest.mark.parametrize('name', [LABEL_PROD, f'  {LABEL_PROD.upper()}  ', '…0001', 'AWS name of prod', 'account (…0001)'])
    def test_every_form_reaches_the_member_through_a_tool_that_takes_one_account(self, world, name):
        result = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A', account_id=name,
                        region='us-east-1')

        assert result['account_id'] == M_PROD and result['latest_usage']['utilization_pct'] == 70.0

    def test_the_alias_of_a_registered_account_works_too(self, world):
        result = run_as(VIEWER, live_quota_scanner.scan_live_quotas, service_code='ec2', threshold_pct=0, account_id='Team A prod',
                        region='us-east-1')

        assert result['account_id'] == TEAM_A and [q['quota_code'] for q in result['quotas']] == ['L-A']

    def test_a_viewer_who_may_not_use_the_account_gets_the_refusal_of_an_unknown_name(self, world):
        hidden = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A',
                        account_id='Team B prod (…3333)', region='us-east-1')
        unknown = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A',
                         account_id='Nothing of the kind (…9999)', region='us-east-1')

        assert hidden['status'] == unknown['status'] == 'ACCOUNT_ACCESS_ERROR'
        assert hidden['reason'] == unknown['reason'] == NOT_AVAILABLE_REASON
        assert not [call for call in world.reads if call[0] == TEAM_B]

    def test_the_label_of_an_organization_member_that_a_viewer_may_not_use_is_refused_the_same_way(self, world):
        hidden = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A',
                        account_id=f'Acme / Root (…0003)', region='us-east-1')

        assert hidden['status'] == 'ACCOUNT_ACCESS_ERROR' and hidden['reason'] == NOT_AVAILABLE_REASON
        assert not [call for call in world.reads if call[0] == M_DEV]

    def test_an_ambiguous_name_says_which_accounts_it_fits(self, world, registry):
        register(registry, '444400001111', 'Twin', allowed_groups=['team-a'])
        register(registry, '444400004444', 'Twin', allowed_groups=['team-a'])

        result = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A', account_id='Twin',
                        region='us-east-1')

        assert result['status'] == 'ACCOUNT_ACCESS_ERROR' and 'Twin (…1111): 444400001111' in result['reason']
        assert 'Twin (…4444): 444400004444' in result['reason'] and result['reason'].endswith('Use the account ID.')

    @pytest.mark.parametrize('tool, arguments', [
        (quota_details.get_quota_details, {'service_code': 'ec2', 'quota_code': 'L-A'}),
        (live_quota_scanner.scan_live_quotas, {'service_code': 'ec2'}),
        (analyze_trend.analyze_usage_trend, {'service_code': 'ec2', 'quota_code': 'L-A'}),
        (throttle_events.analyze_throttle_events, {}),
    ])
    def test_the_other_single_account_tools_resolve_the_label_as_well(self, world, tool, arguments):
        result = run_as(APPROVER, tool, account_id=LABEL_PROD, region='us-east-1', **arguments)

        assert result.get('status') != 'ACCOUNT_ACCESS_ERROR', result


class TestToolsThatFanOut:
    def test_compare_accounts_takes_the_labels_as_the_notes_print_them(self, world):
        labels = [LABEL_PROD, 'Team A prod (…2222)', 'This account (account_id: self)']

        result = run_as(APPROVER, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=labels,
                        regions=['us-east-1'])

        assert result['errors'] == [] and {r['account_id'] for r in result['accounts']} == {M_PROD, TEAM_A, 'self'}

    def test_names_ids_and_selectors_can_be_mixed(self, world):
        result = run_as(APPROVER, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A',
                        account_ids=[TEAM_B, 'Acme / Root (…0002)', 'self'], regions=['us-east-1'])

        assert {r['account_id'] for r in result['accounts']} == {TEAM_B, M_ROOT, 'self'}

    def test_a_label_the_viewer_may_not_use_is_one_uniform_error_and_the_others_are_still_read(self, world):
        result = run_as(VIEWER, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A',
                        account_ids=['Team A prod', 'Team B prod (…3333)', 'No such (…1234)'], regions=['us-east-1'])

        assert [r['account_id'] for r in result['accounts']] == [TEAM_A]
        assert len(result['errors']) == 2
        assert {e['message'] for e in result['errors']} == {NOT_AVAILABLE_REASON}
        assert {e['account_id'] for e in result['errors']} == {'Team B prod (…3333)', 'No such (…1234)'}
        assert result['complete'] is False

    def test_an_ambiguous_name_is_listed_in_the_errors_and_the_rest_is_read(self, world, registry):
        register(registry, '444400001111', 'Twin', allowed_groups=['team-a'])
        register(registry, '444400004444', 'Twin', allowed_groups=['team-a'])
        for account_id in ('444400001111', '444400004444'):
            world.clients[(account_id, 'service-quotas')] = world.clients[(TEAM_A, 'service-quotas')]
            world.clients[(account_id, 'cloudwatch')] = world.clients[(TEAM_A, 'cloudwatch')]

        result = run_as(VIEWER, fleet_overview.fleet_overview, service_codes=['ec2'], account_ids=['Twin', 'Team A prod'],
                        regions=['us-east-1'], min_utilization=0)

        [error] = result['errors']
        assert error['account_id'] == 'Twin' and 'More than one account you can use fits "Twin"' in error['message']
        assert {a['account_id'] for a in result['accounts']} == {TEAM_A}


class TestAnEmptyListMeansTheSelectionOfTheRequest:
    def test_without_a_selection_an_empty_list_is_every_account_the_user_may_use(self, world):
        result = run_as(VIEWER, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[],
                        regions=['us-east-1'])

        assert {r['account_id'] for r in result['accounts']} == {'self', TEAM_A, M_PROD, M_ROOT}
        assert result['matched'] == 4

    def test_with_a_selection_an_empty_list_is_the_selection(self, world):
        ctx = actor_ctx('viewer-1', ['team-a'], selected=[M_PROD, TEAM_A])

        result = run_as(ctx, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[],
                        regions=['us-east-1'])

        assert {r['account_id'] for r in result['accounts']} == {M_PROD, TEAM_A} and result['matched'] == 2

    def test_the_same_holds_when_the_argument_is_missing(self, world):
        ctx = actor_ctx('viewer-1', ['team-a'], selected=[M_ROOT])

        result = run_as(ctx, fleet_overview.fleet_overview, service_codes=['ec2'], regions=['us-east-1'], min_utilization=0)

        assert {a['account_id'] for a in result['accounts']} == {M_ROOT}

    def test_a_list_that_the_model_gave_wins_over_the_selection(self, world):
        ctx = actor_ctx('viewer-1', ['team-a'], selected=[M_PROD])

        result = run_as(ctx, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[TEAM_A],
                        regions=['us-east-1'])

        assert {r['account_id'] for r in result['accounts']} == {TEAM_A}

    def test_a_selection_cannot_widen_what_the_user_may_use(self, world):
        ctx = actor_ctx('viewer-1', ['team-a'], selected=[TEAM_B])               # an id the user may not use

        result = run_as(ctx, compare_accounts.compare_accounts, service_code='ec2', quota_code='L-A', account_ids=[],
                        regions=['us-east-1'])

        assert result['accounts'] == [] and result['errors'][0]['message'] == NOT_AVAILABLE_REASON
        assert not [call for call in world.reads if call[0] == TEAM_B]

    def test_single_account_tools_still_mean_the_hub_when_no_account_is_given(self, world):
        ctx = actor_ctx('viewer-1', ['team-a'], selected=[M_PROD])

        result = run_as(ctx, quota_details.get_quota_details, service_code='ec2', quota_code='L-A', region='us-east-1')

        assert result['account_id'] == 'self'

    def test_the_selection_of_the_request_reaches_the_tools_through_the_agent(self, world, monkeypatch):
        models = []

        def factory(**kwargs):
            model = ScriptedModel()
            models.append(model)
            return model

        monkeypatch.setattr(core, 'BedrockModel', factory)
        config = AgentConfig(hub_account_id='111111111111', aws_region='us-east-1', model_id='global.anthropic.claude-sonnet-4-6')
        agent = core.QuotaIntelligenceAgent(config, tools=[compare_accounts.compare_accounts],
                                            accounts_provider=lambda ctx: [])
        agent.model.turns = [tool_turn('compare_accounts', {'service_code': 'ec2', 'quota_code': 'L-A', 'account_ids': [],
                                                           'regions': ['us-east-1']}), text_turn('done')]

        token = set_current_context(VIEWER)
        try:
            response = agent.invoke('compare the accounts', 'session-0001', accounts=[M_PROD, TEAM_A])
        finally:
            reset_current_context(token)

        assert response.message == 'done'
        reads = {account for account, service in world.reads if service == 'service-quotas'}
        assert reads == {M_PROD, TEAM_A}                                       # not the hub, not the other members
        assert VIEWER.selected_accounts == ()                                  # and the context of the caller was not touched

    def test_the_agent_leaves_the_context_as_it_found_it(self, world, monkeypatch):
        from context import get_current_context
        monkeypatch.setattr(core, 'BedrockModel', lambda **kwargs: ScriptedModel())
        config = AgentConfig(hub_account_id='111111111111', aws_region='us-east-1', model_id='global.anthropic.claude-sonnet-4-6')
        agent = core.QuotaIntelligenceAgent(config, tools=[], accounts_provider=lambda ctx: [])
        agent.model.turns = [text_turn('ok')]
        token = set_current_context(VIEWER)
        try:
            agent.invoke('hello', 'session-0001', accounts=[M_PROD])
            assert get_current_context() is VIEWER
        finally:
            reset_current_context(token)


class TestTheToolsSayHowToNameAnAccount:
    def properties(self, tool):
        return tool.tool_spec['inputSchema']['json']['properties']

    def test_every_account_argument_of_every_core_tool_names_the_forms_it_takes(self):
        checked = 0
        for tool in core_tools():
            for name, spec in self.properties(tool).items():
                if name not in ('account_id', 'account_ids'):
                    continue
                checked += 1
                description = spec.get('description', '')
                assert 'alias' in description and 'label' in description, (tool.tool_name, name, description)
                if name == 'account_ids' or tool.tool_name == 'request_quota_increase':
                    continue
                assert '12-digit' in description and 'self' in description, (tool.tool_name, description)
        assert checked >= 12

    def test_the_fan_out_tools_also_name_organizations_and_the_selection(self):
        for tool in (compare_accounts.compare_accounts, fleet_overview.fleet_overview):
            description = self.properties(tool)['account_ids']['description']
            assert 'organization ID (o-...)' in description and 'OU path' in description
            assert 'selected for this chat' in description


def test_the_labels_of_the_notes_are_the_only_way_the_tools_need_to_know(world, registry):
    """Prompt and tools agree: what the notes print for an account is read back to the same account."""
    directory = registry.directory_summary(VIEWER, label_limit=20)
    for alias, account_id in directory.labels:
        label = AccountLabel(alias, account_id).render()
        result = run_as(VIEWER, quota_details.get_quota_details, service_code='ec2', quota_code='L-A', account_id=label,
                        region='us-east-1')
        assert result.get('account_id') == account_id, (label, result)
