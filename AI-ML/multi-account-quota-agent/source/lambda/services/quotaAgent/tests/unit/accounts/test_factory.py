# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Client factory: assume-role parameters, credential cache, region validation, failure handling."""

import contextvars
import threading

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

import accounts.factory as factory_module
from accounts.factory import ClientFactory, get_account_registry, get_client_factory, reset_client_factory, session_name
from accounts.models import SCAN_ACTOR_SUB, AccountAccessError, AccountForbidden, AccountNotFound
from .conftest import APPROVER, HUB_ID, MEMBER, OTHER_ID, OUTSIDER, SELF, SPOKE_ID, FakeSts, make_ctx, register


class Recorder:
    def __init__(self):
        self.metrics, self.org_metrics, self.audits = [], [], []

    def metric(self, account_id, code, org_member=False):
        (self.org_metrics if org_member else self.metrics).append((account_id, code))

    def audit(self, ctx, account_id, region):
        self.audits.append((ctx.actor.sub, account_id, region))


@pytest.fixture
def rec(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(factory_module, '_emit_assume_failed', recorder.metric)
    return recorder


@pytest.fixture
def sts(clock):
    return FakeSts(clock)


@pytest.fixture
def factory(registry, sts, clock, rec):
    register(registry)
    return ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=rec.audit)


def client_error(code):
    return ClientError({'Error': {'Code': code, 'Message': 'boom'}}, 'AssumeRole')


class TestAssumeRoleParameters:
    def test_assume_role_carries_external_id_session_name_tags_and_duration(self, factory, sts, registry, actor):
        external_id = registry.get_external_id(registry.get(APPROVER, SPOKE_ID))
        actor(make_ctx('3f2c9a10-aaaa-bbbb-cccc-1234567890ab', ['team-a'], 'corr-abcdef01'))
        factory.client('service-quotas', account_id=SPOKE_ID, region='eu-west-1')
        (call,) = sts.calls
        assert call['RoleArn'] == f'arn:aws:iam::{SPOKE_ID}:role/MultiAccountQuotaAgentSpokeRole'
        assert call['ExternalId'] == external_id
        assert call['RoleSessionName'] == 'qs-3f2c9a10-aaaa-bbbb-c'
        assert call['DurationSeconds'] == 3600
        assert call['Tags'] == [{'Key': 'qs-actor', 'Value': '3f2c9a10-aaaa-bbbb-cccc-1234567890ab'},
                                {'Key': 'qs-correlation', 'Value': 'corr-abcdef01'}]

    def test_session_name_is_sanitized_and_bounded(self):
        name = session_name('user name/with:bad*chars and a very long subject')
        assert name.startswith('qs-') and len(name) == 3 + 20
        assert all(c.isalnum() or c in '+=,.@-' for c in name)
        assert session_name('') == 'qs-unknown'

    def test_clients_use_the_assumed_credentials_and_requested_region(self, factory, actor):
        actor(MEMBER)
        client = factory.client('cloudwatch', account_id=SPOKE_ID, region='eu-west-1')
        assert client.meta.region_name == 'eu-west-1'
        assert client._request_signer._credentials.access_key == 'ASIAFAKE0001'

    def test_client_config_has_timeouts_retries_and_user_agent(self, factory, actor):
        actor(MEMBER)
        config = factory.client('cloudwatch', account_id=SPOKE_ID).meta.config
        assert (config.connect_timeout, config.read_timeout) == (3, 10)
        assert config.retries == {'total_max_attempts': 4, 'mode': 'standard'}
        assert config.user_agent_extra == 'multi-account-quota-agent'

    def test_default_region_is_the_first_enabled_region(self, factory, actor):
        actor(MEMBER)
        assert factory.client('cloudwatch', account_id=SPOKE_ID).meta.region_name == 'us-east-1'


class TestHubAccess:
    def test_hub_clients_never_assume_a_role(self, factory, sts, actor):
        actor(OUTSIDER)
        assert factory.client('cloudwatch').meta.region_name == 'us-east-1'
        assert factory.client('sts', account_id=SELF, region='eu-central-1').meta.region_name == 'eu-central-1'
        assert sts.calls == []

    def test_a_registered_entry_with_the_hubs_id_still_assumes_its_role(self, factory, registry, sts, actor):
        # The same-account spoke demo: the real hub id is never short-circuited to the hub's own credentials.
        register(registry, HUB_ID, 'Same-account spoke')
        actor(APPROVER)
        factory.client('cloudwatch', account_id=HUB_ID)
        assert len(sts.calls) == 1
        assert sts.calls[0]['RoleArn'] == f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentSpokeRole'
        assert sts.calls[0]['ExternalId'] == registry.get_external_id(registry.get(APPROVER, HUB_ID))

    def test_no_context_means_hub_only(self, factory, sts, actor):
        actor(None)
        factory.client('cloudwatch')
        with pytest.raises(AccountForbidden):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert sts.calls == []


