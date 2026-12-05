# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The organization registry: registration, the one-time external id, verify as data, visibility, removal, the lease."""

import json
import threading

import pytest
from botocore.exceptions import ClientError

from accounts.models import NOT_AVAILABLE_REASON, AccountForbidden, OrgManaged
from accounts.organizations import (
    MAX_ORGANIZATIONS, REQUIRED_FIELDS, SCAN_QUERIES_PER_ACCOUNT_REGION, OrganizationDeleting, OrganizationLimitReached,
    OrganizationNotAllowed, OrganizationNotFound, OrganizationRegistry, OrganizationsDisabled, OrganizationUnavailable,
    SyncInProgress,
)
from .conftest import APPROVER, HUB_ID, MEMBER, OUTSIDER, SPOKE_ID, SSM_PREFIX, ClientSession, FakeSts, member_item, org_body

HEX32 = r'^[0-9a-f]{32}$'


def param_of(org):
    return f'{SSM_PREFIX}/accounts/{org.org_id}/external-id'


def stored_id(aws, org):
    return aws.ssm.get_parameter(Name=param_of(org), WithDecryption=True)['Parameter']['Value']


def whole_table(aws):
    return json.dumps(aws.ddb.Table('qs-state').scan()['Items'], default=str)


class TestRegistration:
    def test_a_new_organization_is_saved_and_its_external_id_is_returned_once(self, orgs, org, aws):
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert result.created is True and result.sync_recommended is True
        assert len(result.external_id) == 32 and stored_id(aws, org) == result.external_id
        assert aws.ssm.get_parameter(Name=param_of(org))['Parameter']['Type'] == 'SecureString'
        view = result.organization
        assert view['org_id'] == org.org_id and view['alias'] == 'Acme'
        assert view['discovery'] == {'account_id': 'self', 'role_arn': '', 'kind': 'hub', 'is_management_account': False,
                                     'management_account_id': org.management_id}
        assert view['scope'] == {'include_ou_ids': [org.prod], 'exclude_ou_ids': [], 'exclude_account_ids': [],
                                 'include_management_account': False}
        assert view['defaults'] == {'regions': ['us-east-1'], 'allowed_groups': ['team-a']}
        assert view['sync']['status'] == 'never' and view['sync']['import_confirmed'] is False
        assert result.verify['ok'] is True and result.verify['management_account_id'] == org.management_id

    def test_external_id_is_returned_once_and_never_stored_in_the_table(self, orgs, org, aws):
        first = orgs.put(APPROVER, org.org_id, **org_body(org))
        again = orgs.put(APPROVER, org.org_id, **org_body(org, alias='Renamed'))
        assert again.created is False and again.external_id is None
        assert first.external_id not in whole_table(aws)
        assert first.external_id not in json.dumps(orgs.get(APPROVER, org.org_id))
        assert first.external_id not in json.dumps([orgs.list(APPROVER), orgs.ou_tree(APPROVER, org.org_id)])
        assert stored_id(aws, org) == first.external_id

    def test_an_update_replaces_the_configuration_and_keeps_the_sync_state_and_the_import_decision(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        orgs.acquire_lease(org.org_id, 'sync-0001', now=orgs._clock() - 5000, status='running', import_confirmed=True)
        aws.ddb.Table('qs-state').update_item(
            Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}, UpdateExpression='SET sync_status = :s, sync_lease_until = :z',
            ExpressionAttributeValues={':s': 'ok', ':z': 0})
        result = orgs.put(APPROVER, org.org_id, **org_body(org, alias='Renamed', include_ou_ids=[org.dev],
                                                           default_allowed_groups=[]))
        view = result.organization
        assert view['alias'] == 'Renamed' and view['scope']['include_ou_ids'] == [org.dev]
        assert view['defaults']['allowed_groups'] == []
        assert view['sync']['status'] == 'ok' and view['sync']['import_confirmed'] is True
        assert result.sync_recommended is True
        unchanged = orgs.put(APPROVER, org.org_id, **org_body(org, alias='Renamed', include_ou_ids=[org.dev],
                                                              default_allowed_groups=[]))
        assert unchanged.sync_recommended is False

    def test_a_caller_supplied_external_id_is_used_on_create_and_ignored_on_update(self, orgs, org, aws):
        supplied = 'Org-Wide.Stackset:Id/2026'
        result = orgs.put(APPROVER, org.org_id, **org_body(org, external_id=supplied))
        assert result.external_id == supplied and stored_id(aws, org) == supplied
        # The value the caller chose reaches SSM and the one response, and nothing else (a stored copy next to
        # external_id_param would make it readable by everything that can read the table).
        assert supplied not in whole_table(aws)
        assert supplied not in json.dumps(orgs.get(APPROVER, org.org_id))
        assert supplied not in json.dumps([orgs.list(APPROVER), orgs.ou_tree(APPROVER, org.org_id)])
        again = orgs.put(APPROVER, org.org_id, **org_body(org, external_id='A-different-valid-id-123'))
        assert again.external_id is None and stored_id(aws, org) == supplied
        assert supplied not in whole_table(aws) and 'A-different-valid-id-123' not in whole_table(aws)
        assert 'A-different-valid-id-123' not in json.dumps(again.organization)

    def test_concurrent_create_does_not_change_the_stored_external_id(self, orgs, org, aws):
        winner = orgs.put(APPROVER, org.org_id, **org_body(org))
        real_get = orgs.get_item
        calls = {'n': 0}

        def blind_first_read(org_id, consistent=True):
            calls['n'] += 1
            return None if calls['n'] == 1 else real_get(org_id, consistent=consistent)

        orgs.get_item = blind_first_read            # this caller read before the winner's write landed
        loser = orgs.put(APPROVER, org.org_id, **org_body(org, external_id='Loser-supplied-id-123456'))
        assert loser.created is False and loser.external_id is None
        assert stored_id(aws, org) == winner.external_id

    def test_two_threads_registering_together_leave_one_external_id(self, orgs, org, aws):
        barrier = threading.Barrier(2)
        original = orgs._ensure_parameter
        results = []

        def synced(*args, **kwargs):
            return original(*args, **kwargs)

        orgs._ensure_parameter = synced
        real_list = orgs.list_items

        def meet():
            barrier.wait(timeout=5)                       # both are past the existence check when they meet here
            return real_list()

        orgs.list_items = meet

        def register():
            try:
                results.append(orgs.put(APPROVER, org.org_id, **org_body(org)))
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion
                results.append(exc)

        threads = [threading.Thread(target=register) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        returned = [r.external_id for r in results if not isinstance(r, Exception) and r.external_id]
        assert len(returned) == 1 and stored_id(aws, org) == returned[0]
        assert not [r for r in results if isinstance(r, Exception)]

    def test_a_parameter_that_cannot_be_written_undoes_the_registration(self, orgs, org, aws, monkeypatch):
        denied = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'x'}}, 'PutParameter')

        def fail(**kwargs):
            raise denied

        monkeypatch.setattr(orgs._ssm(), 'put_parameter', fail)
        with pytest.raises(OrganizationUnavailable):
            orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.get_item(org.org_id) is None and whole_table(aws) == '[]'
        assert aws.ssm.describe_parameters()['Parameters'] == []

    def test_a_parameter_left_by_an_earlier_failure_is_overwritten_once(self, orgs, org, aws):
        aws.ssm.put_parameter(Name=param_of(org), Value='orphan-from-an-earlier-failure', Type='SecureString')
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert result.created and stored_id(aws, org) == result.external_id != 'orphan-from-an-earlier-failure'

    def test_an_update_finds_a_missing_parameter_and_returns_the_new_id_once(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        aws.ssm.delete_parameter(Name=param_of(org))
        repaired = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert repaired.created is False and repaired.external_id and stored_id(aws, org) == repaired.external_id

    def test_the_registry_cache_forgets_the_external_id_of_a_registration(self, orgs, org, registry):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        registry.external_id_for_param(param_of(org))
        assert param_of(org) in registry._external_ids
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert param_of(org) not in registry._external_ids

    def test_a_change_of_alias_shows_in_the_summaries_at_once(self, orgs, org, registry, put_item):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item('730000000001', 'm', org_id=org.org_id, ou_id=org.prod, ou_path=(org.prod,)))
        registry.invalidate_listing(all_views=True)                          # the item went in behind the registry's back
        assert registry.accounts_summary(APPROVER)['organizations'][0]['alias'] == 'Acme'
        assert registry.directory_summary(APPROVER, label_limit=0).organizations[0].alias == 'Acme'
        orgs.put(APPROVER, org.org_id, **org_body(org, alias='Renamed'))
        assert registry.accounts_summary(APPROVER)['organizations'][0]['alias'] == 'Renamed'
        assert registry.directory_summary(APPROVER, label_limit=0).organizations[0].alias == 'Renamed'


