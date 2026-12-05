# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""One offline run of the whole backend: model, organizations and workloads together.

The real handler code runs end to end: lambda_handler, the route modules, the organization registry and sync, the account
registry and client factory, the workload store and snapshots, the fleet scanner, the chat path with a scripted model. Moto
answers DynamoDB (state and audit tables), SSM, STS and Organizations; Service Quotas and CloudWatch are in-memory fakes. Nothing
reaches the network.

The story, in the order a customer meets it:

  1. an approver registers an organization (the id is on the stack allow-list, the external id comes back once)
  2. the first sync only counts; the import creates the members, the verify loop turns them active
  3. the account list is paged and searchable, an organization selector resolves
  4. two workloads with different services and scopes, one only a group may see
  5. a fleet scan (the scanner entry point, synchronously) writes a snapshot for each workload
  6. the dashboards: the approver sees everything, a viewer who may use some accounts gets counts recomputed from those and
     nothing that names an account they may not use
  7. a question scoped by workload_id, with the prompt bounded at 30 accounts and the selection reported when it was cut
  8. GET /model, the probe, and a real botocore AccessDeniedException classified into the 503 body
  9. the places where the three parts meet: scan now with its request lock, the pipeline with selectors, the shared stores

Each place where the three parts meet is needed by at least one assertion below (the probe branch of the handler, the
bounded system prompt, the selectors and the workload scope in chat, scan now with its lock, the pipeline selectors, the shared
stores, the scan model error): reverting any of them makes this file fail.
"""

import json
import re

import boto3
import pytest
from botocore.exceptions import ClientError

import agent.core as core
import lambda_handler
import workloads as workload_package
from accounts.factory import ClientFactory
from accounts.organizations import get_organization_registry
from api import deps
from api import workloads as workload_routes
from fleet import scanner as fleet_scanner
from tests.fakes.model import ScriptedModel, text_turn, tool_turn
from tests.integration.test_routes_offline import (ALICE, ANSWER, BOB, FakeCloudWatch, FakeServiceQuotas, LambdaContext,
                                                   assert_standard_headers, world)  # noqa: F401,F811  (world is a fixture)
from tests.unit.accounts.conftest import FakeOrganization, org_body

# Production, Development, Payments (inside Production), Deep (inside Payments) and directly under the root.
ORG_COUNTS = (10, 8, 6, 4, 2)
MEMBERS = sum(ORG_COUNTS)          # the management account is the hub's real id and is never imported
ACCOUNT_ID_RE = re.compile(r'(?<!\d)\d{12}(?!\d)')


class StoryQuotas(FakeServiceQuotas):
    """ec2 as in the route tests, plus lambda with one quota."""

    @staticmethod
    def _quotas(service):
        if service == 'lambda':
            return [{'QuotaCode': 'L-CONC', 'QuotaName': 'Concurrent executions', 'Value': 1000.0, 'Adjustable': True,
                     'GlobalQuota': False, 'Unit': 'None',
                     'UsageMetric': {'MetricNamespace': 'AWS/Usage', 'MetricName': 'ResourceCount',
                                     'MetricDimensions': {'Resource': 'concurrent'},
                                     'MetricStatisticRecommendation': 'Maximum'}}]
        return FakeServiceQuotas._quotas(service)


class StoryCloudWatch(FakeCloudWatch):
    VALUES = {'vCPU': 95.0, 'EIP': 20.0, 'concurrent': 650.0}      # ec2 vCPU at 95 percent, lambda at 65 percent


class ScanContext:
    """The scheduled scan runs with the Lambda's 15 minutes."""
    aws_request_id = 'req-scan-0001'

    @staticmethod
    def get_remaining_time_in_millis():
        return 900_000


