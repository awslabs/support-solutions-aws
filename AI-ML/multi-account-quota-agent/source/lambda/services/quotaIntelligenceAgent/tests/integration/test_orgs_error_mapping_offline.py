# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The HTTP answer of every error the organization registry can raise: status, stable code, fixed message, audit record.

The registry-level exceptions had tests; the mapping that turns them into 4xx and 5xx answers had none, so a changed status
or a message that carried an exception string would not have been noticed. Each answer below is also free of the text of the
exception that caused it."""

import json

import pytest

from accounts.models import AccountForbidden, OrgManaged
from accounts.organizations import (
    MAX_ORGANIZATIONS, OrganizationDeleting, OrganizationLimitReached, OrganizationNotAllowed, OrganizationNotFound,
    OrganizationsDisabled, OrganizationUnavailable, SyncInProgress,
)
from api import orgs
from api.http import ApiError
from tests.integration.test_routes_offline import ALICE, BOB, assert_standard_headers, fleet_org, register_org, world  # noqa: F401


# ---------------------------------------------------------------- the mapping itself

@pytest.mark.parametrize('error, status, code, message', [
    (OrganizationNotFound('o-aaaaaaaaaa'), 404, 'organization_not_found', 'Organization not found'),
    (OrganizationsDisabled('x'), 409, 'organizations_disabled', orgs.MSG_DISABLED),
    (OrganizationNotAllowed('x'), 403, 'organization_not_allowed', 'This organization is not in the stack parameter AllowedOrganizationIds.'),
    (SyncInProgress('A sync of this organization is already running.'), 409, 'sync_in_progress', 'A sync of this organization is already running.'),
    (SyncInProgress(), 409, 'sync_in_progress', 'A sync of this organization is already running.'),
    (OrganizationDeleting('x'), 409, 'organization_deleting', 'This organization is being removed.'),
    (OrganizationLimitReached('x'), 409, 'organization_limit_reached', f'At most {MAX_ORGANIZATIONS} organizations can be registered.'),
    (OrganizationUnavailable('x'), 502, 'organization_unavailable', 'The organization could not be saved. Nothing was changed; try again.'),
    (OrgManaged('222222222222', 'This account is managed by organization o-aaaaaaaaaa. Exclude it in the organization configuration.'),
     409, 'org_managed', 'This account is managed by organization o-aaaaaaaaaa. Exclude it in the organization configuration.'),
    (AccountForbidden('', 'Only quota approvers can register organizations.'), 403, 'forbidden',
     'This action requires membership of the approver group'),
    (ValueError('alias is required'), 400, 'invalid_request', 'alias is required'),
    (RuntimeError('arn:aws:iam::999999999999:role/Secret exploded'), 500, 'organization_registry_error',
     'The organization registry failed to process the request'),
])
def test_every_error_of_the_registry_has_its_own_status_code_and_fixed_message(error, status, code, message):
    mapped = orgs._map_error(error)

    assert isinstance(mapped, ApiError) and (mapped.status, mapped.error, mapped.message) == (status, code, message)


def test_the_answer_for_an_unexpected_failure_never_holds_the_text_of_the_exception(caplog):
    with caplog.at_level('ERROR'):
        mapped = orgs._map_error(RuntimeError('arn:aws:iam::999999999999:role/Secret exploded'))

    assert 'Secret' not in mapped.message and 'Secret' not in json.dumps(mapped.extra)
    assert 'RuntimeError' in caplog.text                               # the type is logged, and the traceback with it


def test_a_not_found_organization_does_not_name_the_organization():
    assert 'o-aaaaaaaaaa' not in orgs._map_error(OrganizationNotFound('o-aaaaaaaaaa')).message


# ---------------------------------------------------------------- through the routes

def put_item_for(world, org_id, **extra):
    world.state_table.put_item(Item={'pk': 'REGISTRY', 'sk': f'ORG#{org_id}', 'org_id': org_id, 'alias': org_id, **extra})


def test_the_eleventh_organization_is_a_409_with_the_limit_in_the_message(world, fleet_org):  # noqa: F811
    for number in range(MAX_ORGANIZATIONS):
        put_item_for(world, f'o-{chr(97 + number) * 10}')

    status, headers, body, _ = register_org(world, fleet_org)

    assert status == 409 and body['error'] == 'organization_limit_reached'
    assert body['message'] == f'At most {MAX_ORGANIZATIONS} organizations can be registered.'
    assert_standard_headers(headers, body)
    [event] = world.audit_items('organizations.registered')
    assert event['outcome'] == 'error' and event['error'] == 'OrganizationLimitReached'
    assert world.state_table.get_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{fleet_org.org_id}'}).get('Item') is None


def test_changing_an_organization_that_is_being_removed_is_a_409(world, fleet_org):  # noqa: F811
    assert register_org(world, fleet_org)[0] == 200
    world.state_table.update_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{fleet_org.org_id}'}, UpdateExpression='SET deleting = :t',
                                  ExpressionAttributeValues={':t': True})

    status, headers, body, _ = register_org(world, fleet_org, alias='Renamed')

    assert status == 409 and body['error'] == 'organization_deleting' and body['message'] == 'This organization is being removed.'
    assert_standard_headers(headers, body)
    sync = world.call('POST', f'/organizations/{fleet_org.org_id}/sync', ALICE, {})
    assert sync[0] == 409 and sync[2]['error'] == 'organization_deleting'


def test_a_sync_while_another_holds_the_lease_is_a_409(world, fleet_org):  # noqa: F811
    register_org(world, fleet_org)
    first = world.call('POST', f'/organizations/{fleet_org.org_id}/sync', ALICE, {'verify': False})
    assert first[0] == 200

    world.state_table.update_item(Key={'pk': 'REGISTRY', 'sk': f'ORG#{fleet_org.org_id}'},
                                  UpdateExpression='SET sync_lease_until = :far, sync_status = :q',
                                  ExpressionAttributeValues={':far': 4_000_000_000, ':q': 'running'})
    second = world.call('POST', f'/organizations/{fleet_org.org_id}/sync', ALICE, {})

    assert second[0] == 409 and second[2]['error'] == 'sync_in_progress'
    # A scan lists audit items by key, and the key starts with the random correlation id of the request, so the list is not in
    # time order. Each request is therefore read by its own correlation id.
    outcomes = {e['pk']: e['outcome'] for e in world.audit_items('organizations.sync_requested')}
    assert outcomes == {f"REQ#{first[1]['X-Correlation-Id']}": 'success', f"REQ#{second[1]['X-Correlation-Id']}": 'error'}


def test_an_organization_that_the_stack_does_not_list_is_a_403(world, fleet_org, monkeypatch):  # noqa: F811
    monkeypatch.setenv('ALLOWED_ORGANIZATION_IDS', 'o-someoneelse1')

    status, _, body, _ = register_org(world, fleet_org)

    assert status == 403 and body['error'] == 'organization_not_allowed'
    assert world.audit_items('organizations.registered')[-1]['error'] == 'OrganizationNotAllowed'


def test_registration_while_the_stack_has_organizations_off_is_a_409_with_the_instruction(world, fleet_org, monkeypatch):  # noqa: F811
    monkeypatch.delenv('ALLOWED_ORGANIZATION_IDS')

    status, _, body, _ = register_org(world, fleet_org)

    assert status == 409 and body['error'] == 'organizations_disabled' and 'AllowedOrganizationIds' in body['message']


def test_a_viewer_who_tries_to_register_is_a_403_with_the_audit_of_what_was_attempted(world, fleet_org):  # noqa: F811
    status, headers, body, _ = register_org(world, fleet_org, user=BOB)

    assert status == 403 and body['error'] == 'forbidden' and body['message'] == 'This action requires membership of the approver group'
    denied = [e for e in world.audit_items('auth.denied') if e['details'].get('attempted') == 'organizations.register']
    assert denied and denied[0]['actor_sub'] == BOB['sub']


def test_an_unexpected_failure_is_a_500_with_a_fixed_message_and_the_type_in_the_audit(world, fleet_org, monkeypatch):  # noqa: F811
    from accounts import organizations

    def broken(self, ctx, org_id, **fields):
        raise RuntimeError('arn:aws:iam::999999999999:role/Secret exploded')

    monkeypatch.setattr(organizations.OrganizationRegistry, 'put', broken)

    status, headers, body, text = register_org(world, fleet_org)

    assert status == 500 and body['error'] == 'organization_registry_error' and 'Secret' not in text
    assert_standard_headers(headers, body)
    assert world.audit_items('organizations.registered')[-1]['error'] == 'RuntimeError'


def test_a_malformed_organization_id_is_a_400_before_anything_else(world):  # noqa: F811
    status, _, body, _ = world.call('PUT', '/organizations/not-an-org', ALICE, {})

    assert status == 400 and body['error'] == 'invalid_request' and 'o-xxxxxxxxxx' in body['message']