class TestValidation:
    @pytest.mark.parametrize('field', REQUIRED_FIELDS)
    def test_put_without_scope_is_rejected(self, orgs, org, aws, field):
        body = org_body(org)
        del body[field]
        with pytest.raises(ValueError, match=f'^{field} is required$'):
            orgs.put(APPROVER, org.org_id, **body)
        assert whole_table(aws) == '[]' and aws.ssm.describe_parameters()['Parameters'] == []

    @pytest.mark.parametrize('field', REQUIRED_FIELDS)
    def test_a_null_required_field_is_a_missing_field(self, orgs, org, field):
        with pytest.raises(ValueError, match=f'^{field} is required$'):
            orgs.put(APPROVER, org.org_id, **org_body(org, **{field: None}))

    def test_an_empty_include_list_is_rejected_and_the_whole_organization_is_spelled_out(self, orgs, org):
        with pytest.raises(ValueError, match='include_ou_ids must hold 1 to 100'):
            orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=[]))
        assert orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=['*'])).created
        assert orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=[org.root_id])).organization['scope'][
            'include_ou_ids'] == [org.root_id]

    @pytest.mark.parametrize('include', [
        ['ou-ab12-11111111', 'r-ab12'], ['r-ab12', 'r-cd34'], ['*', 'ou-ab12-11111111'], ['not-an-id'], ['OU-AB12-11111111'],
        [123], 'ou-ab12-11111111', ['ou-ab12-11111111'] * 0, [f'ou-ab12-{n:08d}' for n in range(101)],
    ])
    def test_include_must_be_ou_ids_one_root_or_the_wildcard(self, orgs, org, include):
        with pytest.raises(ValueError):
            orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=include))

    @pytest.mark.parametrize('overrides', [
        {'alias': ''}, {'alias': 'x' * 65}, {'alias': '<script>'}, {'alias': 5},
        {'discovery_account_id': '123'}, {'discovery_account_id': 'SELF'},
        {'exclude_ou_ids': ['r-ab12']}, {'exclude_ou_ids': ['ou-ab12-11111111'] * 101 and
                                         [f'ou-ab12-{n:08d}' for n in range(101)]},
        {'exclude_account_ids': ['12345']}, {'exclude_account_ids': [f'{n:012d}' for n in range(501)]},
        {'include_management_account': 'yes'}, {'default_regions': []}, {'default_regions': ['mars-1']},
        {'default_regions': [f'us-east-{n}' for n in range(31)]},
        {'default_allowed_groups': ['bad group']}, {'default_allowed_groups': [f'g{n}' for n in range(21)]},
        {'sync_enabled': 'true'}, {'external_id': 'short'}, {'external_id': 'has spaces in it, so no'},
        {'discovery_account_id': 'self', 'discovery_role_arn': 'arn:aws:iam::123456789012:role/MultiAccountQuotaAgentOrgReaderRole'},
        {'discovery_account_id': '444455556666', 'discovery_role_arn': 'arn:aws:iam::999999999999:role/MultiAccountQuotaAgentOrgReaderRole'},
        {'discovery_account_id': '444455556666', 'discovery_role_arn': 'arn:aws:iam::444455556666:role/path/MultiAccountQuotaAgentOrgReaderRole'},
        {'discovery_account_id': '444455556666', 'discovery_role_arn': 'arn:aws:iam::444455556666:role/OtherName'},
        {'discovery_account_id': '444455556666', 'discovery_role_arn': 'arn:aws-cn:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole'},
        {'nonsense': 1},
    ])
    def test_the_validation_matrix(self, orgs, org, overrides):
        with pytest.raises(ValueError):
            orgs.put(APPROVER, org.org_id, **org_body(org, **overrides))

    def test_the_default_reader_role_follows_the_discovery_account(self, orgs, org):
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='444455556666'))
        assert result.organization['discovery']['role_arn'] == 'arn:aws:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole'
        assert result.organization['discovery']['kind'] == 'role'

    def test_omitted_regions_groups_and_rules_take_the_documented_defaults(self, orgs, org):
        body = org_body(org)
        for name in ('default_regions', 'default_allowed_groups'):
            del body[name]
        view = orgs.put(APPROVER, org.org_id, **body).organization
        assert view['defaults'] == {'regions': ['us-east-1'], 'allowed_groups': []} and view['rules'] == []
        assert view['sync']['enabled'] is True

    def test_rules_are_validated_one_by_one(self, orgs, org):
        good = {'ou_id': org.prod, 'allowed_groups': ['payments'], 'regions': ['eu-west-1']}
        assert orgs.put(APPROVER, org.org_id, **org_body(org, rules=[good, {'ou_id': org.dev, 'allowed_groups': []}])
                        ).organization['rules'][1] == {'ou_id': org.dev, 'allowed_groups': []}
        for bad in ([{'ou_id': org.prod}], [{'ou_id': 'nope', 'regions': ['eu-west-1']}], [good, good],
                    [{'ou_id': org.prod, 'regions': []}], [{'ou_id': org.prod, 'regions': ['mars-1']}],
                    [{'ou_id': org.prod, 'allowed_groups': ['bad group']}], [{'ou_id': org.prod, 'color': 'red', 'regions': ['x']}],
                    'rules', [good] * 51, [5]):
            with pytest.raises(ValueError):
                orgs.put(APPROVER, org.org_id, **org_body(org, rules=bad))