class Story:
    """The run, step by step. A test asks for the steps it needs through the fixtures below."""

    def __init__(self, world, organization):
        self.world, self.organization = world, organization
        self.external_id = ''
        self.web = self.payments = self.hidden = ''
        self.scan_result = None

    # -- the people ---------------------------------------------------------------------------------------------------

    @property
    def team_a_accounts(self):
        """What BOB (group team-a) may use: everything but the Payments OU and the OU below it."""
        o = self.organization
        return set(o.under(o.prod) + o.under(o.dev) + o.under(o.root_id))

    @property
    def payments_accounts(self):
        o = self.organization
        return set(o.under(o.payments) + o.under(o.deep))

    def call(self, method, path, user=ALICE, body=None, query=None):
        return self.world.call(method, path, user, body, query)

    # -- the steps ------------------------------------------------------------------------------------------------------

    def register(self):
        o = self.organization
        status, headers, body, _ = self.call('PUT', f'/organizations/{o.org_id}', body=org_body(
            o, include_ou_ids=['*'], default_allowed_groups=['team-a'],
            rules=[{'ou_id': o.payments, 'allowed_groups': ['payments']}]))
        assert status == 200 and body['created'] is True, body
        self.external_id = body['external_id']
        return body

    def import_members(self):
        o = self.organization
        status, _, dry, _ = self.call('POST', f'/organizations/{o.org_id}/sync', body={'verify': False})
        assert status == 200 and dry['organization']['sync']['dry_run'] is True, dry
        status, _, done, _ = self.call('POST', f'/organizations/{o.org_id}/sync', body={'import': True, 'verify': True})
        assert status == 200 and done['status'] == 'ok', done
        return dry, done

    def create_workloads(self):
        o = self.organization
        for attribute, body in (
            ('web', {'name': 'Web tier', 'description': 'EC2 of every member', 'services': ['ec2'], 'accounts': [o.org_id]}),
            ('payments', {'name': 'Payments data', 'services': ['lambda'], 'accounts': [f'{o.org_id}/{o.payments}'],
                          'watch_threshold_pct': 60}),
            ('hidden', {'name': 'Payments private', 'services': ['ec2'], 'accounts': [f'{o.org_id}/{o.payments}'],
                        'allowed_groups': ['payments']}),
        ):
            status, _, answer, _ = self.call('POST', '/workloads', body=body)
            assert status == 201, answer
            setattr(self, attribute, answer['workload']['workload_id'])

    def scan(self, **event):
        self.scan_result = fleet_scanner.handler(
            {'source': 'multi-account-quota-agent.schedule', 'correlation_id': 'e2e-scan-0001', **event}, ScanContext())
        return self.scan_result


@pytest.fixture
def story(world, monkeypatch):
    monkeypatch.setenv('FLEET_SCAN_SCHEDULE', 'rate(3 hours)')
    organization = FakeOrganization(boto3.client('organizations', region_name='us-east-1'), counts=ORG_COUNTS)
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', organization.org_id)          # the stack parameter AllowedOrganizationIds
    world_build = ClientFactory._build

    def build(service, region, credentials=None):
        if service == 'service-quotas':
            return StoryQuotas()
        if service == 'cloudwatch':
            return StoryCloudWatch()
        return world_build(service, region, credentials)

    monkeypatch.setattr(ClientFactory, '_build', staticmethod(build))
    # The check of a registration waits for the discovery account on a worker thread for up to 12 seconds, a real clock. The
    # story is about what the registration answers, not about that limit (tests/unit/accounts/test_organizations.py runs the
    # timed-out case with its own short limit), so a loaded machine must not be able to turn the answer into ok: false.
    monkeypatch.setattr(get_organization_registry(), '_verify_deadline', 600.0)
    return Story(world, organization)


@pytest.fixture
def imported(story):
    story.register()
    story.import_members()
    return story


@pytest.fixture
def scanned(imported):
    imported.create_workloads()
    imported.scan()
    return imported


def chat_prompt(world):
    """The system prompt of the chat agent's latest model call (the scan summary model saw another prompt earlier)."""
    prompts = [json.dumps(call['system_prompt_content'] or call['system_prompt']) for call in world.all_model_calls()]
    chat = [text for text in prompts if 'Multi-Account Quota Agent' in text]
    assert chat, 'the chat agent never called its model'
    return chat[-1]


def deployment_notes(prompt):
    return prompt[prompt.index('## About this deployment'):]


def every_text(story, user, extra=()):
    """What this user receives from the read routes, concatenated."""
    o = story.organization
    texts = []
    for method, path, body, query in [
        ('GET', '/accounts', None, {'limit': '200'}), ('GET', '/accounts/summary', None, None),
        ('GET', '/accounts', None, {'q': 'member', 'limit': '200'}), ('GET', '/organizations', None, None),
        ('GET', f'/organizations/{o.org_id}', None, None), ('GET', f'/organizations/{o.org_id}/ous', None, None),
        ('POST', '/accounts/resolve', {'selectors': [o.org_id], 'limit': 1000}, None), ('GET', '/workloads', None, None),
        ('GET', f'/workloads/{story.web}/dashboard', None, None),
        ('GET', f'/workloads/{story.payments}/dashboard', None, None), *extra,
    ]:
        texts.append(story.call(method, path, user, body, query)[3])
    return '\n'.join(texts)


