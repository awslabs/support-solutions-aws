# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Bedrock failures are classified by Error.Code of the ClientError, also when Strands wraps it."""

import pytest
from botocore.exceptions import ClientError
from strands.types.exceptions import (ContextWindowOverflowException, EventLoopException, MaxTokensReachedException,
                                      ModelThrottledException)

from errors.bedrock import (GENERIC_MESSAGE, ModelProblem, ModelTooSlow, audit_error_for_reason, audit_error_value,
                            classify_model_error, describe_model_problem, find_cause, find_client_error)
from errors.handler import AgentError, ErrorCategory, ErrorHandler


def client_error(code, message='x', operation='ConverseStream'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, operation)


def wrapped(inner):
    """What the Strands event loop raises around a model failure."""
    return EventLoopException(inner)


# code, message, reason, category, http status, transient
TABLE = [
    ('ThrottlingException', 'Too many requests', 'throttled', 'rate_limit', 429, False),
    ('AccessDeniedException', 'You do not have access', 'access_denied', 'model_config', 503, False),
    ('FTUFormNotFilled', 'fill the form', 'use_case_form_required', 'model_config', 503, False),
    ('MPAgreementBeingCreated', 'creating', 'marketplace_agreement_pending', 'model_config', 503, False),
    ('ResourceNotFoundException', 'no such model', 'model_not_found', 'model_config', 503, False),
    ('ServiceQuotaExceededException', 'quota', 'quota_exceeded', 'model_config', 503, False),
    ('ResourceNotFoundException', 'Access denied. This Model is marked by provider as Legacy and you have not been actively '
     'using the model in the last 30 days. Please upgrade to an active model on Amazon Bedrock', 'model_legacy', 
     'model_config', 503, False),
    ('ResourceNotFoundException', 'This model version has reached the end of its life. Please refer to the AWS '
     'documentation for more details.', 'model_not_found', 'model_config', 503, False),
    ('ModelNotReadyException', 'warming', 'temporarily_unavailable', 'model', 500, True),
    ('ModelTimeoutException', 'timeout', 'temporarily_unavailable', 'model', 500, True),
    ('ModelErrorException', 'error', 'temporarily_unavailable', 'model', 500, True),
    ('ModelStreamErrorException', 'stream', 'temporarily_unavailable', 'model', 500, True),
    ('InternalServerException', 'boom', 'temporarily_unavailable', 'model', 500, True),
    ('ServiceUnavailableException', 'down', 'temporarily_unavailable', 'model', 500, True),
    ('SomeNewException', 'unknown to us', 'unrecognized_bedrock_error', 'unknown', 500, False),
]

# ValidationException message, reason, category, http status
VALIDATION = [
    ('Invocation of model ID anthropic.claude-sonnet-4-6 with on-demand throughput isn’t supported. Retry your request '
     'with the ID or ARN of an inference profile', 'needs_inference_profile', 'model_config', 503),
    ('The provided model identifier is invalid.', 'invalid_model_id', 'model_config', 503),
    ('Input is too long for requested model.', 'input_too_long', 'validation', 400),
    ('prompt has too many tokens for this model', 'input_too_long', 'validation', 400),
    ('Expected toolResult blocks at messages.3.content for the following Ids: tooluse_abc', 'conversation_invalid',
     'model', 500),
    ('The number of toolResult blocks exceeds the number of toolUse blocks of the previous turn', 'conversation_invalid',
     'model', 500),
    ('toolUse and toolResult do not pair', 'conversation_invalid', 'model', 500),
    ('This model does not support tool use', 'tool_use_unsupported', 'model_config', 503),
    ('The model doesn\'t support tool calling in streaming mode', 'tool_use_unsupported', 'model_config', 503),
    ('tools are unsupported for this model', 'tool_use_unsupported', 'model_config', 503),
    ('Malformed input request: extraneous key [foo] is not permitted', 'model_rejected_request', 'model', 500),
    ('', 'model_rejected_request', 'model', 500),
]