class TestAuthorization:
    def test_unregistered_account_is_refused_before_any_sts_call(self, factory, sts, actor):
        actor(APPROVER)
        with pytest.raises(AccountNotFound):
            factory.client('cloudwatch', account_id=OTHER_ID)
        assert sts.calls == []

    def test_outsider_is_refused_before_any_sts_call(self, factory, sts, actor):
        actor(OUTSIDER)
        with pytest.raises(AccountForbidden):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert sts.calls == []

    def test_group_member_and_approver_are_allowed(self, factory, sts, actor):
        for ctx in (MEMBER, APPROVER):
            actor(ctx)
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(sts.calls) == 2

    def test_disabled_account_is_refused(self, factory, registry, sts, actor):
        registry.mark_status(SPOKE_ID, 'disabled')
        actor(APPROVER)
        with pytest.raises(AccountAccessError, match='disabled'):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert sts.calls == []

    def test_removal_revokes_use_and_evicts_cached_credentials(self, factory, registry, sts, actor):
        actor(MEMBER)
        factory.client('cloudwatch', account_id=SPOKE_ID)
        registry.remove(APPROVER, SPOKE_ID)
        with pytest.raises(AccountNotFound):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert not factory._cache

    def test_accounts_for_ctx_lists_hub_first(self, factory):
        assert [v.account_id for v in factory.accounts_for_ctx(MEMBER)] == [SELF, SPOKE_ID]


class TestRegionValidation:
    def test_region_outside_the_account_regions_is_refused_without_sts(self, factory, sts, actor):
        actor(APPROVER)
        with pytest.raises(AccountAccessError, match='ap-south-1 is not enabled'):
            factory.client('cloudwatch', account_id=SPOKE_ID, region='ap-south-1')
        assert sts.calls == []

    @pytest.mark.parametrize('region', ['evil.example.com/x', 'US-EAST-1', 'us-east', '../..', 'us-east-1\n'])
    def test_malformed_region_is_refused_for_hub_and_spoke(self, factory, actor, region):
        actor(APPROVER)
        for account in ('', SPOKE_ID):
            with pytest.raises(AccountAccessError, match='not a valid AWS region'):
                factory.client('cloudwatch', account_id=account, region=region)


