# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Chat answers a model failure by its cause: status, body, audit record and metrics."""

import json

import pytest
from botocore.exceptions import ClientError
from strands.types.exceptions import EventLoopException

import lambda_handler
from api import deps
from data.models import AgentResponse
from errors.bedrock import ModelTooSlow
from tests.fakes.accounts import AccountView, FakeAccountRegistry
from tests.fakes.audit import FakeAuditWriter

MODEL = 'global.anthropic.claude-sonnet-4-6'
USAGE = {'input_tokens': 120, 'output_tokens': 30, 'cache_read_tokens': 400, 'cache_write_tokens': 50,
         'model_id': MODEL, 'cost_usd_estimate': None, 'cost_basis': 'price_not_set'}


class LambdaContext:
    aws_request_id = 'req-model'

    @staticmethod
    def get_remaining_time_in_millis():
        return 25000


class FakeAgent:
    def __init__(self):
        self.error = None
        self.calls = 0
        self.usage = dict(USAGE)

    def invoke(self, message, session_id, accounts=(), regions=(), **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return AgentResponse(message='EC2 is at 61 percent.', session_id=session_id, usage=dict(self.usage), tool_calls=[])


class FakeLimiter:
    def start_request(self, sub):
        return None

    def record_tokens(self, sub, input_tokens, output_tokens):
        return None


class Env:
    def __init__(self):
        self.audit = FakeAuditWriter()
        self.agent = FakeAgent()


@pytest.fixture
def env(monkeypatch):
    e = Env()
    monkeypatch.setenv('MODEL_ID', MODEL)
    monkeypatch.setenv('AWS_REGION', 'eu-west-1')
    monkeypatch.setattr(deps, 'audit_writer', lambda: e.audit)
    monkeypatch.setattr(deps, 'account_registry', lambda: FakeAccountRegistry([AccountView('111111111111', 'this account')]))
    monkeypatch.setattr(deps, 'limiter', lambda: FakeLimiter())
    monkeypatch.setattr(deps, 'agent', lambda model_id, with_sessions=True: e.agent)
    monkeypatch.setattr('errors.handler.time.sleep', lambda s: None)
    return e


def call(method='POST', path='/query', body=None, sub='sub-1', groups=('quota-viewers',)):
    claims = {'sub': sub, 'cognito:username': 'alex', 'email': 'alex@example.com', 'cognito:groups': list(groups)}
    event = {'httpMethod': method, 'path': path, 'headers': {'User-Agent': 'pytest'}, 'queryStringParameters': None,
             'pathParameters': None, 'requestContext': {'identity': {'sourceIp': '198.51.100.7'},
                                                         'authorizer': {'claims': claims}},
             'body': json.dumps(body) if body is not None else None}
    result = lambda_handler.handler(event, LambdaContext())
    return result, (json.loads(result['body']) if result['body'] else None)


def metrics(capsys):
    """(name, dimensions) of every EMF line printed so far."""
    found = []
    for line in capsys.readouterr().out.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        for block in record.get('_aws', {}).get('CloudWatchMetrics', []):
            dims = {name: record[name] for name in (block['Dimensions'][0] if block['Dimensions'] else [])}
            found.extend((metric['Name'], dims) for metric in block['Metrics'])
    return found


def bedrock_error(code, message='x'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, 'ConverseStream')


def wrapped(inner):
    return EventLoopException(inner)


CONFIGURATION = [
    ('AccessDeniedException', 'x', 'access_denied'),
    ('FTUFormNotFilled', 'x', 'use_case_form_required'),
    ('MPAgreementBeingCreated', 'x', 'marketplace_agreement_pending'),
    ('ResourceNotFoundException', 'x', 'model_not_found'),
    ('ResourceNotFoundException', 'Access denied. This Model is marked by provider as Legacy and you have not been '
                                  'actively using the model in the last 30 days.', 'model_legacy'),
    ('ValidationException', 'Invocation of model ID x with on-demand throughput isn’t supported', 'needs_inference_profile'),
    ('ValidationException', 'The provided model identifier is invalid.', 'invalid_model_id'),
    ('ValidationException', 'This model does not support tool use', 'tool_use_unsupported'),
    ('ServiceQuotaExceededException', 'x', 'quota_exceeded'),
]


@pytest.mark.parametrize('code, message, reason', CONFIGURATION)
def test_a_configuration_problem_is_a_503_with_the_cause_and_raises_the_configuration_metric(env, capsys, code, message, reason):
    env.agent.error = wrapped(bedrock_error(code, message))

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 503
    assert body['error'] == 'model_unavailable' and body['reason'] == reason and body['model_id'] == MODEL
    assert MODEL in body['message'] and 'eu-west-1' in body['message'] or reason in ('use_case_form_required', 'marketplace_agreement_pending', 'invalid_model_id', 'quota_exceeded', 'tool_use_unsupported', 'model_legacy')
    assert body['correlation_id'] == result['headers']['X-Correlation-Id']
    assert 'x-amzn' not in result['body'].lower() and 'ClientError' not in result['body']
    recorded = env.audit.last('chat.query')
    assert recorded['outcome'] == 'error' and recorded['error'] == f'model_config:{reason}'
    assert recorded['details'] == {'reason': reason, 'bedrock_error_code': code, 'degraded': []}
    assert recorded['model'] == {'model_id': MODEL}
    names = metrics(capsys)
    assert ('ModelConfigError', {}) in names and ('ChatError', {'Category': 'model_config'}) in names
    assert env.agent.calls == 1                              # a configuration problem is not retried


def test_access_denied_audit_record_matches_the_documented_example(env):
    env.agent.error = bedrock_error('AccessDeniedException')

    call(body={'message': 'hi'})

    assert env.audit.last('chat.query')['error'] == 'model_config:access_denied'


def test_a_pairing_failure_never_raises_the_configuration_alarm(env, capsys):
    env.agent.error = wrapped(bedrock_error('ValidationException', 'Expected toolResult blocks at messages.3.content'))

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and body['error'] == 'agent_error'
    assert body['message'].startswith('The stored conversation cannot be continued with ' + MODEL)
    recorded = env.audit.last('chat.query')
    assert recorded['error'] == 'model:conversation_invalid'
    assert recorded['details']['reason'] == 'conversation_invalid'
    names = metrics(capsys)
    assert all(name != 'ModelConfigError' for name, _ in names)
    assert ('ChatError', {'Category': 'model'}) in names


def test_an_input_that_is_too_long_is_a_400_and_never_raises_the_configuration_alarm(env, capsys):
    env.agent.error = wrapped(bedrock_error('ValidationException', 'Input is too long for requested model'))

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 400 and body['error'] == 'input_too_long'
    assert body['message'] == f'The conversation is too long for {MODEL}. Clear the chat and try again.'
    assert env.audit.last('chat.query')['error'] == 'model:input_too_long'
    assert all(name != 'ModelConfigError' for name, _ in metrics(capsys))


def test_an_unmatched_validation_message_is_a_500_in_category_model(env, capsys):
    env.agent.error = bedrock_error('ValidationException', 'extraneous key [foo] is not permitted')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and body['error'] == 'agent_error'
    assert body['message'] == (f'{MODEL} rejected the request. Details are in the audit trail of this request '
                               '(docs/MODELS.md, Troubleshooting).')
    assert env.audit.last('chat.query')['error'] == 'model:model_rejected_request'
    assert all(name != 'ModelConfigError' for name, _ in metrics(capsys))


def test_throttling_stays_a_429_with_retry_after(env):
    env.agent.error = wrapped(bedrock_error('ThrottlingException'))

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 429 and body['error'] == 'model_throttled'
    assert result['headers']['Retry-After'] == '5' and env.agent.calls == 1
    assert env.audit.last('chat.query')['error'] == 'model:throttled'


def test_a_turn_that_ran_out_of_time_is_a_503_that_is_not_a_configuration_problem(env, capsys):
    env.agent.error = ModelTooSlow(MODEL)

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 503 and body['error'] == 'model_unavailable' and body['reason'] == 'too_slow'
    assert body['message'].startswith(f'{MODEL} took longer than the 22 seconds a chat answer may take.')
    assert env.audit.last('chat.query')['error'] == 'model:too_slow'
    assert all(name != 'ModelConfigError' for name, _ in metrics(capsys))
    assert env.agent.calls == 1


def test_a_transient_bedrock_failure_is_retried_and_then_succeeds(env):
    attempts = []

    def invoke(message, session_id, accounts=(), regions=(), **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise wrapped(bedrock_error('ModelTimeoutException'))
        return AgentResponse(message='ok', session_id=session_id, usage=dict(USAGE), tool_calls=[])

    env.agent.invoke = invoke

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 200 and len(attempts) == 2


def test_a_transient_failure_that_persists_is_a_500_with_the_generic_text(env):
    env.agent.error = bedrock_error('InternalServerException')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and body['error'] == 'agent_error'
    assert env.audit.last('chat.query')['error'] == 'model:temporarily_unavailable'


def test_an_unrecognized_code_is_a_500_and_audited_by_its_category_reason(env):
    env.agent.error = bedrock_error('BrandNewException')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and body['error'] == 'agent_error'
    assert env.audit.last('chat.query')['error'] == 'model:unrecognized_bedrock_error'


def test_a_failure_that_is_not_from_bedrock_keeps_its_category_only(env):
    env.agent.error = RuntimeError('secret internal detail')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and 'secret' not in result['body']
    recorded = env.audit.last('chat.query')
    assert recorded['error'] == 'unknown' and 'details' not in recorded and 'model' not in recorded


def test_a_dynamodb_resource_not_found_is_not_a_model_problem(env, capsys):
    env.agent.error = ClientError({'Error': {'Code': 'ResourceNotFoundException', 'Message': 'table'}}, 'GetItem')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 500 and body['error'] == 'agent_error'
    assert env.audit.last('chat.query')['error'] == 'unknown'
    assert all(name != 'ModelConfigError' for name, _ in metrics(capsys))


# ---------------------------------------------------------------- the configured id

def test_an_unset_model_id_is_a_503_not_configured_and_calls_nothing(env, monkeypatch, capsys):
    monkeypatch.delenv('MODEL_ID')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 503 and body['error'] == 'model_unavailable'
    assert body['reason'] == 'not_configured' and body['message'] == 'No model is configured. Set the ModelId stack parameter.'
    assert env.agent.calls == 0
    recorded = env.audit.last('chat.query')
    assert recorded['error'] == 'model_config:not_configured' and recorded['details']['reason'] == 'not_configured'
    assert ('ModelConfigError', {}) in metrics(capsys)


def test_a_malformed_model_id_is_a_503_and_the_id_is_not_echoed(env, monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'two words\x07')

    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 503 and body['reason'] == 'invalid_model_id'
    assert body['message'] == 'The configured model id is not valid.' and body['model_id'] == ''
    assert 'two words' not in result['body'] and env.agent.calls == 0


def test_the_configured_id_is_used_as_given_with_no_allowlist(env, monkeypatch):
    seen = []
    monkeypatch.setenv('MODEL_ID', ' brand.new-model-v9 ')
    monkeypatch.setattr(deps, 'agent', lambda model_id, with_sessions=True: seen.append(model_id) or env.agent)

    result, _ = call(body={'message': 'hi'})

    assert result['statusCode'] == 200 and seen == ['brand.new-model-v9']


# ---------------------------------------------------------------- the success path

def test_the_usage_block_carries_the_configured_id_a_null_estimate_and_the_basis(env):
    result, body = call(body={'message': 'hi'})

    assert result['statusCode'] == 200
    assert body['usage'] == {**USAGE}
    assert body['usage']['cost_usd_estimate'] is None and body['usage']['cost_basis'] == 'price_not_set'
    assert 'degraded' not in body['usage']


def test_degraded_features_are_reported_and_audited_only_when_there_are_some(env):
    env.agent.usage['degraded'] = ['cache']

    _, body = call(body={'message': 'hi'})

    assert body['usage']['degraded'] == ['cache']
    assert env.audit.last('chat.query')['details']['model_degraded'] == ['cache']


def test_a_success_without_degrade_has_no_model_degraded_detail(env):
    call(body={'message': 'hi'})

    recorded = env.audit.last('chat.query')
    assert 'model_degraded' not in recorded['details']
    assert set(recorded['model']) == {'model_id', 'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens'}


def test_a_direct_invoke_reports_the_model_problem_as_a_status_and_an_error_text(env, monkeypatch):
    monkeypatch.delenv('MODEL_ID')

    result = lambda_handler.handler({'message': 'hi'}, LambdaContext())

    assert result['statusCode'] == 503 and result['error'] == 'No model is configured. Set the ModelId stack parameter.'
