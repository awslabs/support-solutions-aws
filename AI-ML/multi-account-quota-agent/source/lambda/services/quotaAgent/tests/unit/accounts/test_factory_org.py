# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The client factory and organization members: pending_role, compare-and-set status writes, metric dimensions, quiet audit."""

import json

import pytest
from botocore.exceptions import ClientError

import accounts.factory as factory_module
from accounts.factory import QUIET_ASSUME_AUDIT_SUBS, ClientFactory
from accounts.models import ORG_SYNC_SUB, SCAN_ACTOR_SUB, AccountAccessError
from .conftest import APPROVER, MEMBER, ORG_A, SSM_PREFIX, FakeSts, make_ctx, member_item

M = '930000000001'
PARAM = f'{SSM_PREFIX}/accounts/{ORG_A}/external-id'


def denied(code='AccessDenied'):
    return ClientError({'Error': {'Code': code, 'Message': 'x'}}, 'AssumeRole')


class Audits:
    def __init__(self):
        self.calls = []

    def __call__(self, ctx, account_id, region):
        self.calls.append((ctx.actor.sub, account_id, region))


@pytest.fixture(autouse=True)
def org_env(monkeypatch, aws):
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_A)
    aws.ssm.put_parameter(Name=PARAM, Value='organization-wide-id-01', Type='SecureString')


@pytest.fixture
def audits():
    return Audits()


@pytest.fixture
def sts(clock):
    return FakeSts(clock)


@pytest.fixture
def factory(registry, sts, clock, audits):
    return ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=audits)


def stored(aws, account_id=M):
    return aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{account_id}'})['Item']


class TestPendingRole:
    def test_the_first_successful_use_by_anyone_makes_a_pending_member_active(self, factory, registry, put_item, aws, actor):
        put_item(member_item(M, 'pending', org_id=ORG_A, status='pending_role', last_error='AssumeRole AccessDenied'))
        actor(MEMBER)
        factory.client('cloudwatch', account_id=M)
        item = stored(aws)
        assert item['status'] == 'active' and item['last_verified_at'] and item['last_error'] == ''

    def test_a_pending_member_is_not_refused_by_resolve(self, factory, put_item, actor):
        put_item(member_item(M, 'pending', org_id=ORG_A, status='pending_role'))
        actor(APPROVER)
        view, region = factory.resolve(M, '', APPROVER)
        assert view.status == 'pending_role' and region == 'us-east-1'

    def test_a_denied_assumption_keeps_a_pending_member_pending_and_records_why(self, registry, put_item, aws, actor, clock, audits):
        put_item(member_item(M, 'pending', org_id=ORG_A, status='pending_role'))
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied()), clock=clock, audit=audits)
        actor(MEMBER)
        with pytest.raises(AccountAccessError) as caught:
            broken.client('cloudwatch', account_id=M)
        assert 'trust policy' in caught.value.reason
        item = stored(aws)
        assert item['status'] == 'pending_role' and item['last_error'] == 'AssumeRole AccessDenied'
        assert not item['last_verified_at'] and audits.calls == []

    def test_a_denied_assumption_marks_an_active_member_error_and_success_restores_it(self, registry, put_item, aws, actor, clock,
                                                                                    audits, sts):
        put_item(member_item(M, 'active', org_id=ORG_A, status='active'))
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied()), clock=clock, audit=audits)
        actor(MEMBER)
        with pytest.raises(AccountAccessError):
            broken.client('cloudwatch', account_id=M)
        assert stored(aws)['status'] == 'error'
        ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=audits).client('cloudwatch', account_id=M)
        assert stored(aws)['status'] == 'active' and stored(aws)['last_error'] == ''

    def test_assume_success_does_not_resurrect_a_disabled_member(self, factory, registry, put_item, aws, actor):
        put_item(member_item(M, 'pending', org_id=ORG_A, status='pending_role'))
        stale = registry.get(APPROVER, M)                                      # the factory holds this view while a sync disables it
        aws.ddb.Table('qs-state').update_item(
            Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{M}'}, UpdateExpression='SET #s = :d, disabled_reason = :r',
            ExpressionAttributeNames={'#s': 'status'}, ExpressionAttributeValues={':d': 'disabled', ':r': 'org_excluded'})
        factory.client_for_account(stale, 'cloudwatch', 'us-east-1', ctx=APPROVER)
        item = stored(aws)
        assert item['status'] == 'disabled' and item['disabled_reason'] == 'org_excluded' and not item['last_verified_at']

    def test_a_late_failure_does_not_overwrite_a_status_a_sync_wrote(self, registry, put_item, aws, clock, audits):
        put_item(member_item(M, 'active', org_id=ORG_A, status='active'))
        stale = registry.get(APPROVER, M)
        aws.ddb.Table('qs-state').update_item(
            Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{M}'}, UpdateExpression='SET #s = :d', ExpressionAttributeNames={'#s': 'status'},
            ExpressionAttributeValues={':d': 'disabled'})
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied()), clock=clock, audit=audits)
        with pytest.raises(AccountAccessError):
            broken.client_for_account(stale, 'cloudwatch', 'us-east-1', ctx=APPROVER)
        assert stored(aws)['status'] == 'disabled'

    def test_the_external_id_of_the_organization_is_used_for_a_member(self, factory, put_item, sts, actor):
        put_item(member_item(M, 'm', org_id=ORG_A, status='active', external_id_param=PARAM))
        actor(MEMBER)
        factory.client('cloudwatch', account_id=M)
        assert sts.calls[0]['ExternalId'] == 'organization-wide-id-01'
        assert sts.calls[0]['RoleArn'] == f'arn:aws:iam::{M}:role/MultiAccountQuotaAgentSpokeRole'