class TestAvailability:
    def test_an_empty_allow_list_refuses_every_write_and_reads_answer_empty(self, orgs, org, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        with pytest.raises(OrganizationsDisabled):
            orgs.put(APPROVER, org.org_id, **org_body(org))
        with pytest.raises(OrganizationsDisabled):
            orgs.put(APPROVER, org.org_id)               # the answer does not depend on the body
        assert orgs.list(APPROVER) == [] and orgs.enabled is False

    def test_an_unlisted_organization_is_not_allowed(self, orgs, org, monkeypatch):
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', 'o-zzzzzzzzzz')
        with pytest.raises(OrganizationNotAllowed):
            orgs.put(APPROVER, org.org_id, **org_body(org))

    def test_only_approvers_register(self, orgs, org):
        for ctx in (MEMBER, OUTSIDER, None):
            with pytest.raises(AccountForbidden):
                orgs.put(ctx, org.org_id, **org_body(org))

    def test_at_most_ten_organizations_can_be_registered(self, orgs, org, monkeypatch):
        ids = [f'o-{chr(97 + n) * 10}' for n in range(MAX_ORGANIZATIONS + 1)]
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', ','.join(ids))
        for org_id in ids[:MAX_ORGANIZATIONS]:
            orgs.put(APPROVER, org_id, **org_body(org, discovery_account_id='444455556666'))
        with pytest.raises(OrganizationLimitReached):
            orgs.put(APPROVER, ids[-1], **org_body(org, discovery_account_id='444455556666'))
        assert len(orgs.list(APPROVER)) == MAX_ORGANIZATIONS
        orgs.put(APPROVER, ids[0], **org_body(org, alias='Edit', discovery_account_id='444455556666'))    # an update is fine

    def test_a_malformed_organization_id_is_refused(self, orgs, org):
        with pytest.raises(ValueError):
            orgs.put(APPROVER, 'o-SHORT', **org_body(org))

    def test_an_organization_that_is_being_removed_cannot_be_edited(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        aws.ddb.Table('qs-state').update_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'},
                                              UpdateExpression='SET deleting = :t', ExpressionAttributeValues={':t': True})
        with pytest.raises(OrganizationDeleting):
            orgs.put(APPROVER, org.org_id, **org_body(org))


class TestVisibility:
    def test_non_approver_sees_no_organization(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        for ctx in (MEMBER, OUTSIDER, None):
            assert orgs.list(ctx) == []
            for call in (lambda: orgs.get(ctx, org.org_id), lambda: orgs.ou_tree(ctx, org.org_id),
                         lambda: orgs.verify(ctx, org.org_id), lambda: orgs.get(ctx, 'o-neverheard1')):
                with pytest.raises(OrganizationNotFound) as caught:
                    call()
                assert caught.value.reason == NOT_AVAILABLE_REASON and org.org_id not in str(caught.value.reason)
            for call in (lambda: orgs.delete(ctx, org.org_id), lambda: orgs.queue_sync(ctx, org.org_id)):
                with pytest.raises((AccountForbidden, OrganizationNotFound)):
                    call()

    def test_unknown_and_malformed_ids_look_the_same_to_an_approver_who_asks(self, orgs, org):
        for org_id in ('o-neverheard1', 'nonsense', '', 'o-' + 'a' * 50):
            with pytest.raises(OrganizationNotFound):
                orgs.get(APPROVER, org_id)


class TestView:
    def test_member_counts_come_from_the_current_listing_and_the_rest_from_the_last_sync(self, orgs, org, aws, put_item,
                                                                                         registry):
        orgs.put(APPROVER, org.org_id, **org_body(org, default_regions=['us-east-1', 'eu-west-1']))
        for n, (status, state) in enumerate([('active', 'ACTIVE'), ('active', 'ACTIVE'), ('pending_role', 'ACTIVE'),
                                              ('disabled', 'LEFT'), ('error', 'ACTIVE'), ('disabled', 'SUSPENDED')]):
            put_item(member_item(f'70000000000{n}', f'm{n}', org_id=org.org_id, status=status, org_state=state))
        put_item(member_item('700000000009', 'other org', org_id='o-bbbbbbbbbb'))
        aws.ddb.Table('qs-state').update_item(
            Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}, UpdateExpression='SET sync_counts = :c',
            ExpressionAttributeValues={':c': {'listed': 40, 'in_scope': 6, 'excluded': 34, 'ous': 4, 'groups_widening_held': 2}})
        registry.invalidate_listing()
        counts = orgs.get(APPROVER, org.org_id)['counts']
        assert counts == {'listed': 40, 'in_scope': 6, 'imported': 6, 'active': 2, 'pending_role': 1, 'disabled': 2, 'error': 1,
                          'departed': 1, 'departures_held': 0, 'excluded': 34, 'ous': 4, 'groups_widening_held': 2,
                          'estimated_queries_per_full_scan': 6 * 2 * SCAN_QUERIES_PER_ACCOUNT_REGION}

    def test_the_view_carries_the_number_of_held_departures_as_an_integer(self, orgs, org, aws, registry):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.get(APPROVER, org.org_id)['counts']['departures_held'] == 0          # never synced
        aws.ddb.Table('qs-state').update_item(
            Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}, UpdateExpression='SET sync_counts = :c',
            ExpressionAttributeValues={':c': {'listed': 8, 'departures_held': 20}})
        registry.invalidate_listing()
        held = orgs.get(APPROVER, org.org_id)['counts']['departures_held']
        assert held == 20 and type(held) is int

    def test_a_sync_that_stopped_reads_as_interrupted(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        table = aws.ddb.Table('qs-state')
        key = {'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}
        now = int(orgs._clock())
        for status, until, expected in (('running', now + 100, 'running'), ('running', now - 1, 'interrupted'),
                                        ('queued', now - 1, 'interrupted'), ('ok', now - 1, 'ok')):
            table.update_item(Key=key, UpdateExpression='SET sync_status = :s, sync_lease_until = :u',
                              ExpressionAttributeValues={':s': status, ':u': until})
            assert orgs.get(APPROVER, org.org_id)['sync']['status'] == expected

    def test_the_view_never_carries_the_parameter_name_or_the_external_id(self, orgs, org):
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        text = json.dumps(result.organization)
        assert 'external' not in text and SSM_PREFIX not in text and result.external_id not in text

    def test_the_ou_tree_lists_the_whole_tree_with_member_counts(self, orgs, org, put_item, registry):
        from accounts.models import encode_ou_tree
        orgs.put(APPROVER, org.org_id, **org_body(org))
        blob, _ = encode_ou_tree([
            {'id': org.prod, 'name': 'Production', 'parent': org.root_id, 'depth': 1},
            {'id': org.payments, 'name': 'Payments', 'parent': org.prod, 'depth': 2},
            {'id': org.deep, 'name': 'Deep', 'parent': org.payments, 'depth': 3},
            {'id': org.dev, 'name': 'Development', 'parent': org.root_id, 'depth': 1}])
        orgs._table().put_item(Item={'pk': 'REGISTRY', 'sk': f'ORGOU#{org.org_id}', 'org_id': org.org_id, 'tree': blob})
        put_item(member_item('710000000001', 'a', org_id=org.org_id, ou_path=(org.prod, org.payments, org.deep)))
        put_item(member_item('710000000002', 'b', org_id=org.org_id, ou_path=(org.prod,)))
        registry.invalidate_listing()
        tree = {o['ou_id']: o for o in orgs.ou_tree(APPROVER, org.org_id)}
        assert tree[org.prod] == {'ou_id': org.prod, 'name': 'Production', 'parent_id': org.root_id, 'path': [org.prod], 'accounts': 2}
        assert tree[org.deep]['path'] == [org.prod, org.payments, org.deep] and tree[org.deep]['accounts'] == 1
        assert tree[org.dev]['accounts'] == 0 and len(tree) == 4

    def test_an_organization_without_a_tree_item_has_an_empty_tree(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.ou_tree(APPROVER, org.org_id) == []


class TestVerify:
    def test_hub_direct_discovery_of_the_management_account_is_ok(self, orgs, org, monkeypatch):
        monkeypatch.setenv('HUB_ACCOUNT_ID', org.management_id)
        orgs._accounts._hub_account_id = org.management_id
        result = orgs.put(APPROVER, org.org_id, **org_body(org)).verify
        assert result['ok'] is True and result['status'] == 'ok' and result['error'] == '' and result['error_code'] == ''
        assert result['discovery_is_management'] is True and result['feature_set'] == 'ALL'
        item = orgs.get_item(org.org_id)
        assert item['root_id'] == org.root_id and item['management_account_id'] == org.management_id
        assert orgs.get(APPROVER, org.org_id)['discovery']['is_management_account'] is True

    def test_a_role_in_another_account_is_assumed_with_the_stored_external_id(self, orgs, org, registry):
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='444455556666'))
        assert result.verify['ok'] is True
        [call] = registry.sts().calls
        assert call['RoleArn'] == 'arn:aws:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole'
        assert call['ExternalId'] == result.external_id
        assert result.verify['discovery_is_management'] is False

    def test_a_role_that_cannot_be_assumed_is_data(self, orgs, org, registry):
        registry.sts().fail_with = ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'x'}}, 'AssumeRole')
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='444455556666'))
        assert result.created and result.external_id                              # the one-time id is not lost
        assert result.verify['ok'] is False and result.verify['error_code'] == 'role_unavailable'
        assert result.verify['error'] == ('The organization reader role could not be assumed. Check that the onboarding stack '
                                          'is deployed and that the external id matches.')

    def test_access_denied_on_list_accounts_names_the_delegation_requirement(self, orgs, org):
        class Denied:
            def describe_organization(self):
                return org.client.describe_organization()

            def list_accounts(self, **kwargs):
                raise ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'x'}}, 'ListAccounts')

            def list_roots(self):
                return org.client.list_roots()

        orgs.session._client = Denied()
        result = orgs.put(APPROVER, org.org_id, **org_body(org)).verify
        assert result['ok'] is False and result['error_code'] == 'list_denied'
        assert 'neither the management account nor a delegated administrator' in result['error']
        assert result['discovery_is_management'] is None

    def test_a_role_of_another_organization_is_a_mismatch(self, orgs, org):
        class Other:
            def describe_organization(self):
                return {'Organization': {'Id': 'o-someoneelse1', 'FeatureSet': 'ALL', 'ManagementAccountId': '999999999999'}}

        orgs.session._client = Other()
        result = orgs.put(APPROVER, org.org_id, **org_body(org)).verify
        assert result['ok'] is False and result['error'] == 'The role belongs to a different organization.'
        assert result['error_code'] == 'organization_mismatch' and '999999999999' not in json.dumps(result)

    def test_a_discovery_account_outside_an_organization_is_reported(self, orgs, org):
        class Alone:
            def describe_organization(self):
                raise ClientError({'Error': {'Code': 'AWSOrganizationsNotInUseException', 'Message': 'x'}}, 'DescribeOrganization')

        orgs.session._client = Alone()
        result = orgs.verify(APPROVER, orgs.put(APPROVER, org.org_id, **org_body(org)).organization['org_id'])
        assert result['error'] == 'The discovery account is not in an organization.'

    def test_an_unexpected_exception_never_reaches_the_caller_as_text(self, orgs, org):
        class Broken:
            def describe_organization(self):
                raise RuntimeError('boom arn:aws:iam::999999999999:role/Secret')

        orgs.session._client = Broken()
        result = orgs.put(APPROVER, org.org_id, **org_body(org)).verify
        assert result['ok'] is False and 'Secret' not in json.dumps(result) and 'boom' not in json.dumps(result)

    def test_interactive_verify_reports_timed_out_as_data(self, aws, registry, org, org_on):
        release = threading.Event()

        class Slow:
            def describe_organization(self):
                release.wait(timeout=10)
                return org.client.describe_organization()

        slow = OrganizationRegistry(registry=registry, session_factory=ClientSession(Slow()), verify_deadline_seconds=0.2)
        try:
            result = slow.put(APPROVER, org.org_id, **org_body(org))
        finally:
            release.set()
        assert result.created and len(result.external_id) == 32                  # a slow discovery account loses nothing
        assert result.verify['ok'] is False and result.verify['error_code'] == 'timed_out'
        assert result.verify['error'] == 'The check took longer than expected. Choose Verify to run it again.'
        assert slow.get_item(org.org_id) is not None

    def test_verify_of_a_registered_organization_can_be_repeated(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.verify(APPROVER, org.org_id)['ok'] is True
        assert orgs.verify(APPROVER, org.org_id)['ok'] is True


class TestOnboardingCommands:
    @pytest.fixture(autouse=True)
    def hub_roles(self, monkeypatch, registry):
        monkeypatch.setenv('SPOKE_TEMPLATE_URL', 'https://example.test/files/multi-account-quota-agent-spoke.template.yaml')
        registry._template_url = 'https://example.test/files/multi-account-quota-agent-spoke.template.yaml'
        registry._hub_role_arn = f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentRole'
        registry._hub_scanner_role_arn = f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentScannerRole'

    def test_the_commands_carry_the_hub_roles_the_external_id_and_the_target_ous(self, orgs, org):
        result = orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=[org.prod, org.dev]))
        onboarding = result.onboarding
        assert onboarding['template_file'] == 'spoke/multi-account-quota-agent-org-onboarding.template.yaml'
        assert onboarding['template_url'] == 'https://example.test/files/multi-account-quota-agent-org-onboarding.template.yaml'
        deploy = onboarding['deploy_command']
        assert deploy.startswith('aws cloudformation deploy --stack-name multi-account-quota-agent-org-onboarding ')
        assert '--capabilities CAPABILITY_NAMED_IAM' in deploy and 'DeployedIn=DelegatedAdmin' in deploy   # the hub is not the management account
        assert f'HubAccountId={HUB_ID}' in deploy and f'ExternalId={result.external_id}' in deploy
        assert f'HubAgentRoleArn=arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentRole' in deploy
        assert f'HubScannerRoleArn=arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentScannerRole' in deploy
        assert f'TargetOrganizationalUnitIds={org.prod},{org.dev}' in deploy
        reader_only = onboarding['reader_only_command']
        assert 'CreateSpokeStackSet=false' in reader_only and 'TargetOrganizationalUnitIds' not in reader_only
        spoke = onboarding['management_account_spoke_command']
        assert '--template-file spoke/multi-account-quota-agent-spoke.template.yaml' in spoke and 'TrustMode=PrincipalArnCondition' in spoke
        assert f'ExternalId={result.external_id}' in spoke

    def test_the_external_id_is_in_the_commands_only_when_this_call_returned_it(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        again = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert again.external_id is None
        assert "ExternalId='<external id>'" in again.onboarding['deploy_command']

    def test_the_whole_organization_targets_the_root_id_that_listroots_returned(self, orgs, org):
        result = orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=['*']))
        deploy = result.onboarding['deploy_command']
        assert f'TargetOrganizationalUnitIds={org.root_id}' in deploy        # the verify read it through the discovery path
        assert '<root id>' not in deploy and '$(' not in deploy

    def test_the_whole_organization_without_a_known_root_id_reads_it_where_the_command_runs(self, orgs, org):
        orgs.session._client = DeniedOrganizations()
        unverified = orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=['*']))
        deploy = unverified.onboarding['deploy_command']
        assert unverified.verify['ok'] is False
        # No placeholder to edit by hand: the command asks Organizations for the id itself, in the account it runs in.
        assert '<root id>' not in deploy
        assert ("TargetOrganizationalUnitIds=\"$(aws organizations list-roots --query 'Roots[0].Id' --output text)\""
                in deploy)

    def test_a_selected_ou_scope_never_needs_a_root_id(self, orgs, org):
        orgs.session._client = DeniedOrganizations()
        deploy = orgs.put(APPROVER, org.org_id, **org_body(org, include_ou_ids=[org.prod])).onboarding['deploy_command']
        assert f'TargetOrganizationalUnitIds={org.prod}' in deploy and 'list-roots' not in deploy

    def test_the_management_account_gets_the_plain_command(self, orgs, org, registry):
        registry._hub_account_id = org.management_id
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert 'DeployedIn=ManagementAccount' in result.onboarding['deploy_command']

    def test_commands_quote_every_value(self, orgs, org, registry):
        registry._hub_role_arn = f'arn:aws:iam::{HUB_ID}:role/Agent; echo pwned'
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert "'arn:aws:iam::" in result.onboarding['deploy_command']
        assert "role/Agent; echo pwned'" in result.onboarding['deploy_command']

    def test_a_template_url_that_does_not_end_in_the_spoke_file_name_gives_no_url(self, orgs, org, registry):
        registry._template_url = 'https://example.test/other.yaml'
        assert orgs.put(APPROVER, org.org_id, **org_body(org)).onboarding['template_url'] == ''

    def test_a_discovery_account_that_is_a_delegated_administrator_gets_the_delegated_command(self, orgs, org):
        first = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='444455556666'))
        assert first.verify['discovery_is_management'] is False
        again = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='444455556666'))
        assert 'DeployedIn=DelegatedAdmin' in again.onboarding['deploy_command']