@pytest.mark.parametrize('code, message, reason, category, status, transient', TABLE)
def test_every_row_of_the_table_is_classified_by_its_code(code, message, reason, category, status, transient):
    problem = classify_model_error(client_error(code, message))
    assert problem == ModelProblem(reason=reason, error_code=code, http_status=status, transient=transient)
    assert problem.category == category


@pytest.mark.parametrize('code, message, reason, category, status, transient', TABLE)
def test_the_same_holds_inside_an_event_loop_exception(code, message, reason, category, status, transient):
    problem = classify_model_error(wrapped(client_error(code, message)))
    assert (problem.reason, problem.category, problem.http_status, problem.transient) == (
        reason, category, status, transient)


@pytest.mark.parametrize('message, reason, category, status', VALIDATION)
def test_validation_exceptions_are_told_apart_by_their_message(message, reason, category, status):
    for exc in (client_error('ValidationException', message), wrapped(client_error('ValidationException', message))):
        problem = classify_model_error(exc)
        assert (problem.reason, problem.category, problem.http_status) == (reason, category, status)
        assert problem.error_code == 'ValidationException' and problem.transient is False


def test_every_documented_code_is_classified_by_error_code():
    for code in ('ThrottlingException', 'AccessDeniedException', 'FTUFormNotFilled', 'MPAgreementBeingCreated',
                 'ResourceNotFoundException', 'ValidationException', 'ServiceQuotaExceededException',
                 'ModelNotReadyException', 'ModelTimeoutException', 'ModelErrorException', 'ModelStreamErrorException',
                 'InternalServerException', 'ServiceUnavailableException'):
        problem = classify_model_error(client_error(code, 'x'))
        assert problem is not None and problem.reason != 'unrecognized_bedrock_error', code
        assert problem.error_code == code


def test_the_class_name_of_the_exception_never_decides():
    # Every real Bedrock error is a ClientError, whatever went wrong.
    assert type(client_error('AccessDeniedException')).__name__ == 'ClientError'
    assert classify_model_error(client_error('AccessDeniedException')).reason == 'access_denied'
    # A plain exception that merely carries a Bedrock-looking name is not a Bedrock failure.
    fake = type('AccessDeniedException', (Exception,), {})('denied')
    assert classify_model_error(fake) is None
    assert classify_model_error(type('ModelTimeoutException', (Exception,), {})('t')) is None


@pytest.mark.parametrize('code', ['accessdeniedexception', 'ACCESSDENIEDEXCEPTION', 'AccessDeniedException'])
def test_codes_compare_case_insensitively(code):
    assert classify_model_error(client_error(code)).reason == 'access_denied'


def test_lower_case_throttling_code_from_strands_style_responses():
    assert classify_model_error(client_error('throttlingException')).reason == 'throttled'


def test_the_error_is_found_through_cause_context_and_original_exception():
    inner = client_error('ResourceNotFoundException')
    try:
        try:
            raise inner
        except ClientError as caught:
            raise RuntimeError('layer one') from caught
    except RuntimeError as outer:
        assert find_client_error(outer) is inner
        assert classify_model_error(outer).reason == 'model_not_found'
    try:
        try:
            raise inner
        except ClientError:
            raise RuntimeError('implicit context')
    except RuntimeError as outer:
        assert classify_model_error(outer).reason == 'model_not_found'
    assert classify_model_error(wrapped(wrapped(inner))).reason == 'model_not_found'


def test_a_client_error_of_another_service_is_not_a_model_problem():
    # The session store's DynamoDB ResourceNotFoundException must never page the model configuration alarm.
    assert classify_model_error(client_error('ResourceNotFoundException', 'table', operation='GetItem')) is None
    assert classify_model_error(wrapped(client_error('AccessDeniedException', 'x', operation='PutItem'))) is None


@pytest.mark.parametrize('operation', ['Converse', 'ConverseStream', 'InvokeModel', 'InvokeModelWithResponseStream',
                                       'ApplyGuardrail'])
