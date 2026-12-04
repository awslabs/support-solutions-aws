# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool for requesting quota increases, gated by code-level checks rather than prompt instructions.

Gate order: deployment flag, approver group, input validation, quota exists and is adjustable, value above the current limit,
magnitude cap, duplicate request, confirmation. The audit record is written before the AWS call and the call is not made if
that record cannot be written.

What the model can and cannot do. The tool the model calls (`request_quota_increase`) has no argument that confirms and none
that lifts the cap: text that the model reads (a log line, an account name) can ask it to call the tool, but cannot hand it the
words that submit a request. The first call for a request prepares it and submits nothing; the same call from a LATER request
of the same approver, within ten minutes, submits it (`IncreaseProposals`: the proposal records the correlation id of the
request that made it, and a call in that same request does not count). A later request is a new message of the signed-in
approver, so a single answer of the model, however it was steered, cannot both prepare and submit. This is a safeguard and not
an authentication of the person: the later message can be any message, and the model repeats the call. What remains is what
bounds every request: the flag is off by default, only members of the approver group can use it, a request is capped at five
times the current limit (MAX_QUOTA_INCREASE_MULTIPLE) with no way around the cap for the model, and the pre-call audit
record names the approver. Code that an approver configured (the pipeline's automatic increases)
calls `submit_quota_increase` with `confirm='yes'` and, where the approver allowed it, `override_cap`.
"""

import hashlib
import json
import logging
import math
import os
import re
import time
from typing import Any, Callable, Dict, Optional

from botocore.exceptions import ClientError
from strands import tool

from accounts.factory import get_client_factory
from accounts.models import ACCOUNT_ID_RE, HUB_ACCOUNT_ID, HUB_ADDRESSES
from audit import AuditUnavailable, AuditWriter, events
from audit.redact import redact

logger = logging.getLogger(__name__)

DEFAULT_APPROVER_GROUP = 'quota-approvers'
_CODE_PATTERN = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_MAX_REASON_CHARS = 500
_MAX_TICKET_CHARS = 100
# Error classes the account layer raises when an account is unknown, not permitted or cannot be assumed.
_ACCOUNT_ERROR_NAMES = {'AccountNotFound', 'AccountForbidden', 'AccountAccessError', 'AmbiguousHandle'}

PROPOSAL_TTL_SECONDS = 600
_PROPOSAL_PK = 'INCREASE#PROPOSAL'
_CONDITION_FAILED = 'ConditionalCheckFailedException'

_audit: Optional[AuditWriter] = None


def default_audit_writer() -> AuditWriter:
    global _audit
    if _audit is None:
        _audit = AuditWriter()
    return _audit


class IncreaseProposals:
    """The requests that the tool prepared and has not submitted yet, in the state table (pk INCREASE#PROPOSAL, sk the digest of
    the actor and the request, a numeric `ttl` that is compared with the clock because the deletion of an expired item lags).

    `confirm_or_propose` answers 'confirmed' when a proposal made by an EARLIER request of the same actor for the same request
    existed and is now used up (a conditional delete, so two confirmations at once submit one request), 'proposed' when it
    stored one now, and 'already_proposed' when this very request made it a moment ago. Nothing else is stored: no argument of
    the request, no free text."""

    def __init__(self, table_name: Optional[str] = None, client: Any = None, clock: Callable[[], float] = time.time):
        self._table = table_name or os.environ.get('STATE_TABLE', '')
        self._client = client
        self._clock = clock

    def _ddb(self) -> Any:
        if self._client is None:
            self._client = get_client_factory().client('dynamodb')
        return self._client

    @staticmethod
    def fingerprint(ctx: Any, service_code: str, quota_code: str, desired_value: float, account_id: str, region: str) -> str:
        return hashlib.sha256(json.dumps([ctx.actor.sub, service_code, quota_code, float(desired_value), account_id, region],
                                         separators=(',', ':')).encode('utf-8')).hexdigest()

    def confirm_or_propose(self, ctx: Any, fingerprint: str) -> str:
        if not self._table:
            raise RuntimeError('STATE_TABLE is not configured')
        key = {'pk': {'S': _PROPOSAL_PK}, 'sk': {'S': fingerprint}}
        now = int(self._clock())
        ddb = self._ddb()
        stored = ddb.get_item(TableName=self._table, Key=key, ConsistentRead=True).get('Item')
        if stored and int(stored['ttl']['N']) >= now:
            if stored['correlation_id']['S'] == ctx.correlation_id:
                return 'already_proposed'
            try:
                ddb.delete_item(TableName=self._table, Key=key,
                                ConditionExpression='correlation_id = :c AND #ttl >= :now',
                                ExpressionAttributeNames={'#ttl': 'ttl'},
                                ExpressionAttributeValues={':c': stored['correlation_id'], ':now': {'N': str(now)}})
                return 'confirmed'
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != _CONDITION_FAILED:
                    raise                                # used by a concurrent call, or replaced: prepare it again below
        try:
            ddb.put_item(TableName=self._table,
                         Item={**key, 'correlation_id': {'S': ctx.correlation_id}, 'actor': {'S': ctx.actor.sub},
                               'ttl': {'N': str(now + PROPOSAL_TTL_SECONDS)}},
                         ConditionExpression='attribute_not_exists(pk) OR #ttl < :now',
                         ExpressionAttributeNames={'#ttl': 'ttl'}, ExpressionAttributeValues={':now': {'N': str(now)}})
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != _CONDITION_FAILED:
                raise
            return 'already_proposed'
        return 'proposed'


_proposals: Optional[IncreaseProposals] = None


def default_proposals() -> IncreaseProposals:
    global _proposals
    if _proposals is None:
        _proposals = IncreaseProposals()
    return _proposals


def _allow_increase() -> bool:
    """Code-level kill switch. Defaults to false; must be set explicitly."""
    return os.environ.get('ALLOW_QUOTA_INCREASE', 'false').lower() == 'true'


def _max_increase_multiple() -> float:
    """Ceiling on desired_value relative to current_limit. Defaults to 5x.

    Nothing else in this tool bounds how large a single increase request can be, only that it must exceed
    the current limit. Without this, a bad forecast (or a hallucinated tool call) could request an
    arbitrarily large jump on any auto-adjustable quota. Configurable via MAX_QUOTA_INCREASE_MULTIPLE;
    set to 0 to disable (not recommended).
    """
    try:
        return float(os.environ.get('MAX_QUOTA_INCREASE_MULTIPLE', '5'))
    except ValueError:
        return 5.0


def is_increase_approver(ctx: Any) -> bool:
    group = os.environ.get('INCREASE_APPROVER_GROUP', DEFAULT_APPROVER_GROUP)
    return group in ctx.actor.groups


def _account_problem(exc: Exception) -> Optional[str]:
    """The safe reason text when exc is an account-layer error, otherwise None."""
    if type(exc).__name__ not in _ACCOUNT_ERROR_NAMES:
        return None
    return str(getattr(exc, 'reason', '') or 'account is not available')[:200]


def _console_url(service_code: str, quota_code: str, suffix: str = '') -> str:
    return f'https://console.aws.amazon.com/servicequotas/home/services/{service_code}/quotas/{quota_code}{suffix}'


class _Attempt:
    """One increase request: carries the audit context so every exit records the same resource."""

    def __init__(self, ctx: Any, audit: AuditWriter, service_code: str, quota_code: str, account_id: str, region: str):
        self.ctx = ctx
        self.audit = audit
        self.account_id = account_id
        self.resource = {
            'service_code': service_code, 'quota_code': quota_code,
            # The hub is recorded by its real id when known; "target" says whether the call went through a role.
            'account_id': account_id or os.environ.get('HUB_ACCOUNT_ID') or HUB_ACCOUNT_ID,
            'target': 'spoke' if account_id else 'hub',
            'region': region or getattr(ctx, 'region', ''),
        }
        self.details: Dict[str, Any] = {'approver_sub': ctx.actor.sub, 'approver_username': ctx.actor.username}

    def retarget(self, account_id: str) -> None:
        """The account the request really goes to, once a name that the caller gave (an alias, a label) was resolved."""
        self.account_id = account_id
        self.resource['account_id'] = account_id or os.environ.get('HUB_ACCOUNT_ID') or HUB_ACCOUNT_ID
        self.resource['target'] = 'spoke' if account_id else 'hub'

    def refuse(self, status: str, code: str, reason: str, *, outcome: str = events.REFUSED,
               **response: Any) -> Dict[str, Any]:
        self.audit.record(self.ctx, events.QUOTA_INCREASE_REFUSED, outcome=outcome, resource=self.resource,
                          details={**self.details, 'reason_code': code, 'reason': reason})
        return {'status': status, 'reason': reason, **response}

    def account_error(self, problem: str) -> Dict[str, Any]:
        self.audit.record(self.ctx, events.QUOTA_INCREASE_REFUSED, outcome=events.DENIED, resource=self.resource,
                          details={**self.details, 'reason_code': 'account_access', 'reason': problem})
        return {'status': 'ACCOUNT_ACCESS_ERROR', 'account_id': self.account_id, 'reason': problem}


def submit_quota_increase(ctx: Any, service_code: str, quota_code: str, desired_value: float, *,
                          confirm: str = 'no', account_id: str = '', region: str = '',
                          reason: Optional[str] = None, ticket_reference: Optional[str] = None,
                          override_cap: str = 'no', audit: Optional[AuditWriter] = None,
                          factory: Any = None, proposals: Optional[IncreaseProposals] = None) -> Dict[str, Any]:
    """Run every gate and, if all pass, submit the request. Returns the result as a dict.

    The target is the account this agent runs in unless account_id names a registered account (its ID, or an alias or a label
    that the caller may use); the client factory refuses unregistered accounts and the spoke role must itself allow increases.

    With `proposals` (what the tool passes) the request is confirmed by a second call from a later request instead of by
    `confirm`, and `override_cap` cannot lift the cap; without it (the pipeline) `confirm='yes'` is the approver's configured
    decision.
    """
    audit = audit or default_audit_writer()
    account_id = '' if account_id in HUB_ADDRESSES else account_id
    attempt = _Attempt(ctx, audit, service_code, quota_code, account_id, region)
    reason_text = redact(reason or '')[:_MAX_REASON_CHARS]
    ticket_text = redact(ticket_reference or '')[:_MAX_TICKET_CHARS]

    if not _allow_increase():
        return attempt.refuse(
            'REFUSED', 'flag_disabled', 'ALLOW_QUOTA_INCREASE flag is not enabled on this deployment',
            action_required='Set ALLOW_QUOTA_INCREASE=true on the agent function and redeploy to enable quota increase requests.')
    if not is_increase_approver(ctx):
        return attempt.refuse(
            'REFUSED', 'not_approver', 'The caller is not a member of the quota increase approver group',
            outcome=events.DENIED,
            action_required='Ask a member of the approver group to submit this request.')
    if proposals is None and confirm != 'yes':
        return attempt.refuse(
            'REFUSED', 'not_confirmed', 'Missing explicit confirmation',
            action_required="Re-call this tool with confirm='yes' to authorize the request.")
    if not (_CODE_PATTERN.match(service_code or '') and _CODE_PATTERN.match(quota_code or '')):
        return attempt.refuse('INVALID', 'invalid_code', 'service_code and quota_code must be 1 to 64 characters of letters, digits, dot, dash or underscore')
    if not isinstance(desired_value, (int, float)) or not math.isfinite(desired_value) or desired_value <= 0:
        return attempt.refuse('INVALID', 'invalid_value', 'desired_value must be a positive finite number')

    factory = factory or get_client_factory()
    if account_id and not ACCOUNT_ID_RE.match(account_id):
        try:                                           # an alias or a label: the id it names among the accounts the caller may use
            account_id = _named_account(factory, ctx, account_id)
        except Exception as exc:
            problem = _account_problem(exc)
            return attempt.account_error(problem) if problem else _error(attempt, exc, 'lookup_failed')
        attempt.retarget(account_id)
    try:
        sq = factory.client('service-quotas', account_id=account_id, region=region)
        quota_info = sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota']
    except ClientError as exc:
        if exc.response.get('Error', {}).get('Code') == 'NoSuchResourceException':
            return attempt.refuse(
                'NOT_FOUND', 'not_found', f'No quota found for {service_code}/{quota_code}',
                suggestion='Verify service_code and quota_code via the Service Quotas console.')
        return _error(attempt, exc, 'lookup_failed')
    except Exception as exc:
        problem = _account_problem(exc)
        return attempt.account_error(problem) if problem else _error(attempt, exc, 'lookup_failed')

    if not quota_info.get('Adjustable', False):
        return attempt.refuse(
            'NOT_SUPPORTED', 'not_adjustable', 'This quota does not support programmatic increases',
            manual_instructions=(
                "1. Open the AWS Service Quotas console\n"
                "2. Navigate to the quota page\n"
                "3. Click 'Request quota increase' and submit a support case"),
            console_url=_console_url(service_code, quota_code))

    current_limit = float(quota_info.get('Value', 0))
    if desired_value <= current_limit:
        return attempt.refuse('INVALID', 'not_above_limit',
                              f'desired_value {desired_value} must exceed current limit {current_limit}')

    max_multiple = _max_increase_multiple()
    if max_multiple > 0 and current_limit > 0 and desired_value > current_limit * max_multiple:
        # The tool cannot lift the cap: only code that an approver configured (no `proposals`) can, with a reason.
        if proposals is not None or override_cap != 'yes' or not reason_text.strip():
            cap_value = current_limit * max_multiple
            if proposals is not None:
                action = (f'Request {cap_value} or less. A larger request needs an administrator: the cap is the stack setting '
                          'MAX_QUOTA_INCREASE_MULTIPLE, or a request in the Service Quotas console.')
            else:
                action = (f"Re-call with override_cap='yes' and a non-empty reason to request beyond "
                          f'the cap, or request {cap_value} or less.')
            return attempt.refuse(
                'REFUSED', 'over_cap',
                f'desired_value {desired_value} exceeds {max_multiple}x current limit {current_limit} (cap: {cap_value})',
                action_required=action)

    pending = _pending_request(sq, service_code, quota_code)
    if pending is not None:
        return attempt.refuse(
            'ALREADY_PENDING', 'already_pending', 'A pending request already exists for this quota',
            request_id=pending.get('Id'), existing_status=pending.get('Status'),
            existing_desired_value=pending.get('DesiredValue'),
            message='A pending request already exists for this quota - no new request submitted.',
            console_url=_console_url(service_code, quota_code))

    if proposals is not None:
        try:
            state = proposals.confirm_or_propose(ctx, proposals.fingerprint(
                ctx, service_code, quota_code, desired_value, account_id, region))
        except Exception as exc:  # noqa: BLE001 - without the confirmation step nothing is submitted
            logger.error('Quota increase confirmation unavailable: %s', type(exc).__name__)
            return attempt.refuse(
                'REFUSED', 'confirmation_unavailable',
                'The confirmation step is unavailable, so no request was submitted',
                action_required='Retry later; requests are only submitted when they can be confirmed.')
        if state != 'confirmed':
            return attempt.refuse(
                'CONFIRMATION_REQUIRED', 'awaiting_confirmation',
                'Prepared, not submitted: the request needs the confirmation of the user',
                proposal={'service_code': service_code, 'quota_code': quota_code, 'account_id': attempt.resource['account_id'],
                          'region': attempt.resource['region'], 'current_limit': current_limit,
                          'desired_value': float(desired_value)},
                expires_in_minutes=PROPOSAL_TTL_SECONDS // 60,
                next_step=('Show the user exactly this request and ask "Would you like me to submit this request?". '
                           + ('This same message already prepared it, so wait for the reply. ' if state == 'already_proposed' else '')
                           + 'Only if the user confirms in a later message, call the tool again with exactly the same arguments.'))

    attempt.details.update({
        'desired_value': float(desired_value), 'current_limit': current_limit, 'reason': reason_text,
        'ticket_reference': ticket_text, 'override_cap': override_cap == 'yes',
    })
    try:
        audit.record(ctx, events.QUOTA_INCREASE_REQUESTED, outcome=events.SUCCESS, resource=attempt.resource,
                     details={**attempt.details, 'phase': 'pre_call'}, fail_closed=True)
    except AuditUnavailable:
        return {'status': 'REFUSED', 'reason': 'The audit trail is unavailable, so no request was submitted',
                'action_required': 'Retry later; requests are only submitted when they can be recorded.'}

    try:
        requested = sq.request_service_quota_increase(
            ServiceCode=service_code, QuotaCode=quota_code, DesiredValue=float(desired_value))['RequestedQuota']
    except Exception as exc:
        return _submit_failed(attempt, exc)

    audit.record(ctx, events.QUOTA_INCREASE_REQUESTED, outcome=events.SUCCESS, resource=attempt.resource,
                 details={**attempt.details, 'phase': 'post_call', 'request_id': requested.get('Id'),
                          'request_status': requested.get('Status')})
    request_id = requested.get('Id')
    return {
        'status': requested.get('Status'),
        'request_id': request_id,
        'service_code': service_code,
        'quota_code': quota_code,
        'account_id': attempt.resource['account_id'],
        'current_limit': current_limit,
        'desired_value': float(desired_value),
        'console_url': _console_url(service_code, quota_code, f'/request-history/{request_id}'),
        'message': f"Quota increase request submitted successfully (status: {requested.get('Status')}). "
                   'Typical AWS approval time is 24-48 hours.',
    }


def _named_account(factory: Any, ctx: Any, name: str) -> str:
    """The account id (or '' for the hub) that `name` stands for among the accounts the caller may use. A factory without a
    registry (a test double) cannot resolve names, so the name is left to its own refusal."""
    registry = getattr(factory, 'registry', None)
    resolve = getattr(registry, 'resolve_handle', None)
    if resolve is None:
        return name
    resolved = resolve(ctx, name)
    return '' if resolved in HUB_ADDRESSES else resolved


def _pending_request(sq: Any, service_code: str, quota_code: str) -> Optional[Dict[str, Any]]:
    """An open request for this quota, or None. A failed lookup is not fatal: AWS rejects true duplicates itself."""
    try:
        history = sq.list_requested_service_quota_change_history_by_quota(
            ServiceCode=service_code, QuotaCode=quota_code, MaxResults=20).get('RequestedQuotas', [])
    except Exception as exc:
        logger.warning('Could not check existing requests: %s', type(exc).__name__)
        return None
    return next((r for r in history if r.get('Status') in ('PENDING', 'CASE_OPENED')), None)


def _error_code(exc: Exception) -> str:
    response = getattr(exc, 'response', None)
    if isinstance(response, dict):
        return str(response.get('Error', {}).get('Code') or type(exc).__name__)
    return type(exc).__name__


def _error(attempt: _Attempt, exc: Exception, code: str) -> Dict[str, Any]:
    logger.error('Quota increase %s: %s', code, _error_code(exc))
    attempt.audit.record(attempt.ctx, events.QUOTA_INCREASE_REFUSED, outcome=events.ERROR, resource=attempt.resource,
                         details={**attempt.details, 'reason_code': code}, error=str(exc))
    return {'status': 'ERROR', 'error_code': _error_code(exc), 'message': redact(str(exc))[:300]}


def _submit_failed(attempt: _Attempt, exc: Exception) -> Dict[str, Any]:
    code = _error_code(exc)
    logger.error('Quota increase submit failed: %s', code)
    attempt.audit.record(attempt.ctx, events.QUOTA_INCREASE_REQUESTED, outcome=events.ERROR, resource=attempt.resource,
                         details={**attempt.details, 'phase': 'post_call', 'error_code': code}, error=str(exc))
    if code == 'ResourceAlreadyExistsException':
        return {'status': 'ALREADY_PENDING', 'reason': 'A pending request already exists for this quota'}
    result = {'status': 'ERROR', 'error_code': code, 'message': redact(str(exc))[:300]}
    if code in ('AccessDeniedException', 'AccessDenied') and attempt.account_id:
        result['action_required'] = ('The role in that account does not allow quota increase requests for this quota or Region. '
                                     'Redeploy its spoke stack with AllowIncreaseRequests=true to enable them, and list the Region '
                                     'in IncreaseRegions (the Region of the stack when it is empty).')
    return result


@tool
def request_quota_increase(
    service_code: str,
    quota_code: str,
    desired_value: float,
    account_id: str = "",
    region: str = "",
    reason: Optional[str] = None,
    ticket_reference: Optional[str] = None,
) -> str:
    """Prepare a quota increase request for the user to confirm, and submit it when the user has confirmed.

    The first call for a request submits NOTHING: it checks the request and returns CONFIRMATION_REQUIRED with what was
    prepared. Show the user exactly that, ask "Would you like me to submit this request?", and only when the user confirms in
    a later message call this tool again with exactly the same arguments; that call submits it. A call in the same message
    that prepared it does not submit.

    SAFETY: This tool refuses unless ALL of the following are true, checked in this order:
      1. The deployment has ALLOW_QUOTA_INCREASE=true
      2. The signed-in user belongs to the quota increase approver group
      3. The quota exists, is adjustable, and desired_value is above the current limit
      4. desired_value is within MAX_QUOTA_INCREASE_MULTIPLE x current_limit (default 5x); a larger request cannot be made here
      5. No request for this quota is already pending
      6. The user confirmed a request prepared by an earlier message (see above)
    Every request and every refusal is written to the audit trail, and the request is only sent to AWS
    after its audit record has been written.

    Args:
        service_code: AWS service code (e.g., 'ec2', 'lambda'). Required.
        quota_code: Specific quota code (e.g., 'L-1216C47A'). Required.
        desired_value: Requested new quota value. Required.
        account_id: Target account: its 12-digit ID, or its alias or label as the deployment notes write it. Leave empty for
            the account this agent runs in. A registered account is used only if its role allows increase requests.
        region: Target region. Leave empty for the default region.
        reason: Business justification for the increase. Optional.
        ticket_reference: Change or ticket number that approves the request. Optional.

    Returns:
        JSON string containing the request result, what was prepared, or the refusal reason.
    """
    result = submit_quota_increase(
        events.current_context(), service_code, quota_code, desired_value, account_id=account_id, region=region,
        reason=reason, ticket_reference=ticket_reference, proposals=default_proposals())
    return json.dumps(events.to_jsonable(result), indent=2)