class TestBackgroundActors:
    @pytest.mark.parametrize('sub', [SCAN_ACTOR_SUB, ORG_SYNC_SUB])
    def test_no_per_fill_audit_for_the_quiet_actors_but_one_for_everyone_else(self, factory, put_item, audits, sub):
        put_item(member_item(M, 'm', org_id=ORG_A, status='active'))
        view = factory.registry.get(APPROVER, M)
        factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=make_ctx(sub, ['quota-approvers']))
        assert audits.calls == []
        factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=MEMBER)
        assert [c[0] for c in audits.calls] == ['member-1']

    def test_the_quiet_actors_are_exactly_the_scan_and_the_sync(self):
        assert QUIET_ASSUME_AUDIT_SUBS == frozenset({'system:org-sync', 'system:fleet-scan'})

    @pytest.mark.parametrize('sub', [SCAN_ACTOR_SUB, ORG_SYNC_SUB])
    @pytest.mark.parametrize('status', ['active', 'pending_role'])
    def test_a_denied_assumption_by_a_background_role_writes_nothing(self, registry, put_item, aws, clock, audits, sub, status):
        put_item(member_item(M, 'm', org_id=ORG_A, status=status))
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied()), clock=clock, audit=audits)
        view = registry.get(APPROVER, M)
        with pytest.raises(AccountAccessError):
            broken.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=make_ctx(sub, ['quota-approvers']))
        item = stored(aws)
        assert item['status'] == status and item['last_error'] == ''

    def test_a_successful_use_by_the_sync_still_flips_a_pending_member(self, factory, put_item, aws):
        put_item(member_item(M, 'm', org_id=ORG_A, status='pending_role'))
        view = factory.registry.get(APPROVER, M)
        factory.client_for_account(view, 'sts', 'us-east-1', ctx=make_ctx(ORG_SYNC_SUB, ['quota-approvers']), fresh=True)
        assert stored(aws)['status'] == 'active'


