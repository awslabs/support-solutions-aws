# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Organization routes: register, list, sync, verify and remove AWS organizations.

Everything here is for approvers. A caller who is not an approver gets an empty list or the same 404 as for an unknown
organization when reading, and 403 plus an `auth.denied` audit event when writing; none of these answers depends on
whether the organization exists. External ids are returned once, in the answer that created them, and appear in no audit
record, log line or other response.
"""

import hashlib
import json
import logging
import os
from typing import Any, Dict, Optional, Tuple

import boto3

from accounts import org_sync
from accounts.models import ORG_ID_RE, AccountForbidden, OrgManaged
from accounts.organizations import (
    CONFIG_FIELDS, MAX_ORGANIZATIONS, OrganizationDeleting, OrganizationLimitReached, OrganizationNotAllowed, OrganizationNotFound,
    OrganizationRegistry, OrganizationsDisabled, OrganizationUnavailable, SyncInProgress, get_organization_registry,
)
from api.common import audit, require_approver
from api.http import ApiError, json_body
from audit import events
from context import RequestContext

logger = logging.getLogger(__name__)

Result = Tuple[int, Optional[Dict[str, Any]]]

MSG_NOT_FOUND = 'Organization not found'
MSG_DISABLED = ('Organization onboarding is off. Set the stack parameter AllowedOrganizationIds to include this '
                'organization and update the stack.')
SYNC_FLAGS = ('verify', 'confirm_departures', 'confirm_group_widening', 'import')


def _registry() -> OrganizationRegistry:
    return get_organization_registry()


def _lambda_client():
    return boto3.client('lambda')


def _syncer(registry: OrganizationRegistry) -> org_sync.OrgSyncer:
    """The syncer of an inline run: it has the 25 seconds of the API request, so it needs only a small margin to start work."""
    return org_sync.OrgSyncer(registry, write_stop_ms=org_sync.INLINE_STOP_MS, verify_stop_ms=org_sync.INLINE_STOP_MS)


def _org_id(params: Dict[str, str]) -> str:
    org_id = params.get('org_id') or ''
    if not ORG_ID_RE.match(org_id):
        raise ApiError(400, 'invalid_request', 'The organization ID must look like o-xxxxxxxxxx.')
    return org_id


def _map_error(exc: Exception) -> ApiError:
    """The API answer for an error of the organization registry. Messages are fixed text, never an exception string."""
    if isinstance(exc, OrganizationNotFound):
        return ApiError(404, 'organization_not_found', MSG_NOT_FOUND)
    if isinstance(exc, OrganizationsDisabled):
        return ApiError(409, 'organizations_disabled', MSG_DISABLED)
    if isinstance(exc, OrganizationNotAllowed):
        return ApiError(403, 'organization_not_allowed', 'This organization is not in the stack parameter AllowedOrganizationIds.')
    if isinstance(exc, SyncInProgress):
        return ApiError(409, 'sync_in_progress', str(exc) or 'A sync of this organization is already running.')
    if isinstance(exc, OrganizationDeleting):
        return ApiError(409, 'organization_deleting', 'This organization is being removed.')
    if isinstance(exc, OrganizationLimitReached):
        return ApiError(409, 'organization_limit_reached', f'At most {MAX_ORGANIZATIONS} organizations can be registered.')
    if isinstance(exc, OrganizationUnavailable):
        return ApiError(502, 'organization_unavailable', 'The organization could not be saved. Nothing was changed; try again.')
    if isinstance(exc, OrgManaged):
        return ApiError(409, 'org_managed', exc.reason)
    if isinstance(exc, AccountForbidden):
        return ApiError(403, 'forbidden', 'This action requires membership of the approver group')
    if isinstance(exc, ValueError):
        return ApiError(400, 'invalid_request', str(exc))
    logger.error('Unexpected organization registry failure: %s', type(exc).__name__, exc_info=exc)
    return ApiError(500, 'organization_registry_error', 'The organization registry failed to process the request')


def list_organizations(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    registry = _registry()
    try:
        organizations = registry.list(ctx)
    except Exception as exc:  # noqa: BLE001 - mapped
        raise _map_error(exc) from exc
    return 200, {'organizations': organizations, 'limit': MAX_ORGANIZATIONS, 'enabled': registry.enabled}


def get_organization(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    org_id = params.get('org_id') or ''
    try:
        return 200, {'organization': _registry().get(ctx, org_id)}
    except Exception as exc:  # noqa: BLE001 - mapped; an unknown, malformed or invisible id all read as not found
        raise _map_error(exc) from exc


def put_organization(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'organizations.register')
    org_id = _org_id(params)
    fields = json_body(event)
    unknown = sorted(set(fields) - set(CONFIG_FIELDS))
    if unknown:
        raise ApiError(400, 'invalid_request', f'{str(unknown[0])[:40]} is not a known field')
    try:
        result = _registry().put(ctx, org_id, **fields)
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, events.ORGANIZATIONS_REGISTERED, 'error', resource={'org_id': org_id}, error=type(exc).__name__)
        raise _map_error(exc) from exc
    organization = result.organization
    audit(ctx, events.ORGANIZATIONS_REGISTERED, 'success', resource={'org_id': org_id},
          details=registration_details(result))
    body: Dict[str, Any] = {'organization': organization, 'created': result.created, 'onboarding': result.onboarding,
                            'verify': result.verify, 'sync_recommended': result.sync_recommended}
    if result.external_id:
        body['external_id'] = result.external_id          # shown once; deliberately absent from the audit event
    return 200, body


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:16]


def registration_details(result: Any) -> Dict[str, Any]:
    """The `details` of organizations.registered: what the organization may import and who may then use it.

    The scheduled sync applies a later change of scope or groups without a second confirmation, so this record is the only
    evidence of who widened what. It holds the identifiers and group names themselves (none of them is secret), the names of the
    attributes that this call changed, and a digest of the scope and of the groups that stays when a very large list is cut
    to fit the record. The counts of earlier releases stay. Never the external id, never a role ARN."""
    organization = result.organization
    scope, defaults, rules = organization['scope'], organization['defaults'], organization.get('rules') or []
    compact_rules = [[str(rule.get('ou_id', '')), list(rule.get('allowed_groups') or []), list(rule.get('regions') or [])]
                     for rule in rules]
    scope_digest = {'include': scope['include_ou_ids'], 'exclude': scope['exclude_ou_ids'],
                    'exclude_accounts': scope['exclude_account_ids'],
                    'management': scope['include_management_account']}
    return {
        'created': result.created, 'discovery_kind': organization['discovery']['kind'],
        'include_ou_ids': len(scope['include_ou_ids']), 'exclude_ou_ids': len(scope['exclude_ou_ids']),
        'exclude_account_ids': len(scope['exclude_account_ids']),
        'discovery_account_id': organization['discovery']['account_id'],
        'include_management_account': scope['include_management_account'],
        'sync_enabled': organization['sync']['enabled'],
        'changed': list(result.changed_fields),
        'scope_hash': _digest(scope_digest), 'groups_hash': _digest([defaults['allowed_groups'], compact_rules]),
        'default_regions': list(defaults['regions']),
        # Top-level lists on purpose: a record above its size bound is shrunk by halving its longest top-level list.
        'include_ou_list': list(scope['include_ou_ids']), 'exclude_ou_list': list(scope['exclude_ou_ids']),
        'default_groups': list(defaults['allowed_groups']), 'rules': compact_rules,
    }


def delete_organization(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'organizations.remove')
    org_id = _org_id(params)
    mode = (event.get('queryStringParameters') or {}).get('members') or 'disable'
    if mode not in ('disable', 'remove'):
        raise ApiError(400, 'invalid_request', 'members must be "disable" or "remove"')
    try:
        outcome = _registry().delete_detailed(ctx, org_id, members=mode)
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, events.ORGANIZATIONS_REMOVED, 'error', resource={'org_id': org_id}, error=type(exc).__name__)
        raise _map_error(exc) from exc
    audit(ctx, events.ORGANIZATIONS_REMOVED, 'success', resource={'org_id': org_id},
          details={'members': mode, 'members_affected': outcome.members_affected})
    body: Dict[str, Any] = {'org_id': org_id, 'removed': True, 'members': mode, 'members_affected': outcome.members_affected}
    if outcome.external_id_retained:
        body['external_id_retained'] = True
    return 200, body


def list_ous(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    org_id = params.get('org_id') or ''
    try:
        return 200, {'ous': _registry().ou_tree(ctx, org_id)}
    except Exception as exc:  # noqa: BLE001 - mapped
        raise _map_error(exc) from exc


def _sync_options(event: Dict[str, Any]) -> Dict[str, bool]:
    body = json_body(event)
    unknown = sorted(set(body) - set(SYNC_FLAGS))
    if unknown:
        raise ApiError(400, 'invalid_request', f'{unknown[0]} is not a known field')
    options = {'verify': True, 'confirm_departures': False, 'confirm_group_widening': False, 'import': False}
    for name, value in body.items():
        if not isinstance(value, bool):
            raise ApiError(400, 'invalid_request', f'{name} must be true or false')
        options[name] = value
    return options


def start_sync(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'organizations.sync')
    org_id = _org_id(params)
    options = _sync_options(event)
    registry = _registry()
    try:
        sync_id, _ = registry.queue_sync(ctx, org_id, import_confirmed=options['import'])
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, events.ORGANIZATIONS_SYNC_REQUESTED, 'error', resource={'org_id': org_id}, error=type(exc).__name__)
        raise _map_error(exc) from exc
    function = os.environ.get('ORG_SYNC_FUNCTION', '')
    payload = {'source': 'multi-account-quota-agent.api', 'action': 'sync', 'org_id': org_id, 'sync_id': sync_id,
               'correlation_id': ctx.correlation_id, 'requested_by': ctx.actor.sub, 'verify': options['verify'],
               'confirm_departures': options['confirm_departures'],
               'confirm_group_widening': options['confirm_group_widening']}
    audit(ctx, events.ORGANIZATIONS_SYNC_REQUESTED, 'success', resource={'org_id': org_id},
          details={'import': options['import']})
    if function:
        try:
            _lambda_client().invoke(FunctionName=function, InvocationType='Event', Payload=json.dumps(payload))
        except Exception as exc:  # noqa: BLE001 - the lease is given back so that the next click can start a sync
            logger.error('Could not start the OrgSync function: %s', type(exc).__name__)
            registry.release_lease(org_id, sync_id, error='The sync could not be started.')
            raise ApiError(502, 'organization_sync_unavailable', 'The sync could not be started. Try again shortly.') from exc
        return 202, {'sync_id': sync_id, 'status': 'queued', 'organization': registry.get(ctx, org_id)}
    # No function configured (tests, local runs): the sync runs here, inside the API time budget.
    outcome = _syncer(registry).run(ctx_for_sync(ctx), org_id, sync_id=sync_id, verify=options['verify'],
                         confirm_departures=options['confirm_departures'],
                         confirm_group_widening=options['confirm_group_widening'],
                         remaining_ms=org_sync.remaining_ms_fn(lambda_context, org_sync.INLINE_BUDGET_MS), scheduled=False,
                         requested_by=ctx.actor.sub)
    return 200, {'sync_id': sync_id, 'status': outcome.status, 'mode': 'sync', 'organization': registry.get(ctx, org_id)}


def ctx_for_sync(ctx: RequestContext) -> RequestContext:
    """An inline sync runs as the sync actor, so its member writes and audit records read the same as a deployed one."""
    return org_sync.system_context({'correlation_id': ctx.correlation_id}, None)


def verify_organization(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'organizations.verify')
    org_id = _org_id(params)
    registry = _registry()
    try:
        outcome = registry.verify(ctx, org_id)
        organization = registry.get(ctx, org_id)
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, events.ORGANIZATIONS_VERIFIED, 'error', resource={'org_id': org_id}, error=type(exc).__name__)
        raise _map_error(exc) from exc
    audit(ctx, events.ORGANIZATIONS_VERIFIED, 'success' if outcome.get('ok') else 'error', resource={'org_id': org_id},
          details={'ok': bool(outcome.get('ok')), 'error_code': outcome.get('error_code', '')})
    return 200, {'verify': outcome, 'organization': organization}
