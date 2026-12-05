# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Organization discovery on moto Organizations: nested OUs, paging, states, throttling, deadlines, the reader role."""

from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from accounts.org_discovery import (
    INTERACTIVE_CONFIG, ORGANIZATIONS_REGION, SYNC_CONFIG, OrgDeadline, OrgDiscoveryError, OrgExternalIdUnavailable,
    OrgListDenied, OrgNotInUse, OrgReadDenied, OrgRoleUnavailable, OrgThrottled, OrganizationsDirectory,
    discovery_client,
)
from .conftest import FakeClock, SSM_PREFIX, make_ctx


def total_attempts(config):
    """botocore rewrites max_attempts (retries) into total_max_attempts (retries + 1) once a client has used the config."""
    return config.retries.get('total_max_attempts') or config.retries['max_attempts'] + 1


def client_error(code, operation='Op'):
    return ClientError({'Error': {'Code': code, 'Message': 'denied'}}, operation)


class Sleeps:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


@pytest.fixture
def sleeps():
    return Sleeps()


def directory_of(client, sleeps, **kwargs):
    return OrganizationsDirectory(client, sleep=sleeps, jitter=lambda: 0.0, **kwargs)


class PathsClient:
    """Moto has no `Paths`; this wraps its client and adds them, optionally with an empty page that has a NextToken."""

    def __init__(self, real, organization, empty_page_first=False, status_only=False):
        self._real = real
        self._organization = organization
        self._empty_page_first = empty_page_first
        self._status_only = status_only
        self.describe_ou_calls = []
        self.list_accounts_calls = 0

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _paths(self):
        out = {}

        def walk(parent, trail):
            for account in self._real.list_accounts_for_parent(ParentId=parent)['Accounts']:
                out[account['Id']] = f'{self._organization.org_id}/{self._organization.root_id}/' + ''.join(f'{t}/' for t in trail) \
                    + f'{account["Id"]}/'
            for unit in self._real.list_organizational_units_for_parent(ParentId=parent)['OrganizationalUnits']:
                walk(unit['Id'], trail + [unit['Id']])
        walk(self._organization.root_id, [])
        return out

    def list_accounts(self, **kwargs):
        self.list_accounts_calls += 1
        token = kwargs.get('NextToken')
        if self._empty_page_first and not token:
            return {'Accounts': [], 'NextToken': 'continue-here'}
        if token == 'continue-here':  # nosec B105 - dummy paging cursor in a test
            kwargs.pop('NextToken')
        page = self._real.list_accounts(**kwargs)
        paths = self._paths()
        accounts = []
        for account in page['Accounts']:
            account = dict(account, Paths=[f'o-someotherorg/r-x/{account["Id"]}/', paths[account["Id"]]])
            if self._status_only:
                account.pop('State', None)
            accounts.append(account)
        out = {'Accounts': accounts}
        if page.get('NextToken'):
            out['NextToken'] = page['NextToken']
        return out

    def describe_organizational_unit(self, **kwargs):
        self.describe_ou_calls.append(kwargs['OrganizationalUnitId'])
        return self._real.describe_organizational_unit(**kwargs)