class TestMetricDimensions:
    def emitted(self, capsys):
        out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"_aws"')]
        return [(line['_aws']['CloudWatchMetrics'][0]['Dimensions'][0], line) for line in out
                if 'AssumeRoleFailed' in line]

    @pytest.mark.parametrize('manual', [False, True], ids=['organization-member', 'registered-by-hand'])
    def test_no_account_gets_a_dimension_of_its_own(self, registry, put_item, clock, audits, capsys, manual):
        """One series per account that has a role problem would be a thousand billable series after a bad rollout. The
        error code is what an alarm needs; the id of the account is in the log line."""
        extra = {'source': '', 'org_id': '', 'ou_path': (), 'external_id_param': PARAM} if manual else {'org_id': ORG_A}
        put_item(member_item(M, 'm', status='active', **extra))
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied('AccessDenied')), clock=clock,
                               audit=audits)
        with pytest.raises(AccountAccessError):
            broken.client_for_account(registry.get(APPROVER, M), 'cloudwatch', 'us-east-1', ctx=MEMBER)
        [(dimensions, line)] = self.emitted(capsys)
        assert dimensions == ['ErrorCode'] and line['ErrorCode'] == 'AccessDenied' and 'AccountId' not in line

    def test_the_failure_is_still_logged_with_the_account_id(self, registry, put_item, clock, audits, caplog):
        put_item(member_item(M, 'm', status='active', org_id=ORG_A))
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=denied('AccessDenied')), clock=clock,
                               audit=audits)
        with caplog.at_level('WARNING'), pytest.raises(AccountAccessError):
            broken.client_for_account(registry.get(APPROVER, M), 'cloudwatch', 'us-east-1', ctx=MEMBER)
        assert f'AssumeRole failed for {M}: AccessDenied' in caplog.text

    def test_an_unreadable_external_id_is_counted_by_code_without_the_account(self, registry, put_item, aws, clock, audits, capsys):
        put_item(member_item(M, 'm', status='active', org_id=ORG_A))
        aws.ssm.delete_parameter(Name=PARAM)
        broken = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=audits)
        with pytest.raises(AccountAccessError):
            broken.client_for_account(registry.get(APPROVER, M), 'cloudwatch', 'us-east-1', ctx=MEMBER)
        [(dimensions, line)] = self.emitted(capsys)
        assert dimensions == ['ErrorCode'] and line['ErrorCode'] == 'ExternalIdUnavailable'

    def test_the_metric_function_takes_the_error_code_and_nothing_about_the_account(self, capsys):
        factory_module._emit_assume_failed(M, 'Throttling')
        [(dimensions, line)] = self.emitted(capsys)
        assert dimensions == ['ErrorCode'] and 'AccountId' not in line


class TestUnreadableExternalId:
    @pytest.mark.parametrize('sub', [SCAN_ACTOR_SUB, ORG_SYNC_SUB])
    def test_an_unreadable_external_id_for_a_background_role_writes_no_status(self, registry, put_item, aws, clock, audits, sub):
        """A scan or a sync that cannot read the shared parameter (throttled, deleted) must not flip every member of the
        organization to `error`: the same rule as a denied assumption, on the second path to the same failure."""
        put_item(member_item(M, 'm', org_id=ORG_A, status='active', external_id_param=PARAM))
        aws.ssm.delete_parameter(Name=PARAM)
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=audits)
        view = registry.get(APPROVER, M)

        with pytest.raises(AccountAccessError):
            factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=make_ctx(sub, ['quota-approvers']))

        assert stored(aws)['status'] == 'active' and stored(aws)['last_error'] == ''

    def test_the_same_failure_for_a_person_marks_the_member_as_in_error(self, registry, put_item, aws, clock, audits):
        put_item(member_item(M, 'm', org_id=ORG_A, status='active', external_id_param=PARAM))
        aws.ssm.delete_parameter(Name=PARAM)
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=audits)

        with pytest.raises(AccountAccessError):
            factory.client_for_account(registry.get(APPROVER, M), 'cloudwatch', 'us-east-1', ctx=MEMBER)

        assert stored(aws)['status'] == 'error' and stored(aws)['last_error'] == 'external id unavailable'