# ============================================================================================ 1 and 2: the organization

def test_an_approver_registers_an_organization_and_the_external_id_comes_back_once(story):
    body = story.register()

    assert re.fullmatch(r'[0-9a-f]{32}', story.external_id)
    assert body['verify']['ok'] is True, body['verify']                       # error_code tells timed_out from the rest
    assert body['organization']['sync']['status'] == 'never'
    stored = story.world.ssm.get_parameter(
        Name=f'/multi-account-quota-agent/itest/accounts/{story.organization.org_id}/external-id', WithDecryption=True)['Parameter']
    assert stored['Value'] == story.external_id and stored['Type'] == 'SecureString'
    for table in (story.world.state_table, story.world.audit_table):
        assert story.external_id not in json.dumps(table.scan()['Items'], default=str)
    again = story.call('GET', f'/organizations/{story.organization.org_id}')[3]
    assert story.external_id not in again


def test_an_organization_that_the_stack_does_not_list_is_refused_and_a_viewer_learns_nothing(story, monkeypatch):
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', 'o-someoneelse1')
    status, _, body, _ = story.call('PUT', f'/organizations/{story.organization.org_id}', body=org_body(story.organization))
    assert status == 403 and body['error'] == 'organization_not_allowed'

    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', story.organization.org_id)
    story.register()
    assert story.call('GET', '/organizations', BOB)[2]['organizations'] == []
    known = story.call('GET', f'/organizations/{story.organization.org_id}', BOB)
    unknown = story.call('GET', '/organizations/o-neverheard1', BOB)
    assert known[0] == unknown[0] == 404
    assert {k: v for k, v in known[2].items() if k != 'correlation_id'} == {k: v for k, v in unknown[2].items() if k != 'correlation_id'}
    for method, suffix in (('PUT', ''), ('DELETE', ''), ('POST', '/sync'), ('POST', '/verify')):
        denied = story.call(method, f'/organizations/{story.organization.org_id}{suffix}', BOB, {} if method != 'DELETE' else None)
        assert denied[0] == 403, (method, suffix)
    assert any(e['details'].get('attempted', '').startswith('organizations.') for e in story.world.audit_items('auth.denied'))


def test_the_first_sync_only_counts_then_the_import_creates_members_and_the_verify_loop_activates_them(story):
    story.register()
    dry, done = story.import_members()

    assert dry['organization']['counts']['imported'] == 0 and dry['organization']['counts']['in_scope'] == MEMBERS
    counts = done['organization']['counts']
    assert counts['imported'] == MEMBERS and counts['active'] == MEMBERS and counts['pending_role'] == 0
    page = story.call('GET', '/accounts', query={'limit': '200'})[2]
    assert page['total'] == MEMBERS + 1 and {a['status'] for a in page['accounts']} == {'active'}


def test_neither_the_import_nor_the_scan_writes_an_assume_role_audit_event_per_account_but_a_person_does(scanned):
    audit = scanned.world
    assert audit.audit_items('account.assume_role') == []                       # system:org-sync and system:fleet-scan are quiet
    member = sorted(scanned.team_a_accounts)[0]
    assert scanned.call('POST', f'/accounts/{member}/verify')[0] == 200
    [event] = audit.audit_items('account.assume_role')
    assert event['resource']['account_id'] == member and event['actor_sub'] == 'sub-alice'


# ============================================================================================ 3: listing and selectors

def test_the_account_list_is_paged_and_searchable_and_an_organization_selector_resolves(imported):
    first = imported.call('GET', '/accounts', query={'limit': '7'})[2]
    assert first['total'] == MEMBERS + 1 and len(first['accounts']) == 7 and first['next_token']
    seen = [a['account_id'] for a in first['accounts']]
    token = first['next_token']
    while token:
        page = imported.call('GET', '/accounts', query={'limit': '7', 'next_token': token})[2]
        seen += [a['account_id'] for a in page['accounts']]
        token = page.get('next_token')
    assert len(seen) == len(set(seen)) == MEMBERS + 1 and seen[0] == 'self'

    found = imported.call('GET', '/accounts', query={'q': 'member 07'})[2]
    assert [a['alias'] for a in found['accounts']] == ['member 07'] and found['total'] == 1

    org = imported.organization
    resolved = imported.call('POST', '/accounts/resolve', body={'selectors': [org.org_id], 'limit': 1000})[2]
    assert resolved['matched'] == MEMBERS and set(resolved['account_ids']) == set(org.accounts) and resolved['truncated'] is False
    ou = imported.call('POST', '/accounts/resolve', body={'selectors': [f'{org.org_id}/{org.payments}']})[2]
    assert set(ou['account_ids']) == imported.payments_accounts                 # descendants of the OU are included


