# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Registry: authorization matrix, registration, removal, verification."""

import pytest

from accounts.models import AccountAccessError, AccountForbidden, AccountNotFound, NOT_AVAILABLE_REASON
from accounts.registry import AccountRegistry
from .conftest import (APPROVER, HUB_ID, MEMBER, ORG_A, OTHER_ID, OUTSIDER, SELF, SPOKE_ID, SSM_PREFIX, FakeSts,
                       make_ctx, member_item, register)


def ids(views):
    return [v.account_id for v in views]


class TestAuthorizationMatrix:
    @pytest.fixture(autouse=True)
    def two_accounts(self, registry):
        register(registry, SPOKE_ID, 'Team A prod', allowed_groups=['team-a'])
        register(registry, OTHER_ID, 'Team B prod', allowed_groups=['team-b'])

    def test_approver_sees_hub_and_every_registered_account(self, registry):
        assert ids(registry.list_accessible(APPROVER)) == [SELF, SPOKE_ID, OTHER_ID]

    def test_group_member_sees_hub_and_only_their_group_accounts(self, registry):
        assert ids(registry.list_accessible(MEMBER)) == [SELF, SPOKE_ID]

    def test_outsider_sees_only_the_hub(self, registry):
        assert ids(registry.list_accessible(OUTSIDER)) == [SELF]

    def test_missing_context_sees_only_the_hub(self, registry):
        assert ids(registry.list_accessible(None)) == [SELF]

    def test_get_allows_member_and_approver_but_refuses_outsider(self, registry):
        assert registry.get(MEMBER, SPOKE_ID).alias == 'Team A prod'
        assert registry.get(APPROVER, OTHER_ID).alias == 'Team B prod'
        with pytest.raises(AccountForbidden):
            registry.get(OUTSIDER, SPOKE_ID)
        with pytest.raises(AccountForbidden):
            registry.get(MEMBER, OTHER_ID)

    def test_unregistered_id_is_refused_for_everyone_including_approvers(self, registry):
        for ctx in (APPROVER, MEMBER, OUTSIDER):
            with pytest.raises(AccountNotFound):
                registry.get(ctx, '999999999999')

    def test_malformed_id_is_not_found(self, registry):
        with pytest.raises(AccountNotFound):
            registry.get(APPROVER, 'not-an-account')

    def test_unknown_and_forbidden_look_identical_to_the_caller(self, registry):
        with pytest.raises(AccountAccessError) as unknown:
            registry.get(OUTSIDER, '999999999999')
        with pytest.raises(AccountAccessError) as forbidden:
            registry.get(OUTSIDER, SPOKE_ID)
        assert unknown.value.reason == forbidden.value.reason == NOT_AVAILABLE_REASON

    def test_empty_id_and_hub_id_resolve_to_the_hub_for_anyone(self, registry):
        assert registry.get(OUTSIDER, '').is_hub
        assert registry.get(OUTSIDER, SELF).is_hub and registry.get(OUTSIDER, SELF).alias == 'This account'

    def test_the_hubs_real_id_is_not_the_hub(self, registry):
        # An unregistered id is refused even when it is the hub's own: only '' and 'self' mean the hub.
        with pytest.raises(AccountNotFound):
            registry.get(APPROVER, HUB_ID)

    def test_fleet_scanner_system_caller_sees_all_registered_accounts(self, registry):
        assert ids(registry.list_accessible(make_ctx('system:fleet-scan'))) == [SELF, SPOKE_ID, OTHER_ID]

    def test_custom_approver_group_from_env(self, registry, monkeypatch):
        monkeypatch.setenv('INCREASE_APPROVER_GROUP', 'ops-leads')
        assert ids(registry.list_accessible(make_ctx('x', ['ops-leads']))) == [SELF, SPOKE_ID, OTHER_ID]
        assert ids(registry.list_accessible(APPROVER)) == [SELF]

    def test_public_view_hides_role_and_parameter_names(self, registry):
        view = registry.list_accessible(MEMBER)[1].public()
        assert set(view) == {'account_id', 'alias', 'regions', 'status', 'last_verified_at', 'is_hub'}