class TestCredentialCache:
    def test_same_actor_and_account_reuse_one_assume(self, factory, sts, actor):
        actor(MEMBER)
        for _ in range(3):
            factory.client('cloudwatch', account_id=SPOKE_ID)
            factory.client('service-quotas', account_id=SPOKE_ID, region='eu-west-1')
        assert len(sts.calls) == 1

    def test_each_actor_gets_its_own_credentials(self, factory, sts, actor):
        actor(MEMBER)
        factory.client('cloudwatch', account_id=SPOKE_ID)
        actor(APPROVER)
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert [c['Tags'][0]['Value'] for c in sts.calls] == ['member-1', 'approver-1']

    def test_credentials_are_refreshed_five_minutes_before_expiry(self, factory, sts, clock, actor):
        actor(MEMBER)
        factory.client('cloudwatch', account_id=SPOKE_ID)
        clock.now += 3600 - 301
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(sts.calls) == 1
        clock.now += 2
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(sts.calls) == 2

    def test_cache_is_bounded_lru(self, factory, sts, actor, monkeypatch):
        monkeypatch.setattr(factory_module, 'CACHE_SIZE', 2)
        for sub in ('a-1', 'b-1', 'c-1'):
            actor(make_ctx(sub, ['quota-approvers']))
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(factory._cache) == 2
        actor(make_ctx('a-1', ['quota-approvers']))
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(sts.calls) == 4  # a-1 was evicted

    def test_concurrent_first_use_assumes_once(self, factory, sts, actor):
        actor(MEMBER)
        barrier = threading.Barrier(8)

        def use():
            barrier.wait()
            return factory.client('cloudwatch', account_id=SPOKE_ID)

        threads = [threading.Thread(target=lambda: contextvars.copy_context().run(use)) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(sts.calls) == 1


class TestClientReuse:
    def test_clients_are_reused_per_service_and_region_while_credentials_are_valid(self, factory, actor):
        actor(MEMBER)
        first = factory.client('cloudwatch', account_id=SPOKE_ID)
        assert factory.client('cloudwatch', account_id=SPOKE_ID) is first
        assert factory.client('cloudwatch', account_id=SPOKE_ID, region='eu-west-1') is not first
        assert factory.client('service-quotas', account_id=SPOKE_ID) is not first

    def test_refreshed_credentials_get_new_clients(self, factory, clock, actor):
        actor(MEMBER)
        old = factory.client('cloudwatch', account_id=SPOKE_ID)
        clock.now += 4000
        new = factory.client('cloudwatch', account_id=SPOKE_ID)
        assert new is not old and new._request_signer._credentials.access_key == 'ASIAFAKE0002'

    def test_actors_never_share_clients(self, factory, actor):
        actor(MEMBER)
        mine = factory.client('cloudwatch', account_id=SPOKE_ID)
        actor(APPROVER)
        assert factory.client('cloudwatch', account_id=SPOKE_ID) is not mine

    def test_hub_clients_are_reused_across_actors(self, factory, actor):
        actor(MEMBER)
        first = factory.client('cloudwatch')
        actor(OUTSIDER)
        assert factory.client('cloudwatch') is first

    def test_fresh_bypasses_the_cache_for_verification(self, factory, sts, registry, actor):
        view = registry.get(APPROVER, SPOKE_ID)
        factory.client_for_account(view, 'sts', 'us-east-1', ctx=APPROVER)
        factory.client_for_account(view, 'sts', 'us-east-1', ctx=APPROVER, fresh=True)
        assert len(sts.calls) == 2


class TestFailures:
    def test_access_denied_raises_safe_error_marks_error_and_emits_metric(self, registry, clock, rec, actor):
        register(registry)
        denied = FakeSts(clock, fail_with=client_error('AccessDenied'))
        factory = ClientFactory(registry=registry, sts_client=denied, clock=clock, audit=rec.audit)
        actor(MEMBER)
        with pytest.raises(AccountAccessError) as exc:
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert 'trust policy' in exc.value.reason and 'AccessDenied' not in exc.value.reason
        assert registry.get(APPROVER, SPOKE_ID).status == 'error'
        assert registry.get(APPROVER, SPOKE_ID).last_error == 'AssumeRole AccessDenied'
        assert rec.metrics == [(SPOKE_ID, 'AccessDenied')] and rec.audits == []

    def test_scanner_assume_denial_does_not_overwrite_the_registry_status(self, registry, clock, rec):
        register(registry)
        scanner_ctx = make_ctx(SCAN_ACTOR_SUB, ['quota-approvers'])
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=client_error('AccessDenied')),
                                clock=clock, audit=rec.audit)
        view = registry.get(APPROVER, SPOKE_ID)
        with pytest.raises(AccountAccessError):
            factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=scanner_ctx)
        assert registry.get(APPROVER, SPOKE_ID).status == 'active'

    def test_no_such_entity_is_treated_like_access_denied(self, registry, clock, rec, actor):
        register(registry)
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=client_error('NoSuchEntity')),
                                clock=clock, audit=rec.audit)
        actor(MEMBER)
        with pytest.raises(AccountAccessError):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert registry.get(APPROVER, SPOKE_ID).status == 'error'

    @pytest.mark.parametrize('failure', [client_error('Throttling'), EndpointConnectionError(endpoint_url='x')])
    def test_transient_failures_do_not_flip_status_but_still_emit_metric(self, registry, clock, rec, actor, failure):
        register(registry)
        factory = ClientFactory(registry=registry, sts_client=FakeSts(clock, fail_with=failure), clock=clock,
                                audit=rec.audit)
        actor(MEMBER)
        with pytest.raises(AccountAccessError, match='Try again'):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert registry.get(APPROVER, SPOKE_ID).status == 'active' and len(rec.metrics) == 1

    def test_failures_are_not_cached(self, registry, clock, rec, actor):
        register(registry)
        sts = FakeSts(clock, fail_with=client_error('AccessDenied'))
        factory = ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=rec.audit)
        actor(MEMBER)
        for _ in range(2):
            with pytest.raises(AccountAccessError):
                factory.client('cloudwatch', account_id=SPOKE_ID)
        sts.fail_with = None
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(sts.calls) == 3

    def test_missing_external_id_parameter_fails_closed(self, factory, registry, aws, rec, actor):
        aws.ssm.delete_parameter(Name=registry.external_id_param_name(SPOKE_ID))
        actor(MEMBER)
        with pytest.raises(AccountAccessError, match='external id'):
            factory.client('cloudwatch', account_id=SPOKE_ID)
        assert registry.get(APPROVER, SPOKE_ID).status == 'error'
        assert rec.metrics == [(SPOKE_ID, 'ExternalIdUnavailable')]

    def test_success_after_error_restores_active(self, factory, registry, actor):
        registry.mark_status(SPOKE_ID, 'error', error='old failure')
        actor(MEMBER)
        factory.client('cloudwatch', account_id=SPOKE_ID)
        view = registry.get(APPROVER, SPOKE_ID)
        assert view.status == 'active' and view.last_error == ''