# ============================================================================================ 4 to 6: workloads and scan

def test_two_workloads_with_different_services_are_scanned_once_and_each_gets_its_own_snapshot(scanned):
    result = scanned.scan_result
    assert result['errors'] == 0 and result['truncated'] is False and result['targets_planned'] == MEMBERS + 1
    assert result['snapshots_written'] >= 3 and result['snapshots_failed'] == 0
    assert result['model_called'] is True and result['model_error'] is None               # ec2 at 95 percent is a finding

    web = scanned.call('GET', f'/workloads/{scanned.web}/dashboard')[2]['snapshot']
    data = scanned.call('GET', f'/workloads/{scanned.payments}/dashboard')[2]['snapshot']
    assert web['counts']['critical'] == MEMBERS and web['health'] == 'CRITICAL' and web['counts']['measured'] > 0
    assert data['counts']['critical'] == 0 and data['counts']['watch'] == len(scanned.payments_accounts) and data['health'] == 'HEALTHY'
    assert {row['service'] for row in web['rows']} == {'ec2'} and {row['service'] for row in data['rows']} == {'lambda'}
    assert {e['account_id'] for e in data['by_account']} == scanned.payments_accounts


def test_the_all_accounts_workload_exists_and_has_a_snapshot_without_anyone_creating_it(scanned):
    listed = scanned.call('GET', '/workloads')[2]
    assert [w['workload_id'] for w in listed['workloads']][0] == 'all' and listed['scan']['interval_seconds'] == 10800
    assert scanned.call('GET', '/workloads/all/dashboard')[2]['snapshot']['scan_id'] == 'e2e-scan-0001'


def test_a_viewer_gets_counts_from_the_accounts_they_may_use_and_never_another_id_or_alias(scanned):
    approver = scanned.call('GET', f'/workloads/{scanned.web}/dashboard', ALICE)[2]
    viewer = scanned.call('GET', f'/workloads/{scanned.web}/dashboard', BOB)[2]

    assert approver['view'] == {'full': True, 'accounts_visible': MEMBERS}
    assert approver['snapshot']['counts']['critical'] == MEMBERS
    allowed = scanned.team_a_accounts
    assert viewer['view'] == {'full': False, 'accounts_visible': len(allowed)}
    assert viewer['snapshot']['counts']['critical'] == len(allowed)                       # recomputed, not 30
    assert {e['account_id'] for e in viewer['snapshot']['by_account']} == allowed
    assert viewer['snapshot']['by_service'] is None and viewer['trend'] is None and viewer['snapshot']['cost'] is None

    hidden_ids = scanned.payments_accounts
    hidden_aliases = {f'member {n:02d}' for n, account in enumerate(scanned.organization.accounts)
                      if account in hidden_ids}
    text = every_text(scanned, BOB)
    assert not any(account in text for account in hidden_ids), 'an inaccessible account id reached the viewer'
    assert not any(alias in text for alias in hidden_aliases), 'an inaccessible account alias reached the viewer'
    assert str(MEMBERS) not in re.findall(r'"(?:accounts_visible|total|matched)": (\d+)', text)
    assert 'Payments' not in text and 'Deep' not in text, 'the name of an organizational unit the viewer has no account in'
    summary = scanned.call('GET', '/accounts/summary', BOB)[2]
    [organization] = summary['organizations']
    assert summary['total'] == len(allowed) + 1 and organization['accounts'] == len(allowed)
    assert {(ou['name'], ou['accounts']) for ou in organization['ous']} == {
        ('Production', len(scanned.organization.under(scanned.organization.prod))), ('Development', len(scanned.organization.under(scanned.organization.dev)))}


def test_a_workload_the_viewer_may_not_see_is_indistinguishable_from_one_that_does_not_exist(scanned):
    hidden = scanned.call('GET', f'/workloads/{scanned.hidden}/dashboard', BOB)
    unknown = scanned.call('GET', '/workloads/nothing-0000/dashboard', BOB)
    assert hidden[0] == unknown[0] == 404
    assert {k: v for k, v in hidden[2].items() if k != 'correlation_id'} == {k: v for k, v in unknown[2].items() if k != 'correlation_id'}
    assert scanned.hidden not in scanned.call('GET', '/workloads', BOB)[3]
    assert scanned.hidden in scanned.call('GET', '/workloads', ALICE)[3]
    assert scanned.call('POST', '/workloads', BOB, {'name': 'x', 'services': ['ec2'], 'accounts': ['self']})[0] == 403
    assert len(scanned.world.audit_items('workloads.created')) == 3
    assert any(e['details'].get('attempted') == 'workloads.create' for e in scanned.world.audit_items('auth.denied'))