class TestRegister:
    def test_only_approvers_register(self, registry):
        for ctx in (MEMBER, OUTSIDER, None):
            with pytest.raises(AccountForbidden):
                registry.register(ctx, SPOKE_ID, alias='x')

    def test_creates_item_ssm_parameter_and_returns_external_id_once(self, registry, aws):
        result = register(registry)
        assert result.created and result.external_id and len(result.external_id) == 32
        stored = aws.ssm.get_parameter(Name=f'{SSM_PREFIX}/accounts/{SPOKE_ID}/external-id', WithDecryption=True)
        assert stored['Parameter']['Value'] == result.external_id
        assert stored['Parameter']['Type'] == 'SecureString'
        item = aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{SPOKE_ID}'})['Item']
        assert item['role_arn'] == f'arn:aws:iam::{SPOKE_ID}:role/MultiAccountQuotaAgentSpokeRole'
        assert item['regions'] == ['us-east-1', 'eu-west-1'] and item['status'] == 'active'
        assert item['external_id_param'].endswith('/external-id')
        assert result.external_id not in str(item)

    def test_caller_supplied_external_id_is_stored_and_echoed_in_the_deploy_command(self, registry, aws):
        supplied = 'Org-Wide.Stackset:Id/2026'
        result = register(registry, external_id=supplied)
        stored = aws.ssm.get_parameter(Name=f'{SSM_PREFIX}/accounts/{SPOKE_ID}/external-id', WithDecryption=True)
        assert stored['Parameter']['Value'] == supplied and result.external_id == supplied
        assert f'ExternalId={supplied}' in result.deploy_command

    def test_an_account_with_the_hubs_id_can_be_registered_as_a_spoke(self, registry, aws):
        result = register(registry, HUB_ID, 'Same-account spoke')
        assert result.created and result.account.account_id == HUB_ID and not result.account.is_hub
        assert result.account.role_arn == f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentSpokeRole'
        listed = ids(registry.list_accessible(APPROVER))
        assert listed == [SELF, HUB_ID]  # the hub entry first, the registered entry after

    def test_listing_uses_a_query_never_a_scan(self, registry, aws, monkeypatch):
        register(registry)
        table = registry._table()
        monkeypatch.setattr(type(table.meta.client), 'scan',
                            lambda *a, **k: pytest.fail('the registry must not scan the table'), raising=False)
        assert ids(registry.list_accessible(APPROVER)) == [SELF, SPOKE_ID]

    def test_deploy_command_names_hub_role_and_external_id(self, registry):
        result = register(registry)
        assert 'aws cloudformation deploy' in result.deploy_command
        assert f'HubAccountId={HUB_ID}' in result.deploy_command
        assert 'HubAgentRoleArn=arn:aws:iam::111111111111:role/MultiAccountQuotaAgentRole' in result.deploy_command
        assert f'ExternalId={result.external_id}' in result.deploy_command

    def test_deploy_command_names_the_template_of_the_solution_when_no_url_is_set(self, registry):
        command = register(registry).deploy_command
        assert command.startswith('aws cloudformation deploy --stack-name multi-account-quota-agent-spoke --template-file spoke/multi-account-quota-agent-spoke.template.yaml ')
        assert 'curl' not in command

    def test_deploy_command_trusts_the_scheduled_scanner_when_configured(self, aws, clock, monkeypatch):
        monkeypatch.setenv('HUB_SCANNER_ROLE_ARN', 'arn:aws:iam::111111111111:role/MultiAccountQuotaAgentScannerRole')
        result = register(AccountRegistry(clock=clock, sts_client=FakeSts(clock)))
        assert 'HubScannerRoleArn=arn:aws:iam::111111111111:role/MultiAccountQuotaAgentScannerRole' in result.deploy_command

    def test_deploy_command_omits_the_scanner_parameter_when_not_configured(self, registry):
        assert 'HubScannerRoleArn' not in register(registry).deploy_command

    def test_template_url_switches_to_download_then_deploy(self, aws, clock, monkeypatch):
        monkeypatch.setenv('SPOKE_TEMPLATE_URL', 'https://example.com/spoke.yaml')
        reg = AccountRegistry(clock=clock, sts_client=FakeSts(clock))
        result = register(reg)
        assert result.spoke_template_url == 'https://example.com/spoke.yaml'
        assert result.deploy_command.startswith('curl -sSfo multi-account-quota-agent-spoke.template.yaml https://example.com/spoke.yaml &&')
        # the downloaded file is in the working directory, so the deploy step names it without a folder
        assert ' && aws cloudformation deploy --stack-name multi-account-quota-agent-spoke --template-file multi-account-quota-agent-spoke.template.yaml ' in result.deploy_command

    def test_update_keeps_external_id_unless_rotated(self, registry, aws):
        first = register(registry)
        again = register(registry, alias='Renamed')
        assert not again.created and again.external_id is None and again.deploy_command is None
        assert again.account.alias == 'Renamed' and again.account.created_by == APPROVER.actor.sub
        stored = aws.ssm.get_parameter(Name=f'{SSM_PREFIX}/accounts/{SPOKE_ID}/external-id', WithDecryption=True)
        assert stored['Parameter']['Value'] == first.external_id
        rotated = register(registry, rotate_external_id=True)
        assert rotated.external_id and rotated.external_id != first.external_id
        stored = aws.ssm.get_parameter(Name=f'{SSM_PREFIX}/accounts/{SPOKE_ID}/external-id', WithDecryption=True)
        assert stored['Parameter']['Value'] == rotated.external_id

    @pytest.mark.parametrize('kwargs', [
        {'account_id': '123'},
        {'alias': ''},
        {'alias': 'x' * 65},
        {'regions': ['not a region']},
        {'regions': ['us-east-1; rm -rf']},
        {'allowed_groups': ['bad group!']},
        {'role_arn': 'arn:aws:iam::999999999999:role/Other'},
        {'role_arn': 'arn:aws:s3:::bucket'},
        {'external_id': 'short'},
        {'external_id': 'x' * 65},
        {'external_id': 'has spaces in it, so no'},
    ])
    def test_validation_rejects_bad_input(self, registry, kwargs):
        args = {'account_id': SPOKE_ID, 'alias': 'ok'}
        args.update(kwargs)
        account_id = args.pop('account_id')
        with pytest.raises(ValueError):
            registry.register(APPROVER, account_id, **args)

    def test_custom_role_arn_in_the_same_account_is_accepted(self, registry):
        arn = f'arn:aws:iam::{SPOKE_ID}:role/path/CustomRole'
        assert register(registry, role_arn=arn).account.role_arn == arn

    def test_default_regions_is_the_hub_region(self, registry):
        assert registry.register(APPROVER, SPOKE_ID, alias='x').account.regions == ('us-east-1',)

    def test_listing_handles_more_than_one_batch_of_accounts(self, registry):
        for n in range(105):
            registry.register(APPROVER, f'{400000000000 + n}', alias=f'a{n:03d}')
        assert len(registry.list_accessible(APPROVER)) == 106