def test_every_bedrock_runtime_operation_is_a_model_call(operation):
    assert classify_model_error(client_error('AccessDeniedException', 'x', operation=operation)).reason == 'access_denied'


def test_a_non_bedrock_failure_is_not_classified():
    for exc in (RuntimeError('boom'), ValueError('bad'), KeyError('k'), Exception('rate limit')):
        assert classify_model_error(exc) is None


def test_strands_throttling_is_throttled_with_or_without_the_client_error():
    assert classify_model_error(ModelThrottledException('slow down')).reason == 'throttled'
    try:
        try:
            raise client_error('ThrottlingException')
        except ClientError as caught:
            raise ModelThrottledException('slow down') from caught
    except ModelThrottledException as exc:
        problem = classify_model_error(exc)
    assert (problem.reason, problem.error_code, problem.http_status) == ('throttled', 'ThrottlingException', 429)


def test_a_context_window_overflow_is_input_too_long_whatever_the_wording():
    try:
        try:
            raise client_error('ValidationException', 'input length and `max_tokens` exceed context limit')
        except ClientError as caught:
            raise ContextWindowOverflowException(caught) from caught
    except ContextWindowOverflowException as exc:
        problem = classify_model_error(exc)
    assert (problem.reason, problem.category, problem.http_status) == ('input_too_long', 'validation', 400)


def test_max_tokens_reached_is_a_configuration_problem():
    problem = classify_model_error(MaxTokensReachedException('cut off'))
    assert (problem.reason, problem.category, problem.http_status) == ('max_tokens_reached', 'model_config', 503)
    assert classify_model_error(wrapped(MaxTokensReachedException('cut off'))).reason == 'max_tokens_reached'


def test_too_slow_is_a_503_that_is_not_a_configuration_problem():
    problem = classify_model_error(ModelTooSlow('m'))
    assert (problem.reason, problem.category, problem.http_status, problem.transient) == ('too_slow', 'model', 503, False)
    assert classify_model_error(wrapped(ModelTooSlow('m'))).reason == 'too_slow'
    assert find_cause(wrapped(ModelTooSlow('m')), ModelTooSlow) is not None
    assert find_cause(wrapped(RuntimeError('x')), ModelTooSlow) is None


def test_an_unrecognized_code_is_logged_at_error_level_with_the_code(caplog):
    with caplog.at_level('ERROR'):
        problem = classify_model_error(client_error('BrandNewException'))
    assert problem.reason == 'unrecognized_bedrock_error' and problem.category == 'unknown'
    assert 'BrandNewException' in caplog.text


def test_only_configuration_reasons_belong_to_the_configuration_category():
    configuration = {'access_denied', 'use_case_form_required', 'marketplace_agreement_pending', 'model_not_found',
                     'model_legacy', 'needs_inference_profile', 'invalid_model_id', 'tool_use_unsupported',
                     'quota_exceeded', 'max_tokens_reached'}
    seen = set()
    for code, message, *_ in TABLE:
        problem = classify_model_error(client_error(code, message))
        if problem.category == 'model_config':
            seen.add(problem.reason)
    for message, *_ in VALIDATION:
        problem = classify_model_error(client_error('ValidationException', message))
        if problem.category == 'model_config':
            seen.add(problem.reason)
    seen.add(classify_model_error(MaxTokensReachedException('x')).reason)
    assert seen == configuration


# ---------------------------------------------------------------- the error handler

def test_the_handler_classifies_by_code_before_it_looks_at_class_names():
    handler = ErrorHandler()
    error = handler.classify_error(wrapped(client_error('AccessDeniedException', 'no')))
    assert error.category is ErrorCategory.MODEL_CONFIG and error.retryable is False
    assert error.details['reason'] == 'access_denied' and error.details['bedrock_error_code'] == 'AccessDeniedException'
    assert error.details['http_status'] == 503
    assert 'administrator must check the model configuration' in error.user_message
    # Before this change the same error read as a permission problem for the wrong party.
    assert error.category is not ErrorCategory.PERMISSION