# ============================================================================================ 7: chat scoped by a workload

def test_a_question_scoped_by_workload_id_carries_the_workload_into_the_prompt_the_audit_and_the_answer(scanned):
    status, headers, body, _ = scanned.call('POST', '/query', BOB, {'message': 'How is the web tier doing?',
                                                                    'workload_id': scanned.web})
    assert status == 200 and body['response'] == ANSWER
    assert body['usage']['model_id'] == 'global.anthropic.claude-sonnet-4-6' and body['usage']['cost_basis'] == 'list_price'
    assert isinstance(body['usage']['cost_usd_estimate'], float) and 'selection' not in body

    notes = deployment_notes(chat_prompt(scanned.world))
    assert 'The user is working on the workload \\"Web tier\\"' in notes and 'services ec2' in notes
    assert f'id {scanned.web}' in notes and '20 accounts in scope' in notes              # the 20 accounts of BOB, not 30
    assert len(notes) < 3200
    assert not ACCOUNT_ID_RE.findall(notes), 'an account id is listed in the prompt'
    org = scanned.organization
    assert f'Acme / {org.prod}' in notes and f'Acme / {org.dev}' in notes and 'Acme / Root' in notes   # where a member sits: the id of its OU
    assert 'Production' not in notes and 'Development' not in notes and 'Payments' not in notes     # no name of an OU or of an account

    [event] = [e for e in scanned.world.audit_items('chat.query') if e['outcome'] == 'success']
    assert event['details']['workload_id'] == scanned.web
    assert set(event['details']['accounts']) == scanned.team_a_accounts                    # the workload's accounts BOB may use


def test_the_prompt_of_a_large_fleet_is_a_summary_with_counts_and_no_account_id(scanned):
    status, _, _, _ = scanned.call('POST', '/query', ALICE, {'message': 'How is the web tier doing?', 'workload_id': scanned.web})
    notes = deployment_notes(chat_prompt(scanned.world))

    assert status == 200 and len(notes) < 3200
    assert 'organization Acme' in notes and f'{MEMBERS} accounts in 2 organizational units' in notes
    assert not ACCOUNT_ID_RE.findall(notes) and f'{MEMBERS} accounts in scope' in notes
    [event] = [e for e in scanned.world.audit_items('chat.query') if e['outcome'] == 'success']
    assert event['details']['workload_id'] == scanned.web and event['details']['accounts'] == []      # more than 25: none listed


def test_a_hidden_workload_and_a_workload_without_the_named_accounts_are_refused(scanned):
    hidden = scanned.call('POST', '/query', BOB, {'message': 'hello there', 'workload_id': scanned.hidden})
    unknown = scanned.call('POST', '/query', BOB, {'message': 'hello there', 'workload_id': 'nothing-0000'})
    assert hidden[0] == unknown[0] == 404 and hidden[2]['error'] == unknown[2]['error'] == 'workload_not_found'
    outside = sorted(scanned.team_a_accounts)[0]
    refused = scanned.call('POST', '/query', ALICE, {'message': 'hello there', 'workload_id': scanned.payments,
                                                     'accounts': [outside]})
    assert refused[0] == 400 and 'None of the selected accounts are part of this workload' in refused[2]['message']
    assert scanned.call('POST', '/query', ALICE, {'message': 'hello there', 'workload_id': 'Bad Id!'})[0] == 400


def test_a_selection_larger_than_the_interactive_cap_is_cut_and_says_so(scanned):
    org = scanned.organization
    status, _, body, _ = scanned.call('POST', '/query', ALICE, {'message': 'check the whole organization', 'accounts': [org.org_id]})
    assert status == 200 and body['selection'] == {'matched': MEMBERS, 'used': 25, 'truncated': True}
    [event] = [e for e in scanned.world.audit_items('chat.query') if e['outcome'] == 'success']
    assert event['details']['selectors'] == [org.org_id] and event['details']['matched'] == MEMBERS and len(event['details']['accounts']) == 25
    prompt = chat_prompt(scanned.world)
    assert f"The user's selection matches {MEMBERS} accounts; this analysis uses the first 25." in prompt

    one_ou = scanned.call('POST', '/query', ALICE, {'message': 'check the payments unit',
                                                    'accounts': [f'{org.org_id}/{org.payments}']})
    assert one_ou[0] == 200 and 'selection' not in one_ou[2]


