# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for request_quota_increase: every gate in its documented order, the approver group check,
audit-before-call with fail-closed behaviour, and the account targeting rules.
"""

import inspect
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from src.audit import events
from src.audit.writer import AuditUnavailable, AuditWriter
from src.tools import request_increase as ri
from tests.unit.audit.conftest import make_ctx

APPROVER = make_ctx('approver-1', groups=('quota-approvers',))
VIEWER = make_ctx('viewer-1', groups=('quota-viewers',))
SPOKE = '444455556666'


class Journal:
    """Records AWS calls and audit events in one list so the order between them can be asserted."""

    def __init__(self):
        self.log = []

    def aws(self, name):
        self.log.append(('aws', name))

    def audit_events(self, action=None):
        return [e for kind, e in self.log if kind == 'audit' and (action is None or e['action'] == action)]


class FakeAudit:
    def __init__(self, journal, fail_closed_error=None):
        self.journal = journal
        self.fail_closed_error = fail_closed_error

    def record(self, ctx, action, *, outcome, resource=None, details=None, fail_closed=None, error=None, **_):
        if fail_closed and self.fail_closed_error:
            raise self.fail_closed_error
        self.journal.log.append(('audit', {'action': action, 'outcome': outcome, 'resource': resource or {},
                                          'details': details or {}, 'actor': ctx.actor.sub, 'fail_closed': fail_closed,
                                          'error': error}))
        return 'event-id'


def client_error(code, message='boom'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, 'Op')


class FakeSQ:
    def __init__(self, journal, quota=None, history=None):
        self.journal = journal
        self.quota = quota if quota is not None else {'Adjustable': True, 'Value': 100.0}
        self.history = history if history is not None else []
        self.submit_error = None
        self.history_error = None
        self.lookup_error = None
        self.submitted = []

    def get_service_quota(self, **kwargs):
        self.journal.aws('get_service_quota')
        if self.lookup_error:
            raise self.lookup_error
        return {'Quota': self.quota}

    def list_requested_service_quota_change_history_by_quota(self, **kwargs):
        self.journal.aws('list_history')
        if self.history_error:
            raise self.history_error
        return {'RequestedQuotas': self.history}

    def request_service_quota_increase(self, **kwargs):
        self.journal.aws('request_service_quota_increase')
        if self.submit_error:
            raise self.submit_error
        self.submitted.append(kwargs)
        return {'RequestedQuota': {'Id': 'req-1', 'Status': 'PENDING'}}


class FakeFactory:
    def __init__(self, sq, error=None):
        self.sq = sq
        self.error = error
        self.calls = []

    def client(self, service, *, account_id='', region=''):
        self.calls.append((service, account_id, region))
        if self.error:
            raise self.error
        return self.sq


@pytest.fixture(autouse=True)
def enable_increases(monkeypatch):
    monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
    monkeypatch.delenv('MAX_QUOTA_INCREASE_MULTIPLE', raising=False)
    monkeypatch.delenv('INCREASE_APPROVER_GROUP', raising=False)
    monkeypatch.delenv('HUB_ACCOUNT_ID', raising=False)


@pytest.fixture
def journal():
    return Journal()


@pytest.fixture
def sq(journal):
    return FakeSQ(journal)


@pytest.fixture
def factory(sq):
    return FakeFactory(sq)


@pytest.fixture
def audit(journal):
    return FakeAudit(journal)


@pytest.fixture
def submit(factory, audit):
    def run(ctx=APPROVER, *, service_code='ec2', quota_code='L-1', desired_value=200.0, **kwargs):
        kwargs.setdefault('confirm', 'yes')
        return ri.submit_quota_increase(ctx, service_code, quota_code, desired_value, audit=audit, factory=factory, **kwargs)
    return run


def refused_codes(journal):
    return [e['details']['reason_code'] for e in journal.audit_events(events.QUOTA_INCREASE_REFUSED)]


class TestGateOrder:
    def test_flag_disabled_is_checked_first(self, submit, journal, monkeypatch):
        monkeypatch.delenv('ALLOW_QUOTA_INCREASE')
        result = submit(VIEWER, confirm='no')
        assert result['status'] == 'REFUSED' and 'ALLOW_QUOTA_INCREASE' in result['reason']
        assert refused_codes(journal) == ['flag_disabled']

    def test_non_approver_is_refused_and_audited_as_denied(self, submit, journal):
        result = submit(VIEWER)
        assert result['status'] == 'REFUSED' and 'approver' in result['reason']
        (refusal,) = journal.audit_events(events.QUOTA_INCREASE_REFUSED)
        assert refusal['outcome'] == events.DENIED and refusal['actor'] == 'viewer-1'
        assert not [e for e in journal.log if e[0] == 'aws']

    def test_approver_group_name_is_configurable(self, submit, monkeypatch):
        monkeypatch.setenv('INCREASE_APPROVER_GROUP', 'capacity-leads')
        assert submit(APPROVER)['status'] == 'REFUSED'
        assert submit(make_ctx('lead', groups=('capacity-leads',)))['status'] == 'PENDING'

    def test_approver_check_precedes_confirmation(self, submit, journal):
        submit(VIEWER, confirm='no')
        assert refused_codes(journal) == ['not_approver']

    def test_missing_confirmation(self, submit, journal):
        result = submit(confirm='no')
        assert result['status'] == 'REFUSED' and 'confirmation' in result['reason'].lower()
        assert refused_codes(journal) == ['not_confirmed']

    @pytest.mark.parametrize('kwargs', [
        {'service_code': ''}, {'quota_code': 'bad code!'}, {'service_code': 'x' * 65},
    ])
    def test_malformed_codes(self, submit, kwargs):
        assert submit(**kwargs)['status'] == 'INVALID'

    @pytest.mark.parametrize('value', [float('nan'), float('inf'), -5.0, 0.0])
    def test_unusable_desired_value(self, submit, value):
        assert submit(desired_value=value)['status'] == 'INVALID'

    def test_quota_not_found(self, submit, sq):
        sq.lookup_error = client_error('NoSuchResourceException')
        result = submit()
        assert result['status'] == 'NOT_FOUND' and 'ec2/L-1' in result['reason']

    def test_lookup_failure_is_an_error_not_a_crash(self, submit, sq, journal):
        sq.lookup_error = client_error('AccessDeniedException', 'no access')
        result = submit()
        assert result['status'] == 'ERROR' and result['error_code'] == 'AccessDeniedException'
        assert refused_codes(journal) == ['lookup_failed']
        assert journal.audit_events()[0]['outcome'] == events.ERROR

    def test_not_adjustable(self, submit, sq):
        sq.quota = {'Adjustable': False, 'Value': 100.0}
        result = submit()
        assert result['status'] == 'NOT_SUPPORTED' and 'console.aws.amazon.com' in result['console_url']

    def test_value_must_exceed_current_limit(self, submit):
        result = submit(desired_value=100.0)
        assert result['status'] == 'INVALID' and 'must exceed' in result['reason']


class TestMagnitudeCap:
    def test_oversized_request_is_refused_by_default(self, submit, journal):
        result = submit(desired_value=10_000.0)
        assert result['status'] == 'REFUSED' and 'exceeds' in result['reason'] and 'override_cap' in result['action_required']
        assert refused_codes(journal) == ['over_cap']

    def test_override_needs_a_reason(self, submit):
        assert submit(desired_value=10_000.0, override_cap='yes')['status'] == 'REFUSED'
        assert submit(desired_value=10_000.0, override_cap='yes', reason='   ')['status'] == 'REFUSED'

    def test_override_with_reason_proceeds(self, submit, sq):
        assert submit(desired_value=10_000.0, override_cap='yes', reason='validated capacity plan')['status'] == 'PENDING'
        assert sq.submitted[0]['DesiredValue'] == 10_000.0

    def test_within_cap(self, submit):
        assert submit(desired_value=500.0)['status'] == 'PENDING'

    def test_just_over_cap_is_refused(self, submit):
        assert submit(desired_value=500.01)['status'] == 'REFUSED'

    def test_cap_disabled_with_zero(self, submit, monkeypatch):
        monkeypatch.setenv('MAX_QUOTA_INCREASE_MULTIPLE', '0')
        assert submit(desired_value=999_999.0)['status'] == 'PENDING'

    def test_invalid_cap_setting_falls_back_to_five(self, submit, monkeypatch):
        monkeypatch.setenv('MAX_QUOTA_INCREASE_MULTIPLE', 'lots')
        assert submit(desired_value=501.0)['status'] == 'REFUSED'


class TestDuplicates:
    def test_pending_request_blocks_a_new_one(self, submit, sq, journal):
        sq.history = [{'Id': 'req-old', 'Status': 'CASE_OPENED', 'DesiredValue': 300.0}]
        result = submit()
        assert result['status'] == 'ALREADY_PENDING' and result['request_id'] == 'req-old'
        assert ('aws', 'request_service_quota_increase') not in journal.log
        assert refused_codes(journal) == ['already_pending']

    def test_closed_requests_do_not_block(self, submit, sq):
        sq.history = [{'Id': 'req-old', 'Status': 'APPROVED'}, {'Id': 'req-2', 'Status': 'DENIED'}]
        assert submit()['status'] == 'PENDING'

    def test_history_lookup_failure_does_not_block(self, submit, sq):
        sq.history_error = client_error('ThrottlingException')
        assert submit()['status'] == 'PENDING'

    def test_service_side_duplicate_is_reported_as_pending(self, submit, sq):
        sq.submit_error = client_error('ResourceAlreadyExistsException')
        assert submit()['status'] == 'ALREADY_PENDING'


class TestAuditBeforeCall:
    def test_pre_call_event_is_written_before_the_aws_request(self, submit, journal):
        submit(reason='Black Friday', ticket_reference='CHG-1234')
        names = [(kind, e['action'] if kind == 'audit' else e) for kind, e in journal.log]
        submit_at = names.index(('aws', 'request_service_quota_increase'))
        assert names.index(('audit', events.QUOTA_INCREASE_REQUESTED)) < submit_at
        pre, post = journal.audit_events(events.QUOTA_INCREASE_REQUESTED)
        assert pre['details']['phase'] == 'pre_call' and pre['fail_closed'] is True
        assert post['details']['phase'] == 'post_call' and post['details']['request_id'] == 'req-1'

    def test_approver_reason_and_ticket_are_recorded(self, submit, journal):
        submit(reason='Black Friday', ticket_reference='CHG-1234')
        pre = journal.audit_events(events.QUOTA_INCREASE_REQUESTED)[0]
        assert pre['actor'] == 'approver-1'
        assert pre['details']['approver_sub'] == 'approver-1'
        assert pre['details']['reason'] == 'Black Friday'
        assert pre['details']['ticket_reference'] == 'CHG-1234'
        assert pre['details']['desired_value'] == 200.0 and pre['details']['current_limit'] == 100.0
        assert pre['resource'] == {'service_code': 'ec2', 'quota_code': 'L-1', 'account_id': 'self', 'target': 'hub',
                                'region': 'us-east-1'}

    def test_free_text_is_redacted_in_the_record(self, submit, journal):
        submit(reason='call jane@example.com about 123456789012', ticket_reference='AKIAIOSFODNN7EXAMPLE')  # pragma: allowlist secret  # gitleaks:allow
        pre = journal.audit_events(events.QUOTA_INCREASE_REQUESTED)[0]
        assert 'jane' not in pre['details']['reason'] and '123456789012' not in pre['details']['reason']
        assert 'AKIA' not in pre['details']['ticket_reference']

    def test_no_request_is_sent_when_the_audit_cannot_be_written(self, factory, journal):
        audit = FakeAudit(journal, fail_closed_error=AuditUnavailable('down'))
        result = ri.submit_quota_increase(APPROVER, 'ec2', 'L-1', 200.0, confirm='yes', audit=audit, factory=factory)
        assert result['status'] == 'REFUSED' and 'audit' in result['reason'].lower()
        assert ('aws', 'request_service_quota_increase') not in journal.log

    def test_post_call_audit_is_not_fail_closed(self, submit, journal):
        submit()
        assert journal.audit_events(events.QUOTA_INCREASE_REQUESTED)[1]['fail_closed'] is None

    def test_failed_submission_is_audited_with_the_error_code(self, submit, sq, journal):
        sq.submit_error = client_error('ServiceQuotaExceededException', 'too many for ' + 'AKIAIOSFODNN7EXAMPLE')  # pragma: allowlist secret  # gitleaks:allow
        result = submit()
        assert result['status'] == 'ERROR' and result['error_code'] == 'ServiceQuotaExceededException'
        assert 'AKIA' not in result['message']
        failed = journal.audit_events(events.QUOTA_INCREASE_REQUESTED)[1]
        assert failed['outcome'] == events.ERROR and failed['details']['error_code'] == 'ServiceQuotaExceededException'

    def test_a_refusal_never_writes_a_requested_event(self, submit, journal):
        submit(VIEWER)
        submit(confirm='no')
        assert journal.audit_events(events.QUOTA_INCREASE_REQUESTED) == []


class TestAccountTargeting:
    def test_default_target_is_the_hub(self, submit, factory):
        submit()
        assert factory.calls == [('service-quotas', '', '')]

    @pytest.mark.parametrize('address', ['', 'self'])
    def test_empty_and_self_address_the_hub(self, submit, factory, address):
        submit(account_id=address)
        assert factory.calls == [('service-quotas', '', '')]

    def test_the_hubs_real_id_goes_through_the_factory_as_a_registered_account(self, submit, factory, monkeypatch):
        monkeypatch.setenv('HUB_ACCOUNT_ID', '111122223333')
        submit(account_id='111122223333')
        assert factory.calls == [('service-quotas', '111122223333', '')]

    def test_registered_spoke_and_region_are_passed_to_the_factory(self, submit, factory, journal):
        result = submit(account_id=SPOKE, region='eu-west-1')
        assert factory.calls == [('service-quotas', SPOKE, 'eu-west-1')]
        assert result['account_id'] == SPOKE
        assert journal.audit_events(events.QUOTA_INCREASE_REQUESTED)[0]['resource']['region'] == 'eu-west-1'

    @pytest.mark.parametrize('name', ['AccountNotFound', 'AccountForbidden', 'AccountAccessError'])
    def test_account_layer_errors_become_account_access_error(self, audit, journal, name):
        error = type(name, (Exception,), {})('x')
        error.reason = 'role could not be assumed'
        factory = FakeFactory(None, error=error)
        result = ri.submit_quota_increase(APPROVER, 'ec2', 'L-1', 200.0, confirm='yes', account_id=SPOKE,
                                          audit=audit, factory=factory)
        assert result == {'status': 'ACCOUNT_ACCESS_ERROR', 'account_id': SPOKE, 'reason': 'role could not be assumed'}
        assert journal.audit_events(events.QUOTA_INCREASE_REFUSED)[0]['outcome'] == events.DENIED
        assert not [e for e in journal.log if e[0] == 'aws']

    def test_other_factory_failures_are_reported_as_errors(self, audit):
        factory = FakeFactory(None, error=RuntimeError('network down'))
        result = ri.submit_quota_increase(APPROVER, 'ec2', 'L-1', 200.0, confirm='yes', audit=audit, factory=factory)
        assert result['status'] == 'ERROR'

    def test_spoke_role_without_increase_permission_gets_guidance(self, submit, sq):
        sq.submit_error = client_error('AccessDeniedException', 'not allowed')
        result = submit(account_id=SPOKE)
        assert result['status'] == 'ERROR' and 'AllowIncreaseRequests=true' in result['action_required']
        assert 'IncreaseRegions' in result['action_required']

    def test_hub_access_denied_has_no_spoke_guidance(self, submit, sq):
        sq.submit_error = client_error('AccessDeniedException', 'not allowed')
        assert 'action_required' not in submit()


class TestWithRealAuditWriter:
    """The float desired_value used to make every audit write fail silently; prove it is stored now."""

    @pytest.fixture
    def real(self, journal):
        with mock_aws():
            ddb = boto3.resource('dynamodb', region_name='us-east-1')
            ddb.create_table(
                TableName='audit', BillingMode='PAY_PER_REQUEST',
                KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'}, {'AttributeName': 'sk', 'AttributeType': 'S'}])
            yield AuditWriter(table_name='audit', ddb_resource=ddb), ddb.Table('audit')

    def test_events_with_float_values_reach_the_table(self, real, factory):
        writer, table = real
        result = ri.submit_quota_increase(APPROVER, 'ec2', 'L-1', 250.5, confirm='yes', reason='plan', audit=writer, factory=factory)
        assert result['status'] == 'PENDING'
        items = table.scan()['Items']
        assert len(items) == 2
        assert {i['details']['phase'] for i in items} == {'pre_call', 'post_call'}
        assert {i['details']['desired_value'] for i in items} == {Decimal('250.5')}

    def test_unwritable_audit_table_blocks_the_request(self, factory, sq):
        broken = AuditWriter(table_name='audit', ddb_resource=MagicMock(Table=MagicMock(side_effect=RuntimeError('down'))))
        result = ri.submit_quota_increase(APPROVER, 'ec2', 'L-1', 200.0, confirm='yes', audit=broken, factory=factory)
        assert result['status'] == 'REFUSED'
        assert sq.submitted == []


class TestToolWrapper:
    def test_tool_runs_with_the_current_context_and_returns_json(self, monkeypatch, factory, audit, sq):
        class Proposals:
            def fingerprint(self, *args):
                return 'fingerprint'

            def confirm_or_propose(self, ctx, fingerprint):
                return 'confirmed'

        monkeypatch.setattr(events, 'current_context', lambda: APPROVER)
        monkeypatch.setattr(ri, 'get_client_factory', lambda: factory)
        monkeypatch.setattr(ri, 'default_audit_writer', lambda: audit)
        monkeypatch.setattr(ri, 'default_proposals', lambda: Proposals())
        result = json.loads(ri.request_quota_increase(service_code='ec2', quota_code='L-1', desired_value=200.0))
        assert result['status'] == 'PENDING' and result['request_id'] == 'req-1'

    def test_tool_without_a_request_context_is_not_an_approver(self, monkeypatch, factory, audit):
        monkeypatch.setattr(ri, 'get_client_factory', lambda: factory)
        monkeypatch.setattr(ri, 'default_audit_writer', lambda: audit)
        result = json.loads(ri.request_quota_increase(service_code='ec2', quota_code='L-1', desired_value=200.0))
        assert result['status'] == 'REFUSED' and 'approver' in result['reason']

    def test_approval_token_is_gone_from_the_tool_signature(self):
        params = inspect.signature(ri.submit_quota_increase).parameters
        assert 'approval_token' not in params
        spec = ri.request_quota_increase.tool_spec['inputSchema']['json']['properties']
        assert 'approval_token' not in spec
        assert {'account_id', 'region', 'ticket_reference', 'reason'} <= set(spec) and 'override_cap' not in spec

    def test_is_increase_approver(self):
        assert ri.is_increase_approver(APPROVER) and not ri.is_increase_approver(VIEWER)
        assert not ri.is_increase_approver(SimpleNamespace(actor=SimpleNamespace(groups=())))