class DeniedOrganizations:
    """The Organizations client of a discovery account whose reader role does not exist yet."""

    def describe_organization(self):
        raise ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'x'}}, 'DescribeOrganization')


class TestWhereTheOnboardingStackRuns:
    """DeployedIn must be right the first time: the external id is shown once, and a StackSet created with the wrong
    CallAs makes the stack roll back. A guess is worse than a blank."""
    DELEGATE = '444455556666'

    @pytest.fixture(autouse=True)
    def hub_roles(self, registry):
        registry._hub_role_arn = f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentRole'
        registry._hub_scanner_role_arn = f'arn:aws:iam::{HUB_ID}:role/MultiAccountQuotaAgentScannerRole'

    def deployed_in(self, result):
        command = result.onboarding['deploy_command']
        return next(part for part in command.split() if part.startswith('DeployedIn='))

    def test_a_delegated_administrator_whose_role_is_not_deployed_yet_is_never_told_to_use_the_management_command(self, orgs, org):
        orgs.session._client = DeniedOrganizations()
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id=self.DELEGATE))
        assert result.verify['discovery_is_management'] is None
        assert 'DeployedIn=ManagementAccount' not in result.onboarding['deploy_command']
        assert "DeployedIn='<ManagementAccount or DelegatedAdmin>'" in result.onboarding['deploy_command']
        assert "DeployedIn='<ManagementAccount or DelegatedAdmin>'" in result.onboarding['reader_only_command']

    @pytest.mark.parametrize('kind, expected', [('delegated_admin', 'DelegatedAdmin'), ('management', 'ManagementAccount')])
    def test_the_caller_can_say_which_kind_of_account_the_reader_account_is(self, orgs, org, kind, expected):
        orgs.session._client = DeniedOrganizations()
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id=self.DELEGATE,
                                                           discovery_account_kind=kind))
        assert self.deployed_in(result) == f'DeployedIn={expected}'
        assert orgs.get_item(org.org_id)['discovery_account_kind'] == kind

    def test_what_the_verify_found_wins_over_what_the_caller_said(self, orgs, org):
        # The moto organization is managed by 123456789012; the account that the verify reads through is not it.
        result = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id=self.DELEGATE,
                                                           discovery_account_kind='management'))
        assert result.verify['discovery_is_management'] is False
        assert self.deployed_in(result) == 'DeployedIn=DelegatedAdmin'

    def test_the_hub_that_reads_the_organization_itself_defaults_to_the_management_command(self, orgs, org):
        orgs.session._client = DeniedOrganizations()
        result = orgs.put(APPROVER, org.org_id, **org_body(org))
        assert result.verify['ok'] is False and self.deployed_in(result) == 'DeployedIn=ManagementAccount'

    def test_a_changed_discovery_account_forgets_what_was_verified_for_the_old_one(self, orgs, org):
        first = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id=self.DELEGATE))
        assert first.verify['discovery_is_management'] is False
        orgs.session._client = DeniedOrganizations()
        moved = orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_id='555566667777'))
        assert 'DeployedIn=DelegatedAdmin' not in moved.onboarding['deploy_command']
        assert 'discovery_is_management' not in orgs.get_item(org.org_id)

    @pytest.mark.parametrize('kind', ['owner', 'MANAGEMENT', 5, [], True])
    def test_an_unknown_kind_is_refused(self, orgs, org, kind):
        with pytest.raises(ValueError, match='discovery_account_kind'):
            orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_kind=kind))

    @pytest.mark.parametrize('kind', [None, ''])
    def test_no_kind_is_the_same_as_none(self, orgs, org, kind):
        assert orgs.put(APPROVER, org.org_id, **org_body(org, discovery_account_kind=kind)).created is True