def test_the_pipeline_takes_selectors_too_and_reports_a_cut_selection(scanned):
    org = scanned.organization
    status, _, body, _ = scanned.call('POST', '/pipeline', ALICE, {'services': ['ec2'], 'threshold_pct': 90, 'accounts': [org.org_id]})
    assert status == 200, body
    assert body['selection'] == {'matched': MEMBERS, 'used': 25, 'truncated': True}
    assert len(body['config']['accounts']) == 25 and all(re.fullmatch(r'\d{12}', a) for a in body['config']['accounts'])
    refused = scanned.call('POST', '/pipeline', ALICE, {'accounts': ['o-neverheard1']})
    assert refused[0] == 404 and refused[2]['error'] == 'account_not_found'


# ============================================================================================ 8: the model

def test_get_model_reports_the_configured_ids_prices_and_capabilities_without_calling_bedrock(story, monkeypatch):
    status, headers, body, _ = story.call('GET', '/model', BOB)
    assert status == 200 and body['chat']['model_id'] == 'global.anthropic.claude-sonnet-4-6'
    assert (body['chat']['kind'], body['chat']['routing'], body['chat']['family']) == ('profile', 'global', 'claude')
    assert body['chat']['price'] == {'input_usd_per_million': 3.0, 'output_usd_per_million': 15.0} and body['chat']['price_status'] == 'set'
    assert body['scan']['same_as_chat'] is True
    assert story.world.model_calls() == 0                                                  # not a single model call

    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'eu.anthropic.claude-haiku-4-5-20251001-v1:0')
    scan = story.call('GET', '/model', BOB)[2]['scan']
    assert scan['same_as_chat'] is False and scan['model_id'] == 'eu.anthropic.claude-haiku-4-5-20251001-v1:0'
    assert scan['price_status'] == 'not_set'                                               # only the chat model has a price

    monkeypatch.delenv('MODEL_ID')
    invalid = story.call('GET', '/model', BOB)
    assert invalid[0] == 200 and invalid[2]['chat'] == {**invalid[2]['chat'], 'status': 'invalid', 'reason': 'not_configured'}


def test_the_probe_is_routed_by_the_handler_and_by_the_scanner_entry_point(story, monkeypatch):
    from agent import model_probe
    turns = lambda: ScriptedModel(turns=[tool_turn('echo', {'text': 'ok'}, tool_use_id='probe-1'), text_turn('done')])  # noqa: E731
    monkeypatch.setattr(model_probe, 'BedrockModel', lambda **kwargs: turns())

    answer = lambda_handler.handler({'multi_account_quota_agent_action': 'model_probe', 'model': 'chat'}, LambdaContext())
    assert answer['ok'] is True and answer['role'] == 'chat' and answer['tool_call'] is True
    assert answer['model_id'] == 'global.anthropic.claude-sonnet-4-6' and 'statusCode' not in answer

    scan_side = fleet_scanner.handler({'multi_account_quota_agent_action': 'model_probe'}, ScanContext())
    assert scan_side['ok'] is True and scan_side['role'] == 'scan'
    assert [e['outcome'] for e in story.world.audit_items('model.probe')] == ['success', 'success']

    api_event = {'httpMethod': 'GET', 'path': '/health', 'headers': {}, 'requestContext': {'authorizer': {'claims': {}}},
                 'multi_account_quota_agent_action': 'model_probe'}
    assert lambda_handler.handler(api_event, LambdaContext())['statusCode'] == 200        # an API call is never a probe


def test_a_real_access_denied_from_bedrock_is_a_503_model_unavailable_that_names_the_model_and_the_cause(story, monkeypatch, capsys):
    denied = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'You are not authorized to invoke arn:aws:bedrock:us-east-1:999999999999:x'},
                          'ResponseMetadata': {'HTTPStatusCode': 403}}, 'ConverseStream')
    deps.clear_caches()
    monkeypatch.setattr(core, 'BedrockModel', lambda **kwargs: ScriptedModel(failure=denied))

    status, headers, body, text = story.call('POST', '/query', BOB, {'message': 'hello there'})

    assert status == 503 and body['error'] == 'model_unavailable' and body['reason'] == 'access_denied'
    assert body['model_id'] == 'global.anthropic.claude-sonnet-4-6' and 'global.anthropic.claude-sonnet-4-6' in body['message']
    assert '999999999999' not in text and 'arn:aws' not in text                              # never the raw Bedrock text
    assert_standard_headers(headers, body)
    [event] = [e for e in story.world.audit_items('chat.query') if e['outcome'] == 'error']
    assert event['error'] == 'model_config:access_denied' and event['details']['bedrock_error_code'] == 'AccessDeniedException'
    assert '"ModelConfigError": 1' in capsys.readouterr().out                                # the input of ModelConfigErrorAlarm


