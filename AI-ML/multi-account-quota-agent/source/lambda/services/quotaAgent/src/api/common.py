# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pieces shared by the route handlers: caller authorization, auditing and request parsing."""

import dataclasses
import logging
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from accounts import selection
from accounts.models import AccountNotFound
from api import deps
from api.http import ApiError
from context import RequestContext
from limits import LimitExceeded
from observability import emit_metric
from validation import InputValidator
from validation.validators import ValidationError

logger = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,100}$')


def is_approver(ctx: RequestContext) -> bool:
    return os.environ.get('INCREASE_APPROVER_GROUP', 'quota-approvers') in ctx.actor.groups


def require_approver(ctx: RequestContext, action: str) -> None:
    """Refuse and audit a non-approver; the audit event names the attempted route."""
    if is_approver(ctx):
        return
    audit(ctx, 'auth.denied', 'denied', details={'attempted': action})
    raise ApiError(403, 'forbidden', 'This action requires membership of the approver group')


def audit(ctx: RequestContext, action: str, outcome: str, **fields: Any) -> None:
    """Write an audit event. The writer is fail-open by contract; a bug in it must still not fail the request."""
    try:
        deps.audit_writer().record(ctx, action, outcome=outcome, **fields)
    except Exception:  # noqa: BLE001 - see docstring
        logger.exception('Audit write raised for action %s', action)


def start_request(ctx: RequestContext) -> None:
    """Count one request against the caller's daily cap; a reached cap is audited and answered with 429."""
    try:
        deps.limiter().start_request(ctx.actor.sub)
    except LimitExceeded as exc:
        audit(ctx, 'limits.rate_limited', 'rate_limited',
              details={'kind': exc.kind, 'limit': exc.limit, 'used': exc.used, 'resets_at': exc.resets_at})
        emit_metric('DailyLimitReached', 1, 'Count', {'Kind': exc.kind})
        raise ApiError(429, 'daily_limit', f'Daily {exc.kind} limit reached; it resets at {exc.resets_at}',
                       limit=exc.limit, used=exc.used, resets_at=exc.resets_at) from exc


def to_plain(value: Any) -> Dict[str, Any]:
    """Dict view of a dataclass, namedtuple, mapping or plain object returned by another module."""
    if isinstance(value, dict):
        return dict(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if hasattr(value, '_asdict'):
        return dict(value._asdict())
    return dict(vars(value))


def parse_selection(body: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Validated optional `accounts` (selectors) and `regions` lists from a request body.

    The selectors come back normalised ('' becomes 'self') and unexpanded: pass them to resolve_selection.
    """
    selectors = _string_list(body, 'accounts', selection.MAX_SELECTORS)
    regions = _string_list(body, 'regions', 30)
    try:
        parsed = [s.value for s in selection.parse_selectors(selectors)]
        return parsed, [InputValidator.validate_region(r, required=True) for r in regions]
    except (ValidationError, ValueError) as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc


def resolve_selection(ctx: RequestContext, selectors: Sequence[str], *,
                      cap: Optional[int] = selection.MAX_RESOLVED_ACCOUNTS) -> selection.Resolution:
    """Expand selectors to the accounts the caller may use. A selector without an accessible match refuses the whole
    request with one answer for unknown and not-yours: no organization id, OU name, alias or count leaks."""
    if not selectors:
        return selection.Resolution(account_ids=(), matched=0, truncated=False, per_selector={})
    try:
        return selection.resolve(deps.account_registry(), ctx, selection.parse_selectors(selectors, limit=len(selectors)),
                                 cap=cap)
    except ValueError as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc
    except AccountNotFound as exc:
        raise ApiError(404, 'account_not_found', 'One or more selected accounts are not available to you') from exc


def authorize_accounts(ctx: RequestContext, accounts: Sequence[str]) -> None:
    """Every selected account must be one the caller may use. Unknown and forbidden look the same.

    A thin wrapper of resolve_selection, kept for one release for callers that still pass their own list on.
    """
    if accounts:
        resolve_selection(ctx, accounts, cap=None)


def _string_list(body: Dict[str, Any], key: str, limit: int) -> List[str]:
    value = body.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ApiError(400, 'invalid_request', f'{key} must be a list of strings')
    if len(value) > limit:
        raise ApiError(400, 'invalid_request', f'{key} accepts at most {limit} entries')
    return value


def valid_session_id(value: Optional[str]) -> bool:
    return bool(value) and SESSION_ID_RE.match(value) is not None