class TestMembersOfARegisteredOrganization:
    def test_converted_member_keeps_working_with_the_organization_external_id(self, orgs, org, registry, put_item, aws, clock):
        from accounts.factory import ClientFactory
        created = orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item(SPOKE_ID, 'Member', org_id=org.org_id, external_id_param=param_of(org)))
        converted = registry.register(APPROVER, SPOKE_ID, alias='Payments prod', regions=['us-east-1'], allowed_groups=['team-a'])
        assert converted.converted_from_org is True and converted.external_id is None and converted.deploy_command is None
        assert converted.account.source == '' and converted.account.org_id == org.org_id
        assert converted.account.external_id_param == param_of(org)
        assert aws.ssm.describe_parameters()['Parameters'][0]['Name'] == param_of(org)       # no per-account parameter
        sts = FakeSts(clock)
        factory = ClientFactory(registry=registry, sts_client=sts, clock=clock, audit=lambda *a: None)
        view = registry.get(APPROVER, SPOKE_ID)
        factory.client_for_account(view, 'cloudwatch', 'us-east-1', ctx=APPROVER)
        assert sts.calls[0]['ExternalId'] == created.external_id

    def test_a_converted_account_refuses_a_new_external_id_of_its_own(self, orgs, org, registry, put_item):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item(SPOKE_ID, 'Member', org_id=org.org_id, external_id_param=param_of(org)))
        for kwargs in ({'rotate_external_id': True}, {'external_id': 'My-own-valid-external-id'}):
            with pytest.raises(OrgManaged) as caught:
                registry.register(APPROVER, SPOKE_ID, alias='x', **kwargs)
            assert 'See docs/ORGANIZATIONS.md, External id and manual rotation.' in caught.value.reason
        registry.register(APPROVER, SPOKE_ID, alias='converted first')
        with pytest.raises(OrgManaged):                                        # and once more after the conversion
            registry.register(APPROVER, SPOKE_ID, alias='x', rotate_external_id=True)
        assert registry.register(APPROVER, SPOKE_ID, alias='renamed').account.alias == 'renamed'

    def test_a_live_member_cannot_be_removed_by_hand_but_one_that_left_or_whose_organization_is_gone_can(self, orgs, org, registry,
                                                                                                         put_item):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item('720000000001', 'live', org_id=org.org_id))
        put_item(member_item('720000000002', 'left', org_id=org.org_id, org_state='LEFT', status='disabled'))
        put_item(member_item('720000000003', 'closed', org_id=org.org_id, org_state='CLOSED', status='disabled'))
        put_item(member_item('720000000004', 'orphan', org_id='o-nolongerthere', external_id_param=param_of(org)))
        with pytest.raises(OrgManaged) as caught:
            registry.remove(APPROVER, '720000000001')
        assert caught.value.reason == (f'This account is managed by organization {org.org_id}. '
                                       'Exclude it in the organization configuration.')
        for account_id in ('720000000002', '720000000003', '720000000004'):
            assert registry.remove(APPROVER, account_id) is True
        assert registry.get(APPROVER, '720000000001').alias == 'live'

    def test_removing_a_member_keeps_the_parameter_of_the_organization(self, orgs, org, registry, put_item, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item('720000000002', 'left', org_id=org.org_id, org_state='LEFT', status='disabled',
                             external_id_param=param_of(org)))
        registry.remove(APPROVER, '720000000002')
        assert [p['Name'] for p in aws.ssm.describe_parameters()['Parameters']] == [param_of(org)]