class TestSnapshotByTreeWalk:
    def test_three_nested_levels_and_every_account_with_its_path(self, org, sleeps):
        snapshot = directory_of(org.client, sleeps).snapshot({})
        assert snapshot.org_id == org.org_id and snapshot.root_id == org.root_id and snapshot.feature_set == 'ALL'
        assert snapshot.management_account_id == org.management_id and snapshot.used_paths is False
        assert len(snapshot.accounts) == 29                                   # 28 members and the management account
        by_id = {a.account_id: a for a in snapshot.accounts}
        for account_id in org.under(org.deep):
            assert by_id[account_id].ou_path == (org.prod, org.payments, org.deep)
            assert by_id[account_id].parent_id == org.deep
        for account_id in org.under(org.prod):
            assert by_id[account_id].ou_path == (org.prod,)
        for account_id in org.under(org.root_id) + [org.management_id]:
            assert by_id[account_id].ou_path == () and by_id[account_id].parent_id == org.root_id
        assert snapshot.ou_names == {org.prod: 'Production', org.dev: 'Development', org.payments: 'Payments', org.deep: 'Deep'}
        assert snapshot.ou_parents == {org.prod: org.root_id, org.dev: org.root_id, org.payments: org.prod,
                                       org.deep: org.payments}
        assert snapshot.ou_names_pending == 0

    def test_the_listing_is_read_in_pages_of_twenty_and_paced(self, org, sleeps):
        snapshot = directory_of(org.client, sleeps, pace_seconds=0.15).snapshot({})
        assert len(snapshot.accounts) == 29
        assert 0.15 in sleeps.calls                                            # a pause between the two ListAccounts pages

    def test_states_follow_the_account(self, org, sleeps):
        suspended, closing = org.under(org.prod)[0], org.under(org.dev)[0]
        org.suspend(suspended)
        org.set_state(closing, 'PENDING_CLOSURE')
        states = {a.account_id: a.state for a in directory_of(org.client, sleeps).snapshot({}).accounts}
        assert states[suspended] == 'SUSPENDED' and states[closing] == 'PENDING_CLOSURE'
        assert states[org.under(org.deep)[0]] == 'ACTIVE'

    def test_an_account_the_walk_does_not_reach_fails_the_listing_instead_of_guessing_a_place(self, org, sleeps):
        class Extra(PathsClient):
            def list_accounts(self, **kwargs):
                page = self._real.list_accounts(**kwargs)
                page['Accounts'].append({'Id': '999999999999', 'Name': 'ghost', 'State': 'ACTIVE'})
                return page
        from accounts.org_discovery import OrgIncomplete
        with pytest.raises(OrgIncomplete):
            directory_of(Extra(org.client, org), sleeps).snapshot({})


class TestSnapshotByPaths:
    def test_paths_give_the_same_places_as_the_walk_and_the_entry_of_this_organization_is_used(self, org, sleeps):
        stub = PathsClient(org.client, org)
        snapshot = directory_of(stub, sleeps).snapshot({})
        assert snapshot.used_paths is True
        by_id = {a.account_id: a for a in snapshot.accounts}
        assert by_id[org.under(org.deep)[0]].ou_path == (org.prod, org.payments, org.deep)
        assert by_id[org.management_id].ou_path == () and by_id[org.management_id].parent_id == org.root_id
        assert snapshot.ou_parents[org.deep] == org.payments and snapshot.ou_parents[org.prod] == org.root_id

    def test_names_come_from_describe_organizational_unit_and_known_names_cost_no_call(self, org, sleeps):
        stub = PathsClient(org.client, org)
        directory_of(stub, sleeps).snapshot({})
        assert sorted(stub.describe_ou_calls) == sorted([org.prod, org.dev, org.payments, org.deep])
        again = PathsClient(org.client, org)
        known = {org.prod: 'Prod (stored)', org.dev: 'Dev', org.payments: 'Pay', org.deep: 'D'}
        snapshot = directory_of(again, sleeps).snapshot(known)
        assert again.describe_ou_calls == []
        assert snapshot.ou_names[org.prod] == 'Prod (stored)'

    def test_name_lookups_are_capped_and_the_rest_keep_their_id(self, org, sleeps):
        stub = PathsClient(org.client, org)
        snapshot = directory_of(stub, sleeps).snapshot({}, max_name_lookups=1)
        assert len(stub.describe_ou_calls) == 1 and snapshot.ou_names_pending == 3
        assert sum(1 for k, v in snapshot.ou_names.items() if k == v) == 3
        assert 0.2 in sleeps.calls                                              # five lookups a second

    def test_a_failed_name_lookup_keeps_the_id_and_is_counted(self, org, sleeps):
        class Failing(PathsClient):
            def describe_organizational_unit(self, **kwargs):
                raise client_error('AccessDeniedException', 'DescribeOrganizationalUnit')
        snapshot = directory_of(Failing(org.client, org), sleeps).snapshot({})
        assert snapshot.ou_names_pending == 4 and all(k == v for k, v in snapshot.ou_names.items())

    def test_an_empty_page_that_carries_a_token_does_not_end_the_listing(self, org, sleeps):
        stub = PathsClient(org.client, org, empty_page_first=True)
        snapshot = directory_of(stub, sleeps).snapshot({})
        assert stub.list_accounts_calls >= 2 and len(snapshot.accounts) > 0

    def test_state_falls_back_to_the_retired_status_only_when_it_is_absent(self, org, sleeps):
        snapshot = directory_of(PathsClient(org.client, org, status_only=True), sleeps).snapshot({})
        assert {a.state for a in snapshot.accounts} == {'ACTIVE'}