class TestRemove:
    def test_only_approvers_remove(self, registry):
        register(registry)
        with pytest.raises(AccountForbidden):
            registry.remove(MEMBER, SPOKE_ID)

    def test_remove_deletes_item_and_parameter(self, registry, aws):
        register(registry)
        removed = []
        registry.add_removal_listener(removed.append)
        assert registry.remove(APPROVER, SPOKE_ID) is True
        assert removed == [SPOKE_ID]
        assert aws.ddb.Table('qs-state').scan()['Items'] == []
        assert aws.ssm.describe_parameters()['Parameters'] == []
        assert ids(registry.list_accessible(APPROVER)) == [SELF]
        with pytest.raises(AccountNotFound):
            registry.get(APPROVER, SPOKE_ID)

    def test_removing_an_unknown_account_returns_false(self, registry):
        assert registry.remove(APPROVER, SPOKE_ID) is False

    def test_mark_status_never_recreates_a_removed_account(self, registry, aws):
        register(registry)
        registry.remove(APPROVER, SPOKE_ID)
        registry.mark_status(SPOKE_ID, 'error', error='late failure')
        assert aws.ddb.Table('qs-state').scan()['Items'] == []


class TestVerify:
    class FakeFactory:
        def __init__(self, account=SPOKE_ID, fail=None):
            self.account, self.fail, self.calls = account, fail, []

        def client_for_account(self, view, service, region, *, ctx=None, fresh=False):
            self.calls.append((service, region, fresh))
            if self.fail:
                raise self.fail
            account = self.account

            class Client:
                def get_caller_identity(self):
                    return {'Account': account, 'Arn': f'arn:aws:sts::{account}:assumed-role/R/s'}

                def list_services(self, **kwargs):
                    return {'Services': []}
            return Client()

    def test_success_marks_active_and_records_time(self, registry):
        register(registry)
        registry.mark_status(SPOKE_ID, 'error', error='old')
        result = registry.verify(APPROVER, SPOKE_ID, factory=self.FakeFactory())
        assert result.ok and result.status == 'active' and result.regions_checked == ('us-east-1',)
        view = registry.get(APPROVER, SPOKE_ID)
        assert view.status == 'active' and view.last_verified_at and view.last_error == ''

    def test_assume_failure_marks_error_and_returns_reason(self, registry):
        register(registry)
        failing = self.FakeFactory(fail=AccountAccessError(SPOKE_ID, 'trust policy mismatch'))
        result = registry.verify(APPROVER, SPOKE_ID, factory=failing)
        assert not result.ok and result.error == 'trust policy mismatch'
        assert registry.get(APPROVER, SPOKE_ID).status == 'error'

    def test_role_in_a_different_account_fails(self, registry):
        register(registry)
        result = registry.verify(APPROVER, SPOKE_ID, factory=self.FakeFactory(account=OTHER_ID))
        assert not result.ok and 'different account' in result.error

    def test_non_approver_cannot_verify(self, registry):
        register(registry)
        with pytest.raises(AccountForbidden):
            registry.verify(MEMBER, SPOKE_ID, factory=self.FakeFactory())

    def test_verifying_the_hub_reports_the_caller_identity(self, registry):
        result = registry.verify(APPROVER, SELF)
        assert result.ok and result.identity_arn.endswith('MultiAccountQuotaAgentRole/fn')