class TestRemoval:
    @pytest.fixture
    def populated(self, orgs, org, put_item, registry):
        created = orgs.put(APPROVER, org.org_id, **org_body(org))
        orgs._table().put_item(Item={'pk': 'REGISTRY', 'sk': f'ORGOU#{org.org_id}', 'org_id': org.org_id, 'tree': b'x'})
        for n in range(3):
            put_item(member_item(f'73000000000{n}', f'm{n}', org_id=org.org_id, external_id_param=param_of(org)))
        put_item(member_item('730000000009', 'other', org_id='o-bbbbbbbbbb'))
        put_item(member_item(SPOKE_ID, 'plain manual', source='', org_id='', ou_path=(), org_name='',
                             external_id_param=f'{SSM_PREFIX}/accounts/{SPOKE_ID}/external-id'))
        registry.invalidate_listing(all_views=True)
        return created

    def test_disable_marks_members_org_removed_and_keeps_the_parameter_they_name(self, orgs, org, populated, registry, aws):
        outcome = orgs.delete_detailed(APPROVER, org.org_id)
        assert outcome.members_affected == 3 and outcome.external_id_retained is True
        table = aws.ddb.Table('qs-state')
        for n in range(3):
            item = table.get_item(Key={'pk': 'REGISTRY', 'sk': f'ACCOUNT#73000000000{n}'})['Item']
            assert item['status'] == 'disabled' and item['disabled_reason'] == 'org_removed'
        assert table.get_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}).get('Item') is None
        assert table.get_item(Key={'pk': 'REGISTRY', 'sk': f'ORGOU#{org.org_id}'}).get('Item') is None
        assert table.get_item(Key={'pk': 'REGISTRY', 'sk': 'ACCOUNT#730000000009'})['Item']['status'] == 'active'
        assert stored_id(aws, org) == populated.external_id

    def test_remove_deletes_the_members_evicts_their_credentials_and_deletes_the_parameter(self, orgs, org, populated, registry, aws):
        evicted = []
        registry.add_removal_listener(evicted.append)
        assert orgs.delete(APPROVER, org.org_id, members='remove') == 3
        assert sorted(evicted) == ['730000000000', '730000000001', '730000000002']
        remaining = [i['account_id'] for i in aws.ddb.Table('qs-state').scan()['Items'] if i['sk'].startswith('ACCOUNT#')]
        assert sorted(remaining) == sorted(['730000000009', SPOKE_ID])
        assert aws.ssm.describe_parameters()['Parameters'] == []

    def test_a_converted_account_strips_its_organization_attributes_and_keeps_the_parameter(self, orgs, org, populated, registry,
                                                                                            put_item, aws):
        put_item(member_item('730000000008', 'converted', source='', org_id=org.org_id, external_id_param=param_of(org)))
        registry.invalidate_listing(all_views=True)
        outcome = orgs.delete_detailed(APPROVER, org.org_id, members='remove')
        assert outcome.members_affected == 4 and outcome.external_id_retained is True
        item = aws.ddb.Table('qs-state').get_item(Key={'pk': 'REGISTRY', 'sk': 'ACCOUNT#730000000008'})['Item']
        assert 'org_id' not in item and 'ou_path' not in item and 'org_state' not in item and item['status'] == 'active'
        assert stored_id(aws, org) == populated.external_id

    def test_delete_keeps_the_parameter_while_a_converted_account_names_it(self, orgs, org, registry, put_item, aws):
        created = orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item(SPOKE_ID, 'Member', org_id=org.org_id, external_id_param=param_of(org)))
        registry.register(APPROVER, SPOKE_ID, alias='converted')
        assert orgs.delete_detailed(APPROVER, org.org_id, members='remove').external_id_retained is True
        assert stored_id(aws, org) == created.external_id
        registry.remove(APPROVER, SPOKE_ID)                                    # nothing names it now; a later delete drops it

    def test_with_no_member_left_the_parameter_is_deleted(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        outcome = orgs.delete_detailed(APPROVER, org.org_id)
        assert outcome == type(outcome)(members_affected=0, external_id_retained=False)
        assert aws.ssm.describe_parameters()['Parameters'] == [] and whole_table(aws) == '[]'

    def test_delete_takes_the_lease_and_is_refused_while_a_sync_holds_it(self, orgs, org, aws):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.acquire_lease(org.org_id, 'sync-0001', status='running')
        with pytest.raises(SyncInProgress):
            orgs.delete(APPROVER, org.org_id)
        assert orgs.get_item(org.org_id) is not None and not orgs.get_item(org.org_id).get('deleting')

    def test_a_removal_that_fails_releases_the_lease_and_leaves_the_organization_marked(self, orgs, org, put_item, registry, monkeypatch):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        put_item(member_item('730000000000', 'm', org_id=org.org_id, external_id_param=param_of(org)))
        monkeypatch.setattr(orgs, '_apply_to_members', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
        with pytest.raises(RuntimeError):
            orgs.delete(APPROVER, org.org_id)
        item = orgs.get_item(org.org_id)
        assert item['deleting'] is True and item['sync_lease_until'] == 0 and item['sync_status'] == 'error'
        monkeypatch.undo()
        assert orgs.delete(APPROVER, org.org_id) == 1                           # the click can simply be repeated

    def test_the_mode_must_be_disable_or_remove(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        with pytest.raises(ValueError):
            orgs.delete(APPROVER, org.org_id, members='everything')

    def test_an_unknown_organization_cannot_be_removed(self, orgs, org):
        with pytest.raises(OrganizationNotFound):
            orgs.delete(APPROVER, 'o-neverheard1')

    def test_removal_invalidates_the_listing_and_every_view(self, orgs, org, populated, registry):
        assert registry.get(APPROVER, '730000000000').status == 'active'
        orgs.delete(APPROVER, org.org_id)
        assert registry.get(APPROVER, '730000000000').status == 'disabled'


class TestLease:
    def test_the_first_claim_wins_and_a_live_lease_blocks_the_second(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.acquire_lease(org.org_id, 'sync-aaaa0001') is True
        assert orgs.acquire_lease(org.org_id, 'sync-bbbb0002') is False
        item = orgs.get_item(org.org_id)
        assert item['sync_id'] == 'sync-aaaa0001' and item['sync_status'] == 'queued'
        assert int(item['sync_lease_until']) == int(orgs._clock()) + 900

    def test_an_expired_lease_can_be_taken_over(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        now = orgs._clock()
        assert orgs.acquire_lease(org.org_id, 'sync-aaaa0001', now=now - 901)
        assert orgs.acquire_lease(org.org_id, 'sync-bbbb0002', now=now) is True
        assert orgs.get_item(org.org_id)['sync_id'] == 'sync-bbbb0002'

    def test_an_unknown_organization_or_one_being_removed_gives_no_lease(self, orgs, org, aws):
        assert orgs.acquire_lease('o-neverheard1', 'sync-aaaa0001') is False
        assert orgs.get_item('o-neverheard1') is None
        orgs.put(APPROVER, org.org_id, **org_body(org))
        aws.ddb.Table('qs-state').update_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{org.org_id}'}, UpdateExpression='SET deleting = :t',
                                              ExpressionAttributeValues={':t': True})
        assert orgs.acquire_lease(org.org_id, 'sync-aaaa0001') is False

    def test_the_import_decision_is_recorded_by_the_same_write_that_takes_the_lease(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        assert orgs.get_item(org.org_id)['import_confirmed'] is False
        assert orgs.acquire_lease(org.org_id, 'sync-aaaa0001', import_confirmed=True)
        assert orgs.get_item(org.org_id)['import_confirmed'] is True
        assert orgs.acquire_lease(org.org_id, 'sync-bbbb0002', import_confirmed=False) is False

    def test_a_refused_claim_does_not_record_the_import_decision(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        orgs.acquire_lease(org.org_id, 'sync-aaaa0001')
        assert orgs.acquire_lease(org.org_id, 'sync-bbbb0002', import_confirmed=True) is False
        assert orgs.get_item(org.org_id)['import_confirmed'] is False

    def test_queue_sync_checks_the_organization_before_the_lease(self, orgs, org, monkeypatch):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        sync_id, item = orgs.queue_sync(APPROVER, org.org_id, import_confirmed=True)
        assert item['sync_id'] == sync_id and item['import_confirmed'] is True
        with pytest.raises(SyncInProgress):
            orgs.queue_sync(APPROVER, org.org_id)
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', '')
        with pytest.raises(OrganizationsDisabled):
            orgs.queue_sync(APPROVER, org.org_id)
        monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', 'o-zzzzzzzzzz')
        with pytest.raises(OrganizationNotAllowed):
            orgs.queue_sync(APPROVER, org.org_id)

    def test_release_lease_is_conditional_on_the_sync_id_and_can_record_a_failure(self, orgs, org):
        orgs.put(APPROVER, org.org_id, **org_body(org))
        orgs.acquire_lease(org.org_id, 'sync-aaaa0001')
        orgs.release_lease(org.org_id, 'someone-else', error='ignored')
        assert int(orgs.get_item(org.org_id)['sync_lease_until']) > 0
        orgs.release_lease(org.org_id, 'sync-aaaa0001', error='The sync could not be started.')
        item = orgs.get_item(org.org_id)
        assert item['sync_lease_until'] == 0 and item['sync_status'] == 'error' and item['sync_error'] == 'The sync could not be started.'
        assert orgs.acquire_lease(org.org_id, 'sync-cccc0003') is True