def test_the_handler_keeps_its_class_name_branches_for_other_exceptions():
    handler = ErrorHandler()
    assert handler.classify_error(type('ResourceNotFoundException', (Exception,), {})('x')).category \
        is ErrorCategory.NOT_FOUND
    assert handler.classify_error(ValueError('x')).category is ErrorCategory.VALIDATION
    assert handler.classify_error(Exception('plain')).category is ErrorCategory.UNKNOWN


@pytest.mark.parametrize('code, message, retryable', [
    ('ThrottlingException', 'x', False), ('ModelTimeoutException', 'x', True), ('InternalServerException', 'x', True),
    ('ValidationException', 'Input is too long', False), ('AccessDeniedException', 'x', False),
])
def test_only_transient_bedrock_errors_are_retried(code, message, retryable):
    assert ErrorHandler().classify_error(wrapped(client_error(code, message))).retryable is retryable


def test_throttling_is_a_rate_limit_that_is_not_retried():
    error = ErrorHandler().classify_error(wrapped(client_error('ThrottlingException')))
    assert error.category is ErrorCategory.RATE_LIMIT and error.retryable is False


def test_model_config_has_its_own_category_and_message():
    assert ErrorCategory.MODEL_CONFIG.value == 'model_config'
    assert ErrorHandler.USER_MESSAGES[ErrorCategory.MODEL_CONFIG] == GENERIC_MESSAGE
    assert GENERIC_MESSAGE == 'The AI model is not available. An administrator must check the model configuration.'


# ---------------------------------------------------------------- texts and audit values

REASONS_WITH_TEXT = ['access_denied', 'use_case_form_required', 'marketplace_agreement_pending', 'model_not_found',
                     'model_legacy', 'invalid_model_id', 'needs_inference_profile', 'tool_use_unsupported',
                     'model_rejected_request', 'input_too_long', 'conversation_invalid', 'too_slow', 'quota_exceeded',
                     'max_tokens_reached', 'guardrail_blocked', 'not_configured']


@pytest.mark.parametrize('reason', REASONS_WITH_TEXT)
def test_every_text_is_complete_and_free_of_dashes_and_placeholders(reason):
    text = describe_model_problem(reason, 'global.anthropic.claude-sonnet-4-6', 'eu-west-1')
    assert text and '{' not in text and '\u2014' not in text and '\u2013' not in text
    assert not any(digit_run.isdigit() and len(digit_run) == 12 for digit_run in text.split())


def test_texts_name_the_configured_id_and_the_stack_region_only():
    text = describe_model_problem('model_not_found', 'eu.example.model-x', 'ap-south-1')
    assert 'eu.example.model-x' in text and 'ap-south-1' in text
    assert describe_model_problem('too_slow', 'm1', 'r').startswith('m1 took longer than the 22 seconds')


def test_an_invalid_id_text_hints_at_the_geography_prefix():
    """Live: a wrong geography prefix and a garbage id answer the same ValidationException, so the text has to cover both."""
    text = describe_model_problem('invalid_model_id', 'eu.anthropic.claude-sonnet-4-6', 'us-east-1')
    assert text == ('eu.anthropic.claude-sonnet-4-6 is not a valid Amazon Bedrock model id or inference profile id. '
                    'If you used a geography prefix (us., eu., au., jp.), it must belong to the Region of the stack.')


def test_a_legacy_model_has_its_own_operator_text():
    assert describe_model_problem('model_legacy', 'ai21.jamba-1-5-large-v1:0', 'us-east-1') == (
        'The model is marked Legacy by its provider and your account has not used it recently, so it is no longer '
        'available to you. Choose a current model (docs/MODELS.md).')
    assert 'was not found' not in describe_model_problem('model_legacy', 'm', 'r')


def test_a_blocked_check_text_names_the_guardrail_and_says_the_model_was_not_tested():
    text = describe_model_problem('guardrail_blocked', 'global.anthropic.claude-sonnet-4-6', 'eu-west-1')
    assert 'guardrail' in text.lower() and 'was not tested' in text


