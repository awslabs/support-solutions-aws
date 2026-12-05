# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Handlers for the multi-account, plug-in, catalog and fleet-scan routes."""

import functools
import json
import logging
import os
import re
from typing import Any, Dict, Optional, Tuple

import boto3

from accounts import selection
from accounts.models import (
    EXTERNAL_ID_RE, HUB_ACCOUNT_ID, ORG_ID_RE, OU_ID_RE, VALID_STATUSES, AccountNotFound, InvalidCursor,
)
from accounts.registry import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT
from api import deps
from api import workloads as workload_routes
from api.common import audit, is_approver, require_approver, to_plain
from api.http import ApiError, json_body
from context import RequestContext
from validation import InputValidator
from validation.validators import ValidationError

logger = logging.getLogger(__name__)

Result = Tuple[int, Optional[Dict[str, Any]]]

_ALIAS_RE = re.compile(r'^[\w .@:/()-]{1,64}$')
_GROUP_RE = re.compile(r'^[\w+=,.@-]{1,128}$')
_ROLE_ARN_RE = re.compile(r'^arn:aws:iam::(\d{12}):role/[\w+=,.@/-]{1,512}$')
_MAX_GROUPS = 20
_MAX_REGIONS = 30
SYNC_SCAN_BUDGET_MS = 25_000
MAX_QUERY_LENGTH = 64
MAX_CURSOR_LENGTH = 512
DEFAULT_RESOLVE_LIMIT = 100
MAX_RESOLVE_LIMIT = 1000
ORG_ID_HINT = 'This is an organization ID. Register it with PUT /organizations/{org_id}.'

# The account modules signal problems with their own exception classes. They are matched by name so
# that this layer does not depend on where each class is defined.
_ACCOUNT_ERRORS = {
    'AccountNotFound': (404, 'account_not_found', 'Account is not registered'),
    'AccountForbidden': (403, 'account_forbidden', 'You do not have access to this account'),
    'AccountNotAllowed': (403, 'account_not_allowed', ''),
    'OrgManaged': (409, 'org_managed', ''),
}


def list_accounts(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    """GET /accounts: the accounts the caller may use, one page at a time, filtered on the server."""
    query = event.get('queryStringParameters') or {}
    filters = _account_filters(query)
    limit = _clamped_int(query.get('limit'), 'limit', DEFAULT_PAGE_LIMIT, 1, MAX_PAGE_LIMIT)
    cursor = query.get('next_token') or ''
    if len(cursor) > MAX_CURSOR_LENGTH:
        raise ApiError(400, 'invalid_request', 'next_token is not valid')
    try:
        page = deps.account_registry().list_page(ctx, limit=limit, cursor=cursor, **filters)
    except InvalidCursor as exc:
        raise ApiError(400, 'invalid_request', 'next_token is not valid') from exc
    approver = is_approver(ctx)
    body: Dict[str, Any] = {'accounts': [_account_summary(v, approver=approver) for v in page.views], 'total': page.total}
    if page.next_token:
        body['next_token'] = page.next_token
    return 200, body


def accounts_summary(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    """GET /accounts/summary: counts per organization and top-level OU over the accounts the caller may use."""
    return 200, deps.account_registry().accounts_summary(ctx)


def resolve_accounts(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    """POST /accounts/resolve: expand selectors to account ids the caller may use."""
    body = json_body(event)
    raw = body.get('selectors')
    if not isinstance(raw, list) or not raw or any(not isinstance(item, str) for item in raw):
        raise ApiError(400, 'invalid_request', f'selectors is required: a list of 1 to {selection.MAX_SELECTORS} strings')
    limit = _clamped_int(body.get('limit'), 'limit', DEFAULT_RESOLVE_LIMIT, 1, MAX_RESOLVE_LIMIT)
    try:
        parsed = selection.parse_selectors(raw, field='selectors')
        resolution = selection.resolve(deps.account_registry(), ctx, parsed, cap=limit)
    except ValueError as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc
    except AccountNotFound as exc:
        raise ApiError(404, 'account_not_found', 'One or more selected accounts are not available to you') from exc
    return 200, {'account_ids': list(resolution.account_ids), 'matched': resolution.matched,
                 'truncated': resolution.truncated}


def _clamped_int(raw: Any, name: str, default: int, low: int, high: int) -> int:
    """An integer parameter, clamped to its bounds (never refused for being out of range); a non-integer is a 400."""
    if raw is None or raw == '':
        return default
    if isinstance(raw, bool):
        raise ApiError(400, 'invalid_request', f'{name} must be an integer')
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, 'invalid_request', f'{name} must be an integer') from exc
    return max(low, min(high, value))


def _account_filters(query: Dict[str, Any]) -> Dict[str, str]:
    q = str(query.get('q') or '')
    if len(q) > MAX_QUERY_LENGTH:
        raise ApiError(400, 'invalid_request', f'q accepts at most {MAX_QUERY_LENGTH} characters')
    org_id = str(query.get('org_id') or '')
    ou_id = str(query.get('ou_id') or '')
    status = str(query.get('status') or '')
    source = str(query.get('source') or '')
    if org_id and not ORG_ID_RE.match(org_id):
        raise ApiError(400, 'invalid_request', 'org_id must look like o-xxxxxxxxxx')
    if ou_id and (not org_id or not OU_ID_RE.match(ou_id)):
        raise ApiError(400, 'invalid_request', 'ou_id must look like ou-xxxx-xxxxxxxx and needs org_id')
    if status and status not in VALID_STATUSES:
        raise ApiError(400, 'invalid_request', f'status must be one of {", ".join(VALID_STATUSES)}')
    if source and source not in ('org', 'manual'):
        raise ApiError(400, 'invalid_request', 'source must be org or manual')
    return {'q': q, 'org_id': org_id, 'ou_id': ou_id, 'status': status, 'source': source}


def put_account(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'accounts.register')
    account_id = _account_id(params, organization_hint=True)
    fields = _registration_fields(account_id, json_body(event))
    registry = deps.account_registry()
    try:
        registration = to_plain(registry.register(ctx, account_id, **fields))
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, 'accounts.registered', 'error', resource={'account_id': account_id}, error=type(exc).__name__)
        raise _map_account_error(exc) from exc
    converted = bool(registration.pop('converted_from_org', False))
    if registration.get('account') is not None:
        registration['account'] = _account_summary(registration['account'], approver=True)
    verify = _verify(ctx, registry, account_id)
    # The external id is a secret shown once; it is deliberately absent from the audit event.
    details = {'alias': fields['alias'], 'regions': fields['regions'], 'allowed_groups': fields['allowed_groups'],
               'role_arn': fields['role_arn'], 'verified': verify.get('ok')}
    if converted:
        details['converted_from_org'] = True
    audit(ctx, 'accounts.registered', 'success', resource={'account_id': account_id}, details=details)
    return 200, {**registration, 'verify': verify}


def verify_account(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'accounts.verify')
    account_id = _account_id(params, allow_hub=True)
    registry = deps.account_registry()
    try:
        result = to_plain(registry.verify(ctx, account_id))
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, 'accounts.verified', 'error', resource={'account_id': account_id}, error=type(exc).__name__)
        raise _map_account_error(exc) from exc
    audit(ctx, 'accounts.verified', 'success' if result.get('ok', True) else 'error',
          resource={'account_id': account_id}, details={'result': result})
    return 200, {'account_id': account_id, 'verify': result}