class TestThrottlingAndDeadline:
    class Flaky:
        def __init__(self, failures, code='TooManyRequestsException'):
            self.failures, self.code, self.calls = failures, code, 0

        def describe_organization(self):
            self.calls += 1
            if self.calls <= self.failures:
                raise client_error(self.code, 'DescribeOrganization')
            return {'Organization': {'Id': 'o-abcdefghij', 'FeatureSet': 'ALL', 'ManagementAccountId': '111111111111'}}

    def test_a_throttled_call_backs_off_with_jitter_and_then_succeeds(self, sleeps):
        flaky = self.Flaky(2)
        directory = OrganizationsDirectory(flaky, sleep=sleeps, jitter=lambda: 0.25)
        assert directory.describe() == {'org_id': 'o-abcdefghij', 'management_account_id': '111111111111', 'feature_set': 'ALL'}
        assert sleeps.calls == [1.25, 2.25] and flaky.calls == 3

    def test_the_backoff_is_capped_at_sixteen_seconds_and_the_attempts_are_bounded(self, sleeps):
        flaky = self.Flaky(100)
        directory = OrganizationsDirectory(flaky, sleep=sleeps, jitter=lambda: 0.0, max_throttle_retries=6)
        with pytest.raises(OrgThrottled):
            directory.describe()
        assert sleeps.calls == [1, 2, 4, 8, 16, 16] and flaky.calls == 7

    def test_every_call_checks_the_deadline(self, org, sleeps):
        clock = FakeClock(100.0)

        class Slow(PathsClient):
            def list_accounts(self, **kwargs):
                clock.now += 4
                return self._real.list_accounts(**kwargs)

        directory = OrganizationsDirectory(Slow(org.client, org), sleep=sleeps, monotonic=clock, deadline=106.0)
        with pytest.raises(OrgDeadline) as caught:
            directory.snapshot({})
        assert caught.value.code == 'timed_out' and 'longer than expected' in caught.value.message

    def test_the_tree_walk_is_paced_on_every_call_not_only_between_pages(self, org, sleeps):
        """ListAccountsForParent and ListOrganizationalUnitsForParent allow 5 calls a second: the walk makes two calls for
        every OU and, with one page each, used to make them back to back."""
        directory = directory_of(org.client, sleeps, pace_seconds=0.15)
        snapshot = directory.snapshot({})

        assert snapshot.used_paths is False
        walk_pauses = [c for c in sleeps.calls if c >= 0.2]
        units = len(snapshot.ou_names)
        assert len(walk_pauses) >= 2 * (units + 1)                    # the root and every OU: accounts, then units
        assert set(walk_pauses) == {0.2}

    def test_a_directory_with_pacing_off_does_not_pace_the_walk(self, org, sleeps):
        directory_of(org.client, sleeps, pace_seconds=0).snapshot({})

        assert [c for c in sleeps.calls if c >= 0.2] == []

    def test_a_deadline_ends_a_large_walk_cleanly_and_a_small_one_finishes(self, org, sleeps):
        clock = FakeClock(100.0)

        class Slow:
            """Moto's client with every ListAccountsForParent costing five seconds: the walk of a big organization."""

            def __init__(self, real):
                self._real = real

            def __getattr__(self, name):
                return getattr(self._real, name)

            def list_accounts_for_parent(self, **kwargs):
                clock.now += 5
                return self._real.list_accounts_for_parent(**kwargs)

        small = OrganizationsDirectory(Slow(org.client), sleep=sleeps, monotonic=clock, deadline=10 ** 6, pace_seconds=0)
        assert small.snapshot({}).used_paths is False
        clock.now = 100.0
        tight = OrganizationsDirectory(Slow(org.client), sleep=sleeps, monotonic=clock, deadline=112.0, pace_seconds=0)
        with pytest.raises(OrgDeadline):
            tight.snapshot({})

    def test_the_deadline_can_be_set_after_the_directory_was_built(self, org, sleeps):
        clock = FakeClock(100.0)
        directory = OrganizationsDirectory(org.client, sleep=sleeps, monotonic=clock, pace_seconds=0)
        assert directory.remaining() is None
        directory.set_deadline(130.0)
        assert directory.remaining() == 30.0
        clock.now = 131.0
        with pytest.raises(OrgDeadline):
            directory.describe()

    def test_denied_list_access_and_a_missing_organization_have_their_own_errors(self, sleeps):
        class Denied:
            def list_accounts(self, **kwargs):
                raise client_error('AccessDeniedException', 'ListAccounts')

            def describe_organization(self):
                raise client_error('AWSOrganizationsNotInUseException', 'DescribeOrganization')

        directory = directory_of(Denied(), sleeps)
        with pytest.raises(OrgListDenied) as caught:
            directory.check_list_access()
        assert 'neither the management account nor a delegated administrator' in caught.value.message
        assert 'Delegated administrators' in caught.value.message
        with pytest.raises(OrgNotInUse) as missing:
            directory.describe()
        assert missing.value.message == 'The discovery account is not in an organization.'

    def test_a_denied_describe_is_a_policy_problem_not_a_delegation_problem(self, sleeps):
        class Denied:
            def describe_organization(self):
                raise client_error('AccessDeniedException', 'DescribeOrganization')

        with pytest.raises(OrgReadDenied):
            directory_of(Denied(), sleeps).describe()

    def test_any_other_error_is_a_safe_generic_failure(self, sleeps):
        class Broken:
            def describe_organization(self):
                raise client_error('InternalServerException', 'DescribeOrganization')

        with pytest.raises(OrgDiscoveryError) as caught:
            directory_of(Broken(), sleeps).describe()
        assert 'InternalServer' not in caught.value.message and caught.value.code == 'unavailable'