class TestHubRegions:
    def test_hub_view_regions_follow_scan_regions(self, registry, monkeypatch):
        monkeypatch.setenv('SCAN_REGIONS', 'us-east-1, eu-west-1')
        assert registry.hub_view().regions == ('us-east-1', 'eu-west-1')

    def test_hub_view_regions_default_to_the_stack_region(self, registry, monkeypatch):
        monkeypatch.delenv('SCAN_REGIONS', raising=False)
        assert registry.hub_view().regions == ('us-east-1',)


# ------------------------------------------------------------------------------------ statuses of members


class TestMemberStatuses:
    @pytest.fixture(autouse=True)
    def organizations_on(self, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_A)

    def test_a_successful_verify_makes_a_pending_member_active_and_clears_its_failure_record(self, registry, put_item, aws):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='pending_role', last_error='old', verify_failures=3,
                             next_verify_after=2_000_000))
        result = registry.verify(APPROVER, SPOKE_ID, factory=TestVerify.FakeFactory())
        item = aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{SPOKE_ID}'})['Item']
        assert result.ok and result.status == 'active' and item['status'] == 'active' and item['last_verified_at']
        assert item['last_error'] == '' and 'verify_failures' not in item and 'next_verify_after' not in item

    def test_a_failed_verify_keeps_a_pending_member_pending_and_counts_the_failure(self, registry, put_item, aws, clock):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='pending_role'))
        failing = TestVerify.FakeFactory(fail=AccountAccessError(SPOKE_ID, 'trust policy mismatch'))
        result = registry.verify(APPROVER, SPOKE_ID, factory=failing)
        item = aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{SPOKE_ID}'})['Item']
        assert not result.ok and result.status == 'pending_role' and result.error == 'trust policy mismatch'
        assert item['status'] == 'pending_role' and item['last_error'] == 'trust policy mismatch'
        assert item['verify_failures'] == 1 and item['next_verify_after'] == int(clock.now) + 1800

    def test_a_failed_verify_marks_an_active_member_error_but_never_overwrites_a_disabled_one(self, registry, put_item, aws):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='active'))
        failing = TestVerify.FakeFactory(fail=AccountAccessError(SPOKE_ID, 'denied'))
        assert registry.verify(APPROVER, SPOKE_ID, factory=failing).status == 'error'
        registry.mark_status(SPOKE_ID, 'disabled')
        stale = member_item(SPOKE_ID, 'm', org_id=ORG_A, status='active')
        registry._views[SPOKE_ID] = (10 ** 12, registry._to_view(stale))              # a stale view that still says active
        assert registry.verify(APPROVER, SPOKE_ID, factory=failing).status == 'error'
        stored = aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#{SPOKE_ID}'})['Item']
        assert stored['status'] == 'disabled'

    def test_verify_refuses_a_disabled_account_without_touching_anything(self, registry, put_item, aws, member_writes):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='disabled', disabled_reason='org_excluded'))
        del member_writes[:]
        result = registry.verify(APPROVER, SPOKE_ID, factory=TestVerify.FakeFactory())
        assert not result.ok and result.status == 'disabled' and result.error == 'This account is disabled.'
        assert member_writes == []

    def test_verify_refuses_a_member_whose_organization_is_no_longer_allowed(self, registry, put_item, monkeypatch):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='active'))
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', 'o-zzzzzzzzzz')
        assert registry.verify(APPROVER, SPOKE_ID, factory=TestVerify.FakeFactory()).error == 'This account is disabled.'

    def test_verify_makes_the_new_status_visible_in_the_listing_at_once(self, registry, put_item):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='pending_role'))
        assert registry.list_accessible(APPROVER)[1].status == 'pending_role'
        registry.verify(APPROVER, SPOKE_ID, factory=TestVerify.FakeFactory())
        assert registry.list_accessible(APPROVER)[1].status == 'active'

    def test_mark_status_with_expected_from_is_a_compare_and_set(self, registry, put_item):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='disabled'))
        registry.mark_status(SPOKE_ID, 'active', expected_from=('pending_role', 'error'))
        assert registry.get(APPROVER, SPOKE_ID).status == 'disabled'
        registry.mark_status(SPOKE_ID, 'active', expected_from=('disabled',))
        assert registry.get(APPROVER, SPOKE_ID).status == 'active'

    def test_mark_status_accepts_pending_role_and_keeps_it_readable(self, registry, put_item):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='active'))
        registry.mark_status(SPOKE_ID, 'pending_role', error='AssumeRole AccessDenied')
        view = registry.get(APPROVER, SPOKE_ID)
        assert view.status == 'pending_role' and view.last_error == 'AssumeRole AccessDenied'

    def test_a_stored_pending_role_is_not_coerced_to_error(self, registry, put_item):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A, status='pending_role'))
        assert registry.get(APPROVER, SPOKE_ID).status == 'pending_role'
        put_item(member_item('333333333333', 'odd', org_id=ORG_A, status='weird'))
        assert registry.get(APPROVER, '333333333333').status == 'error'

    def test_mark_verify_failure_never_creates_an_item(self, registry, aws):
        registry.mark_verify_failure('999999999999', error='x')
        assert aws.ddb.Table('qs-state').scan()['Items'] == []