class TestAudit:
    def test_first_assume_per_cache_fill_is_audited_once(self, factory, rec, clock, actor):
        actor(MEMBER)
        factory.client('cloudwatch', account_id=SPOKE_ID, region='eu-west-1')
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert rec.audits == [('member-1', SPOKE_ID, 'eu-west-1')]
        clock.now += 4000
        factory.client('cloudwatch', account_id=SPOKE_ID)
        assert len(rec.audits) == 2

    def test_audit_failure_never_blocks_access(self, registry, sts, clock, actor):
        register(registry)

        def broken(ctx, account_id, region):
            raise RuntimeError('audit table down')

        factory = ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=broken)
        actor(MEMBER)
        assert factory.client('cloudwatch', account_id=SPOKE_ID) is not None

    def test_hub_access_is_not_audited(self, factory, rec, actor):
        actor(MEMBER)
        factory.client('cloudwatch')
        assert rec.audits == []


class TestFanOutKeepsTheActor:
    def test_worker_threads_use_the_callers_identity_via_run_parallel(self, factory, sts, monkeypatch):
        from tools._common import run_parallel
        var = contextvars.ContextVar('actor', default=None)
        monkeypatch.setattr('accounts.authz.current_context', var.get)
        var.set(MEMBER)

        results = run_parallel(lambda _: factory.client('cloudwatch', account_id=SPOKE_ID), range(4))
        assert all(error is None for _, _, error in results)
        assert [c['Tags'][0]['Value'] for c in sts.calls] == ['member-1']

    def test_a_plain_thread_loses_the_context_and_is_refused(self, factory, monkeypatch):
        var = contextvars.ContextVar('actor2', default=None)
        monkeypatch.setattr('accounts.authz.current_context', var.get)
        var.set(MEMBER)
        errors = []

        def work():
            try:
                factory.client('cloudwatch', account_id=SPOKE_ID)
            except AccountAccessError as exc:
                errors.append(exc)

        t = threading.Thread(target=work)
        t.start()
        t.join()
        assert len(errors) == 1


class TestSingleton:
    def test_get_client_factory_is_process_wide_and_shares_its_registry(self, aws):
        reset_client_factory()
        try:
            first = get_client_factory()
            assert get_client_factory() is first and get_account_registry() is first.registry
        finally:
            reset_client_factory()

    def test_reset_installs_a_replacement(self):
        sentinel = object()
        reset_client_factory(sentinel)
        try:
            assert get_client_factory() is sentinel
        finally:
            reset_client_factory()


def test_the_failed_assumption_is_published_by_error_code(capsys):
    factory_module._emit_assume_failed('222222222222', 'AccessDenied')
    out = capsys.readouterr().out
    assert 'AssumeRoleFailed' in out and 'AccessDenied' in out and '222222222222' not in out


class TestGlobalEndpointServices:
    """The Support API lives in us-east-1 only; a spoke registered for other Regions must still reach it."""

    @pytest.fixture
    def eu_spoke(self, registry, clock, rec):
        register(registry, regions=['eu-west-1'])
        return ClientFactory(registry=registry, sts_client=FakeSts(clock), clock=clock, audit=rec.audit)

    def test_support_client_is_allowed_for_a_spoke_without_us_east_1(self, eu_spoke, actor):
        actor(MEMBER)
        assert eu_spoke.client('support', account_id=SPOKE_ID, region='us-east-1') is not None

    def test_support_region_is_forced(self, eu_spoke, actor):
        actor(MEMBER)
        client = eu_spoke.client('support', account_id=SPOKE_ID, region='eu-west-1')
        assert client.meta.region_name == 'us-east-1'

    def test_other_services_still_obey_the_region_allow_list(self, eu_spoke, actor):
        actor(MEMBER)
        with pytest.raises(AccountAccessError, match='not enabled'):
            eu_spoke.client('ec2', account_id=SPOKE_ID, region='us-east-1')

    def test_support_still_requires_account_authorization(self, eu_spoke, actor):
        actor(OUTSIDER)
        with pytest.raises(AccountForbidden):
            eu_spoke.client('support', account_id=SPOKE_ID)

    def test_support_is_refused_for_a_disabled_account(self, eu_spoke, registry, actor):
        registry.mark_status(SPOKE_ID, 'disabled')
        actor(MEMBER)
        with pytest.raises(AccountAccessError, match='disabled'):
            eu_spoke.client('support', account_id=SPOKE_ID)