# --------------------------------------------------------------------------------- the client of the reader role

class FakeSession:
    instances = []

    def __init__(self):
        self.client_calls = []
        FakeSession.instances.append(self)

    def client(self, service, **kwargs):
        self.client_calls.append((service, kwargs))
        return SimpleNamespace(service=service, kwargs=kwargs)


class ReaderSts:
    def __init__(self, fail_with=None):
        self.calls = []
        self.fail_with = fail_with

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_with:
            raise self.fail_with
        return {'Credentials': {'AccessKeyId': 'ASIAREADER', 'SecretAccessKey': 'secret', 'SessionToken': 'token'}}  # pragma: allowlist secret


@pytest.fixture
def reader(registry, aws):
    FakeSession.instances = []
    aws.ssm.put_parameter(Name=f'{SSM_PREFIX}/accounts/o-aaaaaaaaaa/external-id', Value='org-wide-external-id-1',
                          Type='SecureString')
    item = {'org_id': 'o-aaaaaaaaaa', 'discovery_account_id': '444455556666',
            'discovery_role_arn': 'arn:aws:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole',
            'external_id_param': f'{SSM_PREFIX}/accounts/o-aaaaaaaaaa/external-id'}
    return item


class TestDiscoveryClient:
    def test_the_reader_role_is_assumed_with_the_organization_external_id_and_the_actor_tags(self, registry, reader):
        sts = ReaderSts()
        ctx = make_ctx('system:org-sync', ['quota-approvers'], 'corr-sync-0001')
        client = discovery_client(reader, registry=registry, sts=sts, ctx=ctx, session_factory=FakeSession)
        [call] = sts.calls
        assert call == {'RoleArn': 'arn:aws:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole', 'RoleSessionName': 'qs-orgsync',
                        'ExternalId': 'org-wide-external-id-1', 'DurationSeconds': 3600,
                        'Tags': [{'Key': 'qs-actor', 'Value': 'system:org-sync'},
                                 {'Key': 'qs-correlation', 'Value': 'corr-sync-0001'}]}
        assert client.service == 'organizations' and client.kwargs['region_name'] == ORGANIZATIONS_REGION
        assert client.kwargs['aws_access_key_id'] == 'ASIAREADER' and client.kwargs['config'] is SYNC_CONFIG
        assert total_attempts(SYNC_CONFIG) == 9 and SYNC_CONFIG.read_timeout == 15 and SYNC_CONFIG.connect_timeout == 3

    def test_an_interactive_call_uses_the_short_timeouts_and_a_session_named_after_the_user(self, registry, reader):
        sts = ReaderSts()
        client = discovery_client(reader, registry=registry, sts=sts, ctx=make_ctx('3f2c9a10-aaaa-bbbb-cccc-1234567890ab'),
                                  interactive=True, session_factory=FakeSession)
        assert sts.calls[0]['RoleSessionName'] == 'qs-3f2c9a10-aaaa-bbbb-c'
        assert client.kwargs['config'] is INTERACTIVE_CONFIG
        assert (total_attempts(INTERACTIVE_CONFIG), INTERACTIVE_CONFIG.read_timeout) == (3, 5)

    def test_hub_direct_discovery_uses_the_process_credentials_and_assumes_nothing(self, registry):
        sts = ReaderSts()
        item = {'org_id': 'o-aaaaaaaaaa', 'discovery_account_id': 'self', 'discovery_role_arn': ''}
        client = discovery_client(item, registry=registry, sts=sts, ctx=make_ctx('u'), session_factory=FakeSession)
        assert sts.calls == [] and 'aws_access_key_id' not in client.kwargs and client.service == 'organizations'

    def test_every_call_builds_a_session_of_its_own_and_none_is_kept(self, registry, reader):
        sts = ReaderSts()
        for _ in range(2):
            discovery_client(reader, registry=registry, sts=sts, ctx=make_ctx('u'), session_factory=FakeSession)
        assert len(FakeSession.instances) == 2 and all(len(s.client_calls) == 1 for s in FakeSession.instances)

    @pytest.mark.parametrize('code', ['AccessDenied', 'NoSuchEntity'])
    def test_a_role_that_cannot_be_assumed_is_a_safe_error_and_forgets_the_cached_external_id(self, registry, reader, code):
        registry.external_id_for_param(reader['external_id_param'])           # cached
        sts = ReaderSts(fail_with=client_error(code, 'AssumeRole'))
        with pytest.raises(OrgRoleUnavailable) as caught:
            discovery_client(reader, registry=registry, sts=sts, ctx=make_ctx('u'), session_factory=FakeSession)
        assert 'onboarding stack is deployed' in caught.value.message and 'arn:' not in caught.value.message
        assert reader['external_id_param'] not in registry._external_ids

    def test_throttling_of_assume_role_is_a_generic_failure(self, registry, reader):
        with pytest.raises(OrgDiscoveryError) as caught:
            discovery_client(reader, registry=registry, sts=ReaderSts(fail_with=client_error('Throttling')),
                             ctx=make_ctx('u'), session_factory=FakeSession)
        assert not isinstance(caught.value, OrgRoleUnavailable)

    def test_a_missing_external_id_is_its_own_error(self, registry, reader, aws):
        aws.ssm.delete_parameter(Name=reader['external_id_param'])
        with pytest.raises(OrgExternalIdUnavailable):
            discovery_client(reader, registry=registry, sts=ReaderSts(), ctx=make_ctx('u'), session_factory=FakeSession)

    def test_the_real_client_builds_without_a_network_call(self, registry, reader):
        client = discovery_client(reader, registry=registry, sts=ReaderSts(), ctx=make_ctx('u'))
        assert client.meta.endpoint_url == 'https://organizations.us-east-1.amazonaws.com'   # the global endpoint
        assert client.meta.service_model.service_name == 'organizations'
