# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Classification and plain-language description of Amazon Bedrock model failures.

Every real Bedrock failure reaches the code as a botocore ClientError whose class name is always `ClientError`, often
wrapped in a Strands EventLoopException, so the class name says nothing. The decision is made on `Error.Code`
(case-insensitive); the message text only separates the reasons of a ValidationException, because its wording is not a
documented contract (docs/MODELS.md, Troubleshooting).
"""

import logging
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from botocore.exceptions import ClientError
from strands.types.exceptions import MaxTokensReachedException

logger = logging.getLogger(__name__)

_MAX_CAUSE_DEPTH = 5
MAX_AUDIT_ERROR_CHARS = 500
GENERIC_MESSAGE = 'The AI model is not available. An administrator must check the model configuration.'

# Plain-language texts of the model problems. <id> is the configured model id, <Region> the stack Region; no account ids.
_MESSAGES = {
    'access_denied': (
        'Amazon Bedrock refused the call to {id} in {region}. Check that your account may use this model (the first use of '
        'an Anthropic model needs its use case details submitted in the Amazon Bedrock console), that the stack role may '
        'invoke it and that no service control policy blocks the Regions of the profile. See docs/MODELS.md, Troubleshooting.'),
    'use_case_form_required': (
        'Anthropic requires use case details before the first use of {id}. Submit them in the Amazon Bedrock console and '
        'try again.'),
    'marketplace_agreement_pending': (
        'The AWS Marketplace agreement for {id} is still being created. Wait a few minutes and try again.'),
    'model_not_found': (
        '{id} was not found in {region}, or its model version has reached the end of its life. Use an id or inference '
        'profile that this Region offers and that is still active (docs/MODELS.md, Lifecycle and end of life); a profile '
        'prefix must match the Region (docs/MODELS.md, Geography versus global).'),
    'invalid_model_id': (
        '{id} is not a valid Amazon Bedrock model id or inference profile id. If you used a geography prefix '
        '(us., eu., au., jp.), it must belong to the Region of the stack.'),
    'model_legacy': (
        'The model is marked Legacy by its provider and your account has not used it recently, so it is no longer '
        'available to you. Choose a current model (docs/MODELS.md).'),
    'needs_inference_profile': (
        '{id} cannot be called directly in {region}. Use an inference profile id (a geography prefix or global. in front of '
        'the model id).'),
    'tool_use_unsupported': (
        '{id} probably does not support tool use over the Converse API, which Multi-Account Quota Agent needs. Choose another model '
        '(docs/MODELS.md, What Multi-Account Quota Agent needs from a model).'),
    'model_rejected_request': (
        '{id} rejected the request. Details are in the audit trail of this request (docs/MODELS.md, Troubleshooting).'),
    'input_too_long': 'The conversation is too long for {id}. Clear the chat and try again.',
    'conversation_invalid': 'The stored conversation cannot be continued with {id}. Clear the chat and try again.',
    'too_slow': (
        '{id} took longer than the 22 seconds a chat answer may take. Ask a narrower question or choose a faster model '
        '(docs/MODELS.md, Limits).'),
    'quota_exceeded': 'The Amazon Bedrock quota for {id} is exhausted. Request an increase in Service Quotas or choose another model.',
    'max_tokens_reached': (
        'The reply of {id} was cut off at the output token limit. A model that reasons before it answers needs a larger '
        'MAX_OUTPUT_TOKENS (docs/MODELS.md).'),
    # Only the model probe reaches this reason: a guardrail that blocks a request answers with a stop reason, not an exception.
    'guardrail_blocked': (
        'The guardrail of this stack blocked the check request, so {id} was not tested. Review the guardrail '
        '(docs/MODELS.md, Troubleshooting) and run the check again.'),
    'not_configured': 'No model is configured. Set the ModelId stack parameter.',
}


class ModelTooSlow(Exception):
    """A chat turn used up its time budget before the model finished (raised by agent.core, reason `too_slow`)."""

    def __init__(self, model_id: str = ''):
        self.model_id = model_id
        super().__init__(f'model call exceeded the chat turn budget ({model_id})')


# reason -> (category value of errors.handler.ErrorCategory, HTTP status of the chat answer, retried by the error handler).
# MODEL_CONFIG reasons and too_slow answer 503 model_unavailable, input_too_long 400, throttled 429, the rest 500.
_REASONS = {
    'throttled': ('rate_limit', 429, False),
    'access_denied': ('model_config', 503, False),
    'use_case_form_required': ('model_config', 503, False),
    'marketplace_agreement_pending': ('model_config', 503, False),
    'model_not_found': ('model_config', 503, False),
    'model_legacy': ('model_config', 503, False),
    'needs_inference_profile': ('model_config', 503, False),
    'invalid_model_id': ('model_config', 503, False),
    'input_too_long': ('validation', 400, False),
    'conversation_invalid': ('model', 500, False),
    'tool_use_unsupported': ('model_config', 503, False),
    'model_rejected_request': ('model', 500, False),
    'quota_exceeded': ('model_config', 503, False),
    # The guardrail, not the model, refused: this says nothing about the model, so it is not a configuration reason of the model.
    'guardrail_blocked': ('model', 500, False),
    'too_slow': ('model', 503, False),
    'temporarily_unavailable': ('model', 500, True),
    'max_tokens_reached': ('model_config', 503, False),
    'unrecognized_bedrock_error': ('unknown', 500, False),
}

_CODE_REASONS = {
    'throttlingexception': 'throttled',
    'accessdeniedexception': 'access_denied',
    'ftuformnotfilled': 'use_case_form_required',
    'mpagreementbeingcreated': 'marketplace_agreement_pending',
    'resourcenotfoundexception': 'model_not_found',
    'servicequotaexceededexception': 'quota_exceeded',
    'modelnotreadyexception': 'temporarily_unavailable',
    'modeltimeoutexception': 'temporarily_unavailable',
    'modelerrorexception': 'temporarily_unavailable',
    'modelstreamerrorexception': 'temporarily_unavailable',
    'internalserverexception': 'temporarily_unavailable',
    'serviceunavailableexception': 'temporarily_unavailable',
}

# Operations of the Bedrock runtime. A ClientError of another service (the DynamoDB session store, for one) can carry the
# same code, for example ResourceNotFoundException, and must never read as a model configuration problem.
_BEDROCK_OPERATION_PREFIXES = ('converse', 'invokemodel', 'applyguardrail', 'counttokens', 'getasyncinvoke',
                               'startasyncinvoke')


@dataclass(frozen=True)
class ModelProblem:
    reason: str            # stable key of the table of reasons, for example access_denied
    error_code: str        # Error.Code of the Bedrock ClientError, '' when the failure is not a Bedrock code
    http_status: int
    transient: bool

    @property
    def category(self) -> str:
        """The value of errors.handler.ErrorCategory for this reason."""
        return _REASONS[self.reason][0]


def _problem(reason: str, error_code: str = '') -> ModelProblem:
    _category, status, transient = _REASONS[reason]
    return ModelProblem(reason=reason, error_code=error_code, http_status=status, transient=transient)


def _walk(exc: Optional[BaseException]) -> Iterator[BaseException]:
    """exc, then its .original_exception, __cause__ and __context__ breadth first, to depth 5."""
    seen = set()
    pending = [(exc, 0)]
    while pending:
        current, depth = pending.pop(0)
        if current is None or id(current) in seen or depth > _MAX_CAUSE_DEPTH:
            continue
        seen.add(id(current))
        yield current
        for nxt in (getattr(current, 'original_exception', None), current.__cause__, current.__context__):
            pending.append((nxt, depth + 1))


def find_client_error(exc: Optional[BaseException]) -> Optional[ClientError]:
    """The first botocore ClientError in exc, its .original_exception, __cause__ and __context__ (depth 5)."""
    return next((e for e in _walk(exc) if isinstance(e, ClientError)), None)


def find_cause(exc: Optional[BaseException], cls: type) -> Optional[BaseException]:
    """The first exception of class `cls` in exc, its .original_exception, __cause__ and __context__ (depth 5)."""
    return next((e for e in _walk(exc) if isinstance(e, cls)), None)


def _in_chain(exc: Optional[BaseException], class_name: str) -> bool:
    return any(type(e).__name__ == class_name for e in _walk(exc))


def _is_max_tokens(exc: BaseException) -> bool:
    return any(isinstance(e, MaxTokensReachedException) for e in _walk(exc))


def _is_legacy_refusal(message: str) -> bool:
    """A ResourceNotFoundException whose text says the model is marked Legacy and has not been used recently. The same
    code also reports a model that reached its end of life, which stays model_not_found: the code gates, the text only
    separates the two."""
    return 'legacy' in message or 'last 30 days' in message


def _validation_reason(message: str) -> str:
    """The reason of a ValidationException, from its lower-cased message, tested in the order of the table of reasons."""
    if 'on-demand throughput' in message:
        return 'needs_inference_profile'
    if 'model identifier is invalid' in message:
        return 'invalid_model_id'
    if 'too long' in message or 'too many tokens' in message:
        return 'input_too_long'
    if ('toolresult' in message or 'tooluse' in message) and any(w in message for w in ('exceed', 'expected', 'pair')):
        return 'conversation_invalid'
    if 'tool' in message and any(w in message for w in ('not support', 'does not support', "doesn't support",
                                                         'unsupported')):
        return 'tool_use_unsupported'
    return 'model_rejected_request'


def _error_detail(error: Optional[ClientError]) -> dict:
    response = getattr(error, 'response', None)
    detail = response.get('Error') if isinstance(response, dict) else None
    return detail if isinstance(detail, dict) else {}


def _error_code(error: Optional[ClientError]) -> str:
    return str(_error_detail(error).get('Code', '') or '')


def classify_model_error(exc: BaseException) -> Optional[ModelProblem]:
    """The ModelProblem for a Bedrock failure, or None when exc is not one.

    Decided by `Error.Code` of the ClientError inside exc (also inside a Strands EventLoopException), lower-cased, never
    by the class name of exc."""
    if _in_chain(exc, 'ModelTooSlow'):
        return _problem('too_slow')
    if _is_max_tokens(exc):
        return _problem('max_tokens_reached')
    error = find_client_error(exc)
    if _in_chain(exc, 'ContextWindowOverflowException'):
        # Strands decides this from the wording of the ValidationException, so the wrapper is the better evidence.
        return _problem('input_too_long', _error_code(error))
    if error is None:
        # Strands raises this one without a ClientError that a caller can reach in every code path.
        return _problem('throttled') if _in_chain(exc, 'ModelThrottledException') else None

    operation = str(getattr(error, 'operation_name', '') or '').lower()
    if operation and not operation.startswith(_BEDROCK_OPERATION_PREFIXES):
        return None
    detail = _error_detail(error)
    code = str(detail.get('Code', '') or '')
    reason = _CODE_REASONS.get(code.lower())
    if reason == 'model_not_found' and _is_legacy_refusal(str(detail.get('Message', '') or '').lower()):
        reason = 'model_legacy'
    if reason is not None:
        return _problem(reason, code)
    if code.lower() == 'validationexception':
        return _problem(_validation_reason(str(detail.get('Message', '') or '').lower()), code)
    logger.error('unrecognized Amazon Bedrock error code: %s', code or '(none)')
    return _problem('unrecognized_bedrock_error', code)


def describe_model_problem(reason: str, model_id: str, region: str) -> str:
    """The sentence shown to the user for a reason; never raw Bedrock text, an account id or a role ARN."""
    if reason == 'invalid_model_id' and not model_id:
        return 'The configured model id is not valid.'
    template = _MESSAGES.get(reason)
    if template is None:
        return GENERIC_MESSAGE
    return template.format(id=model_id, region=region)


def audit_error_for_reason(reason: str) -> str:
    """`model_config:<reason>` for a configuration reason (including `not_configured`), else `model:<reason>`."""
    config = reason == 'not_configured' or _REASONS.get(reason, ('',))[0] == 'model_config'
    return f"{'model_config' if config else 'model'}:{reason}"[:MAX_AUDIT_ERROR_CHARS]


def audit_error_value(agent_error: Any) -> str:
    """The value of the audit `error` field for a failed model call.

    `model_config:<reason>` for a configuration reason, `model:<reason>` for any other classified reason, and the bare
    error category when the failure was not classified. Never raw Bedrock text; the audit writer redacts it further."""
    reason = (getattr(agent_error, 'details', None) or {}).get('reason')
    if reason:
        return audit_error_for_reason(reason)
    category = getattr(agent_error, 'category', None)
    return str(getattr(category, 'value', category) or '')[:MAX_AUDIT_ERROR_CHARS]