def test_a_throttle_and_an_input_that_is_too_long_are_not_configuration_problems(story, monkeypatch, capsys):
    for code, message, status, error in (
        ('ThrottlingException', 'Too many requests', 429, 'model_throttled'),
        ('ValidationException', 'Input is too long for requested model', 400, 'input_too_long'),
    ):
        deps.clear_caches()
        failure = ClientError({'Error': {'Code': code, 'Message': message}}, 'ConverseStream')
        monkeypatch.setattr(core, 'BedrockModel', lambda failure=failure, **kwargs: ScriptedModel(failure=failure))
        answer = story.call('POST', '/query', BOB, {'message': 'hello there'})
        assert answer[0] == status and answer[2]['error'] == error, (code, answer[2])
    assert '"ModelConfigError"' not in capsys.readouterr().out                                # neither pages the alarm


def test_an_unusable_scan_model_keeps_the_plain_summary_reports_the_reason_and_gives_the_slot_back(imported, monkeypatch):
    imported.create_workloads()
    monkeypatch.delenv('MODEL_ID')
    monkeypatch.delenv('PROACTIVE_MODEL_ID', raising=False)
    result = imported.scan(correlation_id='e2e-scan-0002')

    assert result['new_findings'] > 0 and result['model_called'] is False
    assert result['model_error'] == {'reason': 'not_configured', 'bedrock_error_code': ''}
    assert result['model_note'] == 'model call failed (not_configured); plain summary sent'
    [event] = [e for e in imported.world.audit_items('fleet.scan_completed')]
    assert event['details']['model_error'] == result['model_error']
    counts = [i for i in imported.world.state_table.scan()['Items'] if i['pk'].startswith('FLEETSCAN#DAY#')]
    assert all(int(i['count']) == 0 for i in counts), counts                                   # the slot went back


def test_a_denied_scan_model_is_classified_from_a_real_client_error(imported, monkeypatch):
    imported.create_workloads()
    denied = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'no'}}, 'Converse')
    monkeypatch.setattr('strands.models.BedrockModel', lambda **kwargs: ScriptedModel(failure=denied))
    result = imported.scan(correlation_id='e2e-scan-0003')
    assert result['model_error'] == {'reason': 'access_denied', 'bedrock_error_code': 'AccessDeniedException'}


# ============================================================================================ 9: scan now and the shared stores

class RecordingLambda:
    def __init__(self):
        self.invocations = []

    def invoke(self, **kwargs):
        self.invocations.append(kwargs)


def test_scan_now_for_one_workload_has_a_request_lock_and_an_unknown_id_starts_nothing(scanned, monkeypatch):
    lambda_client = RecordingLambda()
    monkeypatch.setenv('FLEET_SCANNER_FUNCTION', 'qs-fleet-scanner')
    monkeypatch.setattr('api.admin.boto3.client', lambda service: lambda_client)

    status, headers, body, _ = scanned.call('POST', '/fleet/scan', ALICE, {'workload_id': scanned.web})
    assert status == 202 and body['workload_id'] == scanned.web and body['mode'] == 'async'
    payload = json.loads(lambda_client.invocations[0]['Payload'])
    assert payload['workload_id'] == scanned.web and payload['correlation_id'] == headers['X-Correlation-Id']
    [event] = [e for e in scanned.world.audit_items('fleet.scan_requested')]
    assert event['details'] == {'mode': 'async', 'workload_id': scanned.web}

    again = scanned.call('POST', '/fleet/scan', ALICE, {'workload_id': scanned.web})
    assert again[0] == 409 and again[2]['error'] == 'scan_already_requested' and len(lambda_client.invocations) == 1
    other = scanned.call('POST', '/fleet/scan', ALICE, {'workload_id': scanned.payments})
    assert other[0] == 202 and len(lambda_client.invocations) == 2                          # another target is free
    full = scanned.call('POST', '/fleet/scan', ALICE, {})
    assert full[0] == 202 and full[2]['workload_id'] is None

    unknown = scanned.call('POST', '/fleet/scan', ALICE, {'workload_id': 'nothing-0000'})
    assert unknown[0] == 404 and unknown[2]['error'] == 'workload_not_found'
    assert scanned.call('POST', '/fleet/scan', ALICE, {'workload_id': 'Bad Id!'})[2]['error'] == 'invalid_request'
    assert scanned.call('POST', '/fleet/scan', BOB, {'workload_id': scanned.web})[0] == 403
    assert len(lambda_client.invocations) == 3                                                # nothing refused started a scan