class TestOrganizationNames:
    @pytest.fixture(autouse=True)
    def organizations_on(self, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ORG_A)

    def test_an_unreadable_organization_item_costs_only_the_names(self, registry, put_item, aws, monkeypatch):
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A))
        monkeypatch.setattr(registry, '_org_directory', lambda: {})
        assert registry.accounts_summary(APPROVER)['organizations'][0]['alias'] == ORG_A

    def test_a_failing_read_of_the_organization_items_gives_ids_for_names(self, registry, put_item, monkeypatch):
        from botocore.exceptions import ClientError
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A))
        registry.invalidate_listing()
        table = registry._table()
        real_query = type(table.meta.client).query

        def failing(client, **kwargs):
            if kwargs.get('ExpressionAttributeValues', {}).get(':prefix') == 'ORG#':
                raise ClientError({'Error': {'Code': 'ProvisionedThroughputExceededException', 'Message': 'x'}}, 'Query')
            return real_query(client, **kwargs)

        monkeypatch.setattr(type(table.meta.client), 'query', failing)
        summary = registry.accounts_summary(APPROVER)
        assert summary['organizations'][0]['alias'] == ORG_A and summary['organizations'][0]['ous'] == [
            {'ou_id': 'ou-ab12-11111111', 'name': 'ou-ab12-11111111', 'accounts': 1}]

    def test_a_damaged_ou_tree_costs_only_the_names(self, registry, put_item, put_org, aws):
        put_org(ORG_A, 'Acme')
        aws.ddb.Table('qs-state').put_item(Item={'pk': 'REGISTRY', 'sk': f'ORGOU#{ORG_A}', 'org_id': ORG_A, 'tree': b'not zlib at all'})
        put_item(member_item(SPOKE_ID, 'm', org_id=ORG_A))
        organization = registry.accounts_summary(APPROVER)['organizations'][0]
        assert organization['alias'] == 'Acme' and organization['ous'][0]['name'] == organization['ous'][0]['ou_id']
