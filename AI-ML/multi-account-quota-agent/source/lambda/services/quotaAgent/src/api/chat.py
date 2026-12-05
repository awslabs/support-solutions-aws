# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Chat routes: ask a question, and clear a conversation."""

import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple

from accounts.selection import MAX_RESOLVED_ACCOUNTS
from agent.model_capabilities import DEGRADED
from agent.model_config import ModelConfigError
from api import deps
from api import workloads as workload_routes
from api.common import audit, parse_selection, resolve_selection, start_request, valid_session_id
from api.http import ApiError, json_body
from context import RequestContext
from data.models import AgentResponse
from errors import AgentOperationError, ErrorCategory
from errors.bedrock import audit_error_for_reason, audit_error_value, describe_model_problem
from observability import emit_metric
from validation import ResponseSanitizer
from validation.validators import ValidationError

logger = logging.getLogger(__name__)

Result = Tuple[int, Optional[Dict[str, Any]]]

MAX_MESSAGE_LEN = 4096
MODEL_RETRY_AFTER_SECONDS = 5
# API Gateway cuts a call at 29 s without stopping the Lambda. A failed attempt is only replayed (the whole
# tool loop runs again) while this much of the turn is still unspent, so a retry cannot run into the gateway.
RETRY_ONLY_BEFORE_SECONDS = 10.0

_INJECTION_PATTERNS = (
    re.compile(r'ignore (?:all )?(?:previous|prior|above) instructions', re.IGNORECASE),
    re.compile(r'system:\s*(?:you are|act as|pretend)', re.IGNORECASE),
    re.compile(r'<\s*system\s*>', re.IGNORECASE),
    re.compile(r'(?:disregard|override) (?:the )?(?:system|safety) (?:prompt|rules)', re.IGNORECASE),
)


def validate_message(message: Any) -> str:
    """Reject hostile or out-of-bounds input before it reaches the model."""
    if not isinstance(message, str):
        raise ValidationError('message must be a string')
    cleaned = ''.join(c for c in message.strip() if c in '\n\t' or c >= ' ')
    if not cleaned:
        raise ValidationError('message must be non-empty')
    if len(cleaned) > MAX_MESSAGE_LEN:
        raise ValidationError(f'message length must be <= {MAX_MESSAGE_LEN} characters')
    if any(pattern.search(cleaned) for pattern in _INJECTION_PATTERNS):
        raise ValidationError('message rejected: contains prompt-injection pattern')
    return cleaned


@dataclass(frozen=True)
class _ChatRequest:
    """What a chat request resolved to: the accounts and Regions the agent works in and the notes about how it got there."""
    accounts: List[str]
    regions: List[str]
    workload_scope: Optional[Any] = None
    selection_note: str = ''
    selection: Optional[Dict[str, Any]] = None          # {"matched", "used", "truncated"}; present only when truncated
    audit_details: Dict[str, Any] = field(default_factory=dict)


def _resolve_chat_request(ctx: RequestContext, body: Dict[str, Any]) -> _ChatRequest:
    """Selectors to accounts and the workload scope.

    Every selector must yield an account the caller may use (one uniform 404 otherwise). The agent receives at most
    MAX_RESOLVED_ACCOUNTS accounts; when the selection is larger the request says so (`selection` in the answer, a note to
    the model). With a workload the selectors are expanded in full first, so that their intersection with the workload is
    complete, and the cap is applied to that intersection."""
    selectors, regions = parse_selection(body)
    scoped = body.get('workload_id') not in (None, '')
    resolution = resolve_selection(ctx, selectors, cap=None if scoped else MAX_RESOLVED_ACCOUNTS)
    accounts, matched = list(resolution.account_ids), resolution.matched
    workload_scope, accounts, regions = workload_routes.chat_scope(ctx, body, accounts, regions)
    if scoped and selectors:                    # the selection that is inside the workload
        matched = len(accounts)
    truncated = bool(selectors) and (matched > len(accounts) or len(accounts) > MAX_RESOLVED_ACCOUNTS)
    accounts = accounts[:MAX_RESOLVED_ACCOUNTS] if selectors else accounts
    details: Dict[str, Any] = {}
    if selectors:
        details.update(selectors=list(selectors), matched=matched)
    if workload_scope is not None:
        details['workload_id'] = workload_scope.workload_id
    return _ChatRequest(
        accounts=accounts, regions=regions, workload_scope=workload_scope, audit_details=details,
        selection_note=(f"The user's selection matches {matched} accounts; this analysis uses the first {len(accounts)}."
                        if truncated else ''),
        selection={'matched': matched, 'used': len(accounts), 'truncated': True} if truncated else None)