def test_a_scoped_scan_writes_one_snapshot_and_leaves_the_cursor_alone(scanned):
    cursor_before = workload_package.workload_store().scan_state()
    result = scanned.scan(workload_id=scanned.payments, correlation_id='e2e-scan-0004')
    assert result['snapshots_written'] == 1 and result['workloads'][0]['id'] == scanned.payments
    assert workload_package.workload_store().scan_state() == cursor_before
    assert scanned.call('GET', f'/workloads/{scanned.payments}/dashboard')[2]['snapshot']['scan_id'] == 'e2e-scan-0004'
    assert scanned.call('GET', f'/workloads/{scanned.web}/dashboard')[2]['snapshot']['scan_id'] == 'e2e-scan-0001'


def test_pending_and_disabled_members_are_not_scanned_and_are_counted(story):
    story.register()
    story.call('POST', f'/organizations/{story.organization.org_id}/sync', body={'verify': False})
    story.call('POST', f'/organizations/{story.organization.org_id}/sync', body={'import': True, 'verify': False})   # all pending
    story.create_workloads()

    result = story.scan(correlation_id='e2e-scan-0005')

    assert result['targets_planned'] == 1                                                   # only the hub: nobody is verified yet
    web = story.call('GET', f'/workloads/{story.web}/dashboard')[2]
    assert web['snapshot']['coverage']['targets_pending_role'] == MEMBERS
    assert not any(call[0] == 'service-quotas' and call[2] for call in story.world.builds), 'a pending member was assumed'
    # no member is usable yet: an organization selector has nothing to expand to (one uniform answer), "*" is still the hub
    by_organization = story.call('POST', '/accounts/resolve', body={'selectors': [story.organization.org_id]})
    assert by_organization[0] == 404 and by_organization[2]['error'] == 'account_not_found'
    everything = story.call('POST', '/accounts/resolve', body={'selectors': ['*']})
    assert everything[0] == 200 and everything[2]['account_ids'] == ['self']
    explicit = sorted(story.organization.accounts)[0]                       # an explicit id passes through, whatever its status
    assert story.call('POST', '/accounts/resolve', body={'selectors': [explicit]})[2]['account_ids'] == [explicit]


def test_members_of_an_organization_that_was_removed_are_disabled_and_neither_scanned_nor_expanded(imported):
    status, _, body, _ = imported.call('DELETE', f'/organizations/{imported.organization.org_id}')
    assert status == 200 and body['members_affected'] == MEMBERS and body['members'] == 'disable'
    imported.create_workloads()

    result = imported.scan(correlation_id='e2e-scan-0006')

    assert result['targets_planned'] == 1
    statuses = {a['status'] for a in imported.call('GET', '/accounts', query={'limit': '200'})[2]['accounts'][1:]}
    assert statuses == {'disabled'}
    assert imported.call('POST', '/accounts/resolve', body={'selectors': ['*']})[2]['account_ids'] == ['self']
    assert imported.call('GET', '/workloads/all/dashboard')[2]['snapshot']['counts']['critical'] == 1              # the hub only
    web = imported.call('GET', f'/workloads/{imported.web}/dashboard')[2]['snapshot']
    assert web['counts']['critical'] == 0 and web['coverage']['entries_unmatched'] == 1                        # a note, not an error


def test_the_stores_and_the_route_modules_are_one_set_of_objects(story):
    assert deps.workload_store() is workload_package.workload_store()
    assert deps.snapshot_store() is workload_package.snapshot_store()
    assert workload_routes is not workload_package and workload_routes.__name__ == 'api.workloads'
    first = deps.workload_store()
    deps.clear_caches()
    assert deps.workload_store() is not first


def test_no_environment_name_waits_for_a_reader_any_more():
    from tests.unit.test_settings_inventory import PENDING_ENV
    assert not PENDING_ENV