def test_text_for_a_reason_without_one_is_the_generic_message():
    for reason in ('throttled', 'temporarily_unavailable', 'unrecognized_bedrock_error', 'something_else'):
        assert describe_model_problem(reason, 'm', 'r') == GENERIC_MESSAGE


def test_a_model_config_error_with_no_usable_id_gets_the_short_text():
    assert describe_model_problem('invalid_model_id', '', 'r') == 'The configured model id is not valid.'
    assert describe_model_problem('not_configured', '', 'r') == 'No model is configured. Set the ModelId stack parameter.'


def test_the_audit_value_separates_configuration_from_other_reasons():
    handler = ErrorHandler()
    denied = handler.classify_error(wrapped(client_error('AccessDeniedException')))
    pairing = handler.classify_error(wrapped(client_error('ValidationException', 'Expected toolResult blocks')))
    slow = handler.classify_error(ModelTooSlow('m'))
    plain = handler.classify_error(Exception('plain'))
    assert audit_error_value(denied) == 'model_config:access_denied'
    assert audit_error_value(pairing) == 'model:conversation_invalid'
    assert audit_error_value(slow) == 'model:too_slow'
    assert audit_error_value(plain) == 'unknown'
    assert audit_error_for_reason('not_configured') == 'model_config:not_configured'
    assert audit_error_for_reason('invalid_model_id') == 'model_config:invalid_model_id'


def test_a_legacy_refusal_is_a_configuration_reason_that_raises_the_configuration_alarm_and_a_blocked_check_is_not():
    handler = ErrorHandler()
    legacy = handler.classify_error(wrapped(client_error(
        'ResourceNotFoundException', 'Access denied. This Model is marked by provider as Legacy and you have not been '
        'actively using the model in the last 30 days.')))
    assert legacy.category is ErrorCategory.MODEL_CONFIG and legacy.details['reason'] == 'model_legacy'
    assert legacy.details['http_status'] == 503 and legacy.retryable is False
    assert audit_error_value(legacy) == 'model_config:model_legacy'
    # The guardrail reason is not a statement about the model, so it never feeds ModelConfigErrorAlarm.
    assert audit_error_for_reason('guardrail_blocked') == 'model:guardrail_blocked'
    assert classify_model_error(client_error('ResourceNotFoundException', 'legacy')).reason == 'model_legacy'


def test_the_audit_value_is_capped_at_500_characters():
    long = AgentError(category=ErrorCategory.MODEL, message='m', user_message='u', retryable=False,
                      details={'reason': 'x' * 900})
    assert len(audit_error_value(long)) == 500


# ---------------------------------------------------------------- captured real error texts

def test_captured_bedrock_errors_classify_as_recorded():
    """tests/fixtures/bedrock_errors.json holds real error texts captured from Amazon Bedrock on 2026-10-13.

    Format: a list of {"code", "message", "reason", "operation" (optional), "note" (optional)}. The wording of a
    ValidationException is not a documented contract, so the substrings of the table are decided by what Amazon Bedrock
    really returned. The file holds answers for needs_inference_profile, invalid_model_id, tool_use_unsupported,
    model_legacy, model_not_found (a model past its end of life) and model_rejected_request. It holds none for
    input_too_long, conversation_invalid, access_denied or the other codes of the tables above: those rows rest on the
    documented error codes and on the wording assumed in this module, not on a captured answer. A missing file fails the
    test, and so does a captured text that holds an account id or an ARN."""
    import json
    import pathlib
    import re
    path = pathlib.Path(__file__).resolve().parents[2] / 'fixtures' / 'bedrock_errors.json'
    assert path.exists(), 'tests/fixtures/bedrock_errors.json is missing'
    text = path.read_text(encoding='utf-8')
    assert not re.search(r'\d{12}|arn:aws', text), 'a captured text must not hold an account id or an ARN'
    cases = json.loads(text)
    assert cases, 'the fixture holds no case'
    for case in cases:
        error = client_error(case['code'], case['message'], case.get('operation', 'ConverseStream'))
        assert classify_model_error(wrapped(error)).reason == case['reason'], case