def delete_account(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    require_approver(ctx, 'accounts.remove')
    account_id = _account_id(params)
    try:
        removed = deps.account_registry().remove(ctx, account_id)
    except Exception as exc:  # noqa: BLE001 - mapped below
        audit(ctx, 'accounts.removed', 'error', resource={'account_id': account_id}, error=type(exc).__name__)
        raise _map_account_error(exc) from exc
    if not removed:
        raise ApiError(404, 'account_not_found', 'Account is not registered')
    audit(ctx, 'accounts.removed', 'success', resource={'account_id': account_id})
    return 200, {'account_id': account_id, 'removed': True}


def list_plugins(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    return 200, {'plugins': deps.plugin_registry().status()}


def get_catalog(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    return 200, _catalog()


@functools.lru_cache(maxsize=1)
def _catalog() -> Dict[str, Any]:
    from catalog import default_regions, default_service_codes, load_catalog

    services = load_catalog()
    if isinstance(services, dict):
        services = services.get('services', [])
    return {'services': services, 'default_service_codes': list(default_service_codes()),
            'default_regions': list(default_regions())}


def scan_fleet(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    """Start a fleet scan: asynchronously through the scanner Lambda when configured, otherwise inline.

    The optional body {workload_id} scans one workload. A malformed id is 400 invalid_request
    and an id the store does not have is 404 workload_not_found (the route is approver-only, so nothing is hidden), both
    before anything is invoked. An asynchronous request for a target that was requested less than two minutes ago is 409
    scan_already_requested: the request lock keeps repeated clicks from queueing scans, and an inline scan, which runs
    inside the request, takes none."""
    require_approver(ctx, 'fleet.scan')
    function = os.environ.get('FLEET_SCANNER_FUNCTION', '')
    workload_id = workload_routes.prepare_scan(ctx, json_body(event), lock=bool(function))
    scoped = {'workload_id': workload_id} if workload_id else {}
    payload = {'source': 'multi-account-quota-agent.api', 'correlation_id': ctx.correlation_id, 'requested_by': ctx.actor.sub, **scoped}
    audit(ctx, 'fleet.scan_requested', 'success', details={'mode': 'async' if function else 'sync', **scoped})
    if function:
        try:
            boto3.client('lambda').invoke(FunctionName=function, InvocationType='Event', Payload=json.dumps(payload))
        except Exception:
            workload_routes.release_scan_request(workload_id)       # the request started nothing: do not block the next one
            raise
        return 202, {'status': 'started', 'mode': 'async', 'workload_id': workload_id or None}
    from fleet.scanner import handler as run_scan
    # API Gateway answers after 29 s, so an inline scan stops starting work after SYNC_SCAN_BUDGET_MS.
    result = run_scan({**payload, 'max_duration_ms': SYNC_SCAN_BUDGET_MS}, lambda_context)
    return 200, {'status': 'completed', 'mode': 'sync', 'result': result}


def _account_id(params: Dict[str, str], allow_hub: bool = False, organization_hint: bool = False) -> str:
    """The 12-digit id from the path. Only verify accepts 'self': the hub cannot be registered or removed.

    With `organization_hint`, an organization id gets the pointer to the route that registers organizations."""
    if allow_hub and params.get('account_id') == HUB_ACCOUNT_ID:
        return HUB_ACCOUNT_ID
    if organization_hint and ORG_ID_RE.match(params.get('account_id') or ''):
        raise ApiError(400, 'invalid_request', ORG_ID_HINT)
    try:
        return InputValidator.validate_account_id(params.get('account_id'), required=True)
    except ValidationError as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc


def _registration_fields(account_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    alias = body.get('alias')
    if not isinstance(alias, str) or not _ALIAS_RE.match(alias):
        raise ApiError(400, 'invalid_request', 'alias is required (1-64 letters, digits, spaces and . @ : / ( ) -)')
    regions = _list_of_str(body, 'regions', _MAX_REGIONS)
    groups = _list_of_str(body, 'allowed_groups', _MAX_GROUPS)
    try:
        regions = [InputValidator.validate_region(r, required=True) for r in regions]
    except ValidationError as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc
    if any(not _GROUP_RE.match(g) for g in groups):
        raise ApiError(400, 'invalid_request', 'allowed_groups contains an invalid group name')
    role_arn = body.get('role_arn')
    if role_arn is not None:
        match = _ROLE_ARN_RE.match(role_arn) if isinstance(role_arn, str) else None
        if not match or match.group(1) != account_id:
            raise ApiError(400, 'invalid_request', 'role_arn must be an IAM role ARN in the account being registered')
    external_id = body.get('external_id')
    if external_id is not None and (not isinstance(external_id, str) or not EXTERNAL_ID_RE.match(external_id)):
        raise ApiError(400, 'invalid_request',
                       'external_id must be 16 to 64 characters from A-Z a-z 0-9 + = , . @ : / -')
    return {'alias': alias, 'regions': regions or None, 'allowed_groups': groups, 'role_arn': role_arn,
            'external_id': external_id}


def _list_of_str(body: Dict[str, Any], key: str, limit: int) -> list:
    value = body.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value) or len(value) > limit:
        raise ApiError(400, 'invalid_request', f'{key} must be a list of at most {limit} strings')
    return value


def _verify(ctx: RequestContext, registry: Any, account_id: str) -> Dict[str, Any]:
    """Verify right after registering. The spoke role usually does not exist yet, so a failure is data, not an error."""
    try:
        return to_plain(registry.verify(ctx, account_id))
    except Exception as exc:  # noqa: BLE001 - reported to the caller as the verify result
        return {'ok': False, 'error': getattr(exc, 'reason', None) or type(exc).__name__}


def _account_summary(view: Any, *, approver: bool = False) -> Dict[str, Any]:
    """The public form of an account. The organization keys appear on members only, so an account without an
    organization keeps its six keys; an approver also sees the last error."""
    data = to_plain(view)
    is_hub = data['is_hub'] if 'is_hub' in data else not data.get('role_arn')
    out = {
        'account_id': data.get('account_id'),
        'alias': data.get('alias'),
        'regions': list(data.get('regions') or []),
        'status': data.get('status'),
        'last_verified_at': data.get('last_verified_at'),
        'is_hub': bool(is_hub),
    }
    if data.get('org_id'):
        out.update({'source': data.get('source') or '', 'org_id': data['org_id'], 'ou_id': data.get('ou_id') or '',
                    'ou_path': list(data.get('ou_path') or []), 'org_state': data.get('org_state') or ''})
    if approver and data.get('last_error'):
        out['last_error'] = data['last_error']
    return out


def _map_account_error(exc: Exception) -> ApiError:
    name = type(exc).__name__
    if name in _ACCOUNT_ERRORS:
        status, code, message = _ACCOUNT_ERRORS[name]
        return ApiError(status, code, message or str(getattr(exc, 'reason', '') or code))
    if name == 'AccountAccessError':
        return ApiError(502, 'account_access_error', str(getattr(exc, 'reason', '') or 'Could not assume the spoke role'))
    if isinstance(exc, ValueError):
        return ApiError(400, 'invalid_request', str(exc))
    logger.error('Unexpected account registry failure: %s', type(exc).__name__, exc_info=exc)
    return ApiError(500, 'account_registry_error', 'The account registry failed to process the request')
