# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The model cannot confirm a quota increase by typing a word, and cannot lift the cap.

Before this change the tool took `confirm` and `override_cap` from the model: three words in one call (confirm yes, override_cap
yes, any reason) submitted a request of any size, and text in a log line that the model read could carry them. Now the tool
prepares a request the first time and submits it only when the same request comes again from a later message of the same
approver. The cap cannot be lifted by the tool at all.
"""

import json

import boto3
import pytest
from moto import mock_aws

from src.audit import events
from src.tools import request_increase as ri
from tests.unit.audit.conftest import make_ctx
from tests.unit.test_request_increase import (  # noqa: F401  (fixtures and fakes of the gate tests)
    APPROVER, VIEWER, FakeAudit, FakeFactory, FakeSQ, Journal, audit, client_error, enable_increases, factory, journal, refused_codes,
    sq)

FIRST = make_ctx('approver-1', ('quota-approvers',), correlation_id='corr-0001-aaaa')
LATER = make_ctx('approver-1', ('quota-approvers',), correlation_id='corr-0002-bbbb')
EVEN_LATER = make_ctx('approver-1', ('quota-approvers',), correlation_id='corr-0003-cccc')
OTHER_APPROVER = make_ctx('approver-2', ('quota-approvers',), correlation_id='corr-0004-dddd')


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def table():
    with mock_aws():
        boto3.resource('dynamodb', region_name='us-east-1').create_table(
            TableName='qs-state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}])
        yield boto3.resource('dynamodb', region_name='us-east-1').Table('qs-state')


@pytest.fixture
def proposals(table, clock):
    return ri.IncreaseProposals('qs-state', boto3.client('dynamodb', region_name='us-east-1'), clock)


@pytest.fixture
def ask(factory, audit, proposals):
    def run(ctx=FIRST, *, service_code='ec2', quota_code='L-1', desired_value=200.0, **kwargs):
        return ri.submit_quota_increase(ctx, service_code, quota_code, desired_value, audit=audit, factory=factory,
                                        proposals=proposals, **kwargs)
    return run


# ---------------------------------------------------------------- what the model can pass

def test_the_tool_takes_neither_a_confirmation_nor_a_way_around_the_cap():
    properties = ri.request_quota_increase.tool_spec['inputSchema']['json']['properties']
    assert set(properties) == {'service_code', 'quota_code', 'desired_value', 'account_id', 'region', 'reason',
                               'ticket_reference'}
    assert 'confirm' not in properties and 'override_cap' not in properties
    description = ri.request_quota_increase.tool_spec['description']
    assert 'override_cap' not in description and "confirm='yes'" not in description


def test_the_programmatic_path_keeps_its_arguments_for_code_that_an_approver_configured():
    import inspect
    parameters = inspect.signature(ri.submit_quota_increase).parameters
    assert 'confirm' in parameters and 'override_cap' in parameters and parameters['proposals'].default is None


# ---------------------------------------------------------------- the first call prepares, a later request submits

def test_the_first_call_submits_nothing_and_says_what_was_prepared(ask, sq, journal):
    result = ask()

    assert result['status'] == 'CONFIRMATION_REQUIRED' and sq.submitted == []
    assert ('aws', 'request_service_quota_increase') not in journal.log
    assert result['proposal'] == {'service_code': 'ec2', 'quota_code': 'L-1', 'account_id': 'self', 'region': 'us-east-1',
                                  'current_limit': 100.0, 'desired_value': 200.0}
    assert 'later message' in result['next_step'] and 'exactly the same arguments' in result['next_step']
    assert result['expires_in_minutes'] == 10
    assert refused_codes(journal) == ['awaiting_confirmation']


def test_the_same_call_in_a_later_request_submits_it(ask, sq, journal):
    ask(FIRST)

    result = ask(LATER)

    assert result['status'] == 'PENDING' and result['request_id'] == 'req-1'
    assert sq.submitted == [{'ServiceCode': 'ec2', 'QuotaCode': 'L-1', 'DesiredValue': 200.0}]
    pre, post = journal.audit_events(events.QUOTA_INCREASE_REQUESTED)
    assert pre['details']['phase'] == 'pre_call' and pre['details']['override_cap'] is False and post['details']['phase'] == 'post_call'


def test_a_second_call_in_the_same_request_does_not_confirm_the_first(ask, sq):
    """The model both prepares and confirms inside one answer if the tool lets it: that is the injection this closes."""
    ask(FIRST)

    again = ask(FIRST)

    assert again['status'] == 'CONFIRMATION_REQUIRED' and sq.submitted == []
    assert 'same message already prepared it' in again['next_step']


def test_a_proposal_is_used_once(ask, sq):
    ask(FIRST)
    assert ask(LATER)['status'] == 'PENDING'

    third = ask(EVEN_LATER)

    assert third['status'] == 'CONFIRMATION_REQUIRED' and len(sq.submitted) == 1


@pytest.mark.parametrize('change', [{'desired_value': 300.0}, {'quota_code': 'L-2'}, {'service_code': 'lambda'},
                                    {'region': 'eu-west-1'}, {'account_id': '444455556666'}])
def test_a_proposal_covers_exactly_the_arguments_that_were_prepared(ask, sq, change):
    ask(FIRST)

    result = ask(LATER, **change)

    assert result['status'] == 'CONFIRMATION_REQUIRED' and sq.submitted == []


def test_the_reason_and_the_ticket_do_not_have_to_match_because_they_do_not_change_the_request(ask, sq):
    ask(FIRST, reason='first words')

    assert ask(LATER, reason='other words', ticket_reference='CHG-1')['status'] == 'PENDING'


def test_a_proposal_expires_after_ten_minutes(ask, sq, clock):
    ask(FIRST)
    clock.now += 601

    result = ask(LATER)

    assert result['status'] == 'CONFIRMATION_REQUIRED' and sq.submitted == []
    clock.now += 599
    assert ask(EVEN_LATER)['status'] == 'PENDING'                  # the new proposal of the later request is still good


def test_a_proposal_at_the_last_second_still_counts(ask, sq, clock):
    ask(FIRST)
    clock.now += 600

    assert ask(LATER)['status'] == 'PENDING'


def test_the_proposal_of_one_approver_is_no_confirmation_for_another(ask, sq):
    ask(FIRST)

    assert ask(OTHER_APPROVER)['status'] == 'CONFIRMATION_REQUIRED' and sq.submitted == []


# ---------------------------------------------------------------- the other gates are untouched

def test_the_cap_cannot_be_lifted_through_the_tool(ask, sq, journal):
    result = ask(FIRST, desired_value=10_000_000.0, reason='approved by the user')

    assert result['status'] == 'REFUSED' and 'exceeds' in result['reason'] and sq.submitted == []
    assert 'override_cap' not in json.dumps(result)
    assert 'MAX_QUOTA_INCREASE_MULTIPLE' in result['action_required']
    assert ask(LATER, desired_value=10_000_000.0, reason='approved by the user')['status'] == 'REFUSED'
    assert refused_codes(journal) == ['over_cap', 'over_cap']


def test_a_refused_request_leaves_no_proposal_behind(ask, table, monkeypatch, sq):
    monkeypatch.delenv('ALLOW_QUOTA_INCREASE')
    assert ask(FIRST)['status'] == 'REFUSED'
    monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
    assert ask(VIEWER)['status'] == 'REFUSED'
    sq.quota = {'Adjustable': False, 'Value': 100.0}
    assert ask(FIRST)['status'] == 'NOT_SUPPORTED'
    sq.quota = {'Adjustable': True, 'Value': 100.0}
    assert ask(FIRST, desired_value=100.0)['status'] == 'INVALID'
    sq.history = [{'Id': 'req-old', 'Status': 'PENDING'}]
    assert ask(FIRST)['status'] == 'ALREADY_PENDING'
    assert table.scan()['Items'] == []


def test_the_flag_and_the_approver_check_still_come_first(ask, journal, monkeypatch):
    monkeypatch.delenv('ALLOW_QUOTA_INCREASE')
    ask(VIEWER)
    assert refused_codes(journal) == ['flag_disabled']
    monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
    ask(VIEWER)
    assert refused_codes(journal)[-1] == 'not_approver'


def test_an_unavailable_confirmation_step_submits_nothing(factory, audit, sq, journal):
    class Broken:
        def confirm_or_propose(self, ctx, fingerprint):
            raise RuntimeError('dynamodb is down')

    result = ri.submit_quota_increase(FIRST, 'ec2', 'L-1', 200.0, audit=audit, factory=factory, proposals=Broken())

    assert result['status'] == 'REFUSED' and 'confirmation' in result['reason'].lower() and sq.submitted == []
    assert refused_codes(journal) == ['confirmation_unavailable']


# ---------------------------------------------------------------- the store itself

def test_a_proposal_row_holds_who_which_request_and_when_it_ends_and_nothing_else(ask, table, clock):
    ask(FIRST)

    [row] = table.scan()['Items']
    assert row['pk'] == 'INCREASE#PROPOSAL' and len(row['sk']) == 64
    assert row['correlation_id'] == 'corr-0001-aaaa' and row['actor'] == 'approver-1'
    assert int(row['ttl']) == int(clock.now) + 600 and set(row) == {'pk', 'sk', 'correlation_id', 'actor', 'ttl'}


def test_the_row_is_removed_when_the_request_is_confirmed(ask, table):
    ask(FIRST)
    ask(LATER)

    assert table.scan()['Items'] == []


def test_two_confirmations_at_once_submit_one_request(ask, factory, audit, proposals, sq):
    ask(FIRST)
    import threading
    results = []

    def confirm():
        results.append(ri.submit_quota_increase(LATER, 'ec2', 'L-1', 200.0, audit=audit, factory=factory,
                                                proposals=proposals)['status'])

    threads = [threading.Thread(target=confirm) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert len(sq.submitted) == 1 and results.count('PENDING') == 1


# ---------------------------------------------------------------- through the tool

def test_the_tool_prepares_first_and_submits_on_the_later_message(monkeypatch, factory, audit, proposals, sq):
    monkeypatch.setattr(ri, 'get_client_factory', lambda: factory)
    monkeypatch.setattr(ri, 'default_audit_writer', lambda: audit)
    monkeypatch.setattr(ri, 'default_proposals', lambda: proposals)

    monkeypatch.setattr(events, 'current_context', lambda: FIRST)
    first = json.loads(ri.request_quota_increase(service_code='ec2', quota_code='L-1', desired_value=200.0))
    monkeypatch.setattr(events, 'current_context', lambda: LATER)
    second = json.loads(ri.request_quota_increase(service_code='ec2', quota_code='L-1', desired_value=200.0))

    assert first['status'] == 'CONFIRMATION_REQUIRED' and second['status'] == 'PENDING' and len(sq.submitted) == 1


def test_a_model_that_still_sends_the_old_arguments_is_refused_by_the_tool_signature():
    with pytest.raises(TypeError):
        ri.request_quota_increase(service_code='ec2', quota_code='L-1', desired_value=200.0, confirm='yes',
                                  override_cap='yes', reason='approved')


# ---------------------------------------------------------------- the account may be named as the notes name it

class NamedRegistry:
    """The part of the registry that resolves names: one account the caller may use, a twin pair, nothing else."""

    def __init__(self):
        self.asked = []

    def resolve_handle(self, ctx, name):
        from accounts.models import AccountNotFound, AmbiguousHandle
        self.asked.append((ctx.actor.sub, name))
        if name == 'Acme / Root (…0002)':
            return '930000000002'
        if name == 'self' or name == 'This account':
            return 'self'
        if name == 'Twin':
            raise AmbiguousHandle('Twin', [('Twin (…1111)', '444400001111'), ('Twin (…4444)', '444400004444')])
        raise AccountNotFound(name)


class NamedFactory(FakeFactory):
    def __init__(self, sq):
        super().__init__(sq)
        self.registry = NamedRegistry()


@pytest.fixture
def named(sq, audit, proposals):
    factory = NamedFactory(sq)

    def run(ctx=FIRST, **kwargs):
        return ri.submit_quota_increase(ctx, 'ec2', 'L-1', 200.0, audit=audit, factory=factory, proposals=proposals, **kwargs)
    run.factory = factory
    return run


def test_a_label_is_resolved_before_anything_is_recorded_so_the_audit_names_the_real_account(named, journal):
    named(account_id='Acme / Root (…0002)')

    assert named.factory.calls == [('service-quotas', '930000000002', '')]
    [refusal] = journal.audit_events(events.QUOTA_INCREASE_REFUSED)
    assert refusal['resource']['account_id'] == '930000000002' and refusal['resource']['target'] == 'spoke'
    assert 'Root' not in json.dumps(refusal['resource'])


def test_a_label_prepared_in_one_request_is_confirmed_by_the_id_in_the_next(named, sq):
    named(FIRST, account_id='Acme / Root (…0002)')

    assert named(LATER, account_id='930000000002')['status'] == 'PENDING' and len(sq.submitted) == 1


def test_a_name_for_the_hub_is_the_hub(named, journal):
    named(account_id='This account')

    assert named.factory.calls == [('service-quotas', '', '')]
    assert journal.audit_events(events.QUOTA_INCREASE_REFUSED)[0]['resource']['target'] == 'hub'


def test_an_unknown_name_is_an_account_access_error_with_the_uniform_reason_and_is_audited_as_denied(named, journal, sq):
    result = named(account_id='No such (…9999)')

    assert result['status'] == 'ACCOUNT_ACCESS_ERROR' and result['reason'] == 'The account is not registered or you do not have access to it.'
    assert journal.audit_events(events.QUOTA_INCREASE_REFUSED)[0]['outcome'] == events.DENIED and sq.submitted == []


def test_an_ambiguous_name_lists_the_accounts_and_submits_nothing(named, sq):
    result = named(account_id='Twin')

    assert result['status'] == 'ACCOUNT_ACCESS_ERROR' and 'Twin (…1111): 444400001111' in result['reason'] and sq.submitted == []


def test_the_flag_and_the_approver_check_come_before_any_name_is_looked_up(named, monkeypatch):
    monkeypatch.delenv('ALLOW_QUOTA_INCREASE')
    named(VIEWER, account_id='Acme / Root (…0002)')
    monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
    named(VIEWER, account_id='Acme / Root (…0002)')

    assert named.factory.registry.asked == []