def query(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    body = json_body(event)
    try:
        message = validate_message(body.get('message', ''))
    except ValidationError as exc:
        raise ApiError(400, 'invalid_request', str(exc)) from exc
    request = _resolve_chat_request(ctx, body)
    start_request(ctx)

    turn = run_chat_turn(ctx, message, request.accounts, request.regions, selection_note=request.selection_note,
                         workload_scope=request.workload_scope, audit_details=request.audit_details)
    _record_tokens(ctx, turn.usage)
    answer: Dict[str, Any] = {'response': turn.message, 'session_id': ctx.session_id, 'usage': turn.usage}
    if request.selection is not None:
        answer['selection'] = request.selection
    return 200, answer


def run_chat_turn(ctx: RequestContext, message: str, accounts: Sequence[str], regions: Sequence[str], *,
                  selection_note: str = '', workload_scope: Optional[Any] = None,
                  audit_details: Optional[Dict[str, Any]] = None) -> AgentResponse:
    """Run one model turn for ctx, audit it, and return the sanitized answer.

    `selection_note` and `workload_scope` are handed to the agent only when set, and
    `audit_details` (selectors, matched, workload_id) are added to the details of the success record.

    Raises ApiError for model failures. Each retry builds a new Strands Agent from the
    unchanged stored history, so a failed attempt leaves no partial turn behind.

    A model failure is answered by its cause: 503 model_unavailable for a configuration problem and for a
    turn that ran out of time, 400 input_too_long, 429 model_throttled, 500 agent_error for the rest. Only configuration
    reasons raise the ModelConfigError metric (the input of ModelConfigErrorAlarm).
    """
    started = time.monotonic()
    try:
        model_id = deps.chat_model_id()
    except ModelConfigError as exc:
        _model_config_failure(ctx, exc, started, audit_details)
    extras: Dict[str, Any] = {}
    if selection_note:
        extras['selection_note'] = selection_note
    if workload_scope is not None:
        extras['workload_scope'] = workload_scope

    def attempt() -> AgentResponse:
        try:
            return deps.agent(model_id).invoke(message, ctx.session_id, accounts, regions, **extras)
        except Exception as exc:
            # A failed attempt was still billed; count what it spent so the daily cap is not understated.
            partial = getattr(exc, 'partial_usage', None)
            if partial:
                _record_tokens(ctx, partial)
            raise

    try:
        turn = deps.error_handler().execute_with_retry_sync(
            operation=attempt,
            max_retries=2,
            operation_name='agent.invoke',
            may_retry=lambda: time.monotonic() - started < RETRY_ONLY_BEFORE_SECONDS,
        )
    except AgentOperationError as exc:
        _raise_model_failure(ctx, exc, model_id, started, audit_details)

    turn.message = ResponseSanitizer.sanitize_text(turn.message, mask_account_ids=False)
    details: Dict[str, Any] = {'accounts': list(accounts), 'regions': list(regions), **(audit_details or {})}
    if turn.usage.get('degraded'):
        details['model_degraded'] = list(turn.usage['degraded'])
    audit(ctx, 'chat.query', 'success', resource={'session_id': ctx.session_id}, details=details,
          model={k: turn.usage[k] for k in ('model_id', 'input_tokens', 'output_tokens',
                                            'cache_read_tokens', 'cache_write_tokens')},
          tools=turn.tool_calls, prompt=message, response=turn.message, latency_ms=_elapsed_ms(started))
    emit_metric('ChatTurn', 1, 'Count')
    return turn


def _stack_region() -> str:
    return os.environ.get('AWS_REGION', '')


def _model_config_failure(ctx: RequestContext, exc: ModelConfigError, started: float,
                          audit_details: Optional[Dict[str, Any]] = None) -> NoReturn:
    """The configured model id is missing or malformed: 503 model_unavailable, audited and counted; never a fallback."""
    audit(ctx, 'chat.query', 'error', resource={'session_id': ctx.session_id}, error=audit_error_for_reason(exc.reason),
          details={'reason': exc.reason, 'bedrock_error_code': '', 'degraded': [], **(audit_details or {})},
          latency_ms=_elapsed_ms(started))
    emit_metric('ChatError', 1, 'Count', {'Category': ErrorCategory.MODEL_CONFIG.value})
    emit_metric('ModelConfigError', 1, 'Count')
    # The id is not echoed: it failed validation, so it may be anything.
    raise ApiError(503, 'model_unavailable', describe_model_problem(exc.reason, '', _stack_region()),
                   reason=exc.reason, model_id='') from exc


def _raise_model_failure(ctx: RequestContext, exc: AgentOperationError, model_id: str, started: float,
                         audit_details: Optional[Dict[str, Any]] = None) -> NoReturn:
    agent_error = exc.agent_error
    category = agent_error.category
    details = agent_error.details or {}
    reason = details.get('reason')
    fields: Dict[str, Any] = {}
    if reason:
        fields = {'details': {'reason': reason, 'bedrock_error_code': details.get('bedrock_error_code', ''),
                              'degraded': sorted(DEGRADED.disabled(model_id)), **(audit_details or {})},
                  'model': {'model_id': model_id}}
    elif audit_details:
        fields = {'details': dict(audit_details)}
    audit(ctx, 'chat.query', 'error', resource={'session_id': ctx.session_id}, error=audit_error_value(agent_error),
          latency_ms=_elapsed_ms(started), **fields)
    emit_metric('ChatError', 1, 'Count', {'Category': category.value})
    if category is ErrorCategory.MODEL_CONFIG:
        emit_metric('ModelConfigError', 1, 'Count')
    if category is ErrorCategory.RATE_LIMIT:
        raise ApiError(429, 'model_throttled', agent_error.user_message,
                       headers={'Retry-After': str(MODEL_RETRY_AFTER_SECONDS)},
                       retry_after_seconds=MODEL_RETRY_AFTER_SECONDS) from exc
    text = describe_model_problem(reason, model_id, _stack_region()) if reason else agent_error.user_message
    if category is ErrorCategory.MODEL_CONFIG or reason == 'too_slow':
        raise ApiError(503, 'model_unavailable', text, reason=reason, model_id=model_id) from exc
    if reason == 'input_too_long':
        raise ApiError(400, 'input_too_long', text) from exc
    if reason in ('conversation_invalid', 'model_rejected_request', 'guardrail_blocked'):
        raise ApiError(500, 'agent_error', text) from exc
    raise ApiError(500, 'agent_error', agent_error.user_message) from exc


def clear_session(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    session_id = params.get('session_id', '')
    if not valid_session_id(session_id):
        raise ApiError(400, 'invalid_request', 'session_id must be 8-100 letters, digits or hyphens')
    existed = deps.session_store().delete(ctx.actor.sub, session_id)
    audit(ctx, 'chat.session_cleared', 'success', resource={'session_id': session_id}, details={'existed': existed})
    return 204, None


def _record_tokens(ctx: RequestContext, usage: Dict[str, Any]) -> None:
    """Count the turn's tokens against the daily cap. The answer is already paid for, so a failure here is logged, not raised."""
    input_side = usage['input_tokens'] + usage['cache_read_tokens'] + usage['cache_write_tokens']
    try:
        deps.limiter().record_tokens(ctx.actor.sub, input_side, usage['output_tokens'])
    except Exception:  # noqa: BLE001 - see docstring
        logger.exception('Could not record token usage')
        emit_metric('UsageRecordFailed', 1, 'Count')


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
