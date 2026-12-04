# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""GET /model: the configured models, their capabilities, price status and degraded features."""

import json

import botocore.client
import pytest

import lambda_handler
from agent.model_capabilities import DEGRADED
from api import deps
from tests.fakes.audit import FakeAuditWriter

SONNET = 'global.anthropic.claude-sonnet-4-6'
HAIKU = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'

KEYS = {'status', 'model_id', 'kind', 'routing', 'family', 'region', 'prompt_caching', 'temperature',
        'thinking_by_default', 'max_output_tokens', 'degraded', 'price', 'price_status'}


class LambdaContext:
    aws_request_id = 'req-model-get'


@pytest.fixture
def audit(monkeypatch):
    writer = FakeAuditWriter()
    monkeypatch.setattr(deps, 'audit_writer', lambda: writer)
    monkeypatch.setenv('AWS_REGION', 'eu-west-1')
    return writer


def get(path='/model', sub='sub-1', groups=('quota-viewers',), method='GET'):
    claims = {'sub': sub, 'cognito:groups': list(groups)} if sub else {}
    event = {'httpMethod': method, 'path': path, 'headers': {'User-Agent': 'pytest'}, 'queryStringParameters': None,
             'pathParameters': None, 'body': None,
             'requestContext': {'identity': {'sourceIp': '198.51.100.7'}, 'authorizer': {'claims': claims}}}
    result = lambda_handler.handler(event, LambdaContext())
    return result, (json.loads(result['body']) if result['body'] else None)


def test_the_default_model_is_described_with_its_price(audit, monkeypatch):
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')

    result, body = get()

    assert result['statusCode'] == 200
    assert body['chat'] == {
        'status': 'ok', 'model_id': SONNET, 'kind': 'profile', 'routing': 'global', 'family': 'claude',
        'region': 'eu-west-1', 'prompt_caching': True, 'temperature': True, 'thinking_by_default': False,
        'max_output_tokens': 1536, 'degraded': [],
        'price': {'input_usd_per_million': 3.0, 'output_usd_per_million': 15.0}, 'price_status': 'set'}
    assert set(body['scan']) == KEYS | {'same_as_chat'}
    assert body['scan']['same_as_chat'] is True and body['scan']['model_id'] == SONNET
    assert body['scan']['max_output_tokens'] == 600 and body['scan']['prompt_caching'] is False
    assert body['correlation_id'] == result['headers']['X-Correlation-Id']


def test_the_same_model_for_the_scan_carries_the_chat_price(audit, monkeypatch):
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')
    monkeypatch.setenv('PROACTIVE_MODEL_ID', SONNET)

    _, body = get()

    assert body['scan']['price_status'] == 'set' and body['scan']['same_as_chat'] is True


def test_a_distinct_scan_model_is_reported_and_unpriced(audit, monkeypatch):
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '15')
    monkeypatch.setenv('PROACTIVE_MODEL_ID', HAIKU)

    _, body = get()

    scan = body['scan']
    assert scan['model_id'] == HAIKU and scan['same_as_chat'] is False and scan['routing'] == 'geographic'
    assert scan['price'] is None and scan['price_status'] == 'not_set'
    assert body['chat']['price_status'] == 'set'


def test_a_model_with_prices_left_at_zero_shows_not_set(audit, monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'amazon.nova-pro-v1:0')
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '0')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '0')

    _, body = get()

    chat = body['chat']
    assert chat['price'] is None and chat['price_status'] == 'not_set'
    assert (chat['kind'], chat['routing'], chat['family']) == ('model', 'single_region', 'nova')
    assert chat['prompt_caching'] is False and chat['temperature'] is True and chat['max_output_tokens'] == 4096
    assert body['scan']['max_output_tokens'] == 2048


def test_a_generation_5_model_reports_thinking_no_temperature_and_the_floor(audit, monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-5')

    _, body = get()

    chat = body['chat']
    assert chat['thinking_by_default'] is True and chat['temperature'] is False and chat['max_output_tokens'] == 4096
    assert chat['prompt_caching'] is True


def test_degraded_features_are_reported_and_switch_the_capability_off(audit):
    DEGRADED.add(SONNET, 'cache')
    DEGRADED.add(SONNET, 'temperature')

    _, body = get()

    chat = body['chat']
    assert chat['degraded'] == ['cache', 'temperature']
    assert chat['prompt_caching'] is False and chat['temperature'] is False


def test_prompt_caching_off_by_the_stack_setting(audit, monkeypatch):
    monkeypatch.setenv('ENABLE_PROMPT_CACHE', 'false')

    _, body = get()

    assert body['chat']['prompt_caching'] is False


def test_an_unset_model_id_answers_200_with_both_roles_invalid(audit, monkeypatch):
    monkeypatch.delenv('MODEL_ID')

    result, body = get()

    assert result['statusCode'] == 200
    expected = {'status': 'invalid', 'reason': 'not_configured',
                'message': 'No model is configured. Set the ModelId stack parameter.'}
    assert body['chat'] == expected
    assert body['scan'] == {**expected, 'same_as_chat': True}


def test_a_malformed_model_id_answers_200_with_the_reason_and_never_echoes_the_id(audit, monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'two words')

    result, body = get()

    assert result['statusCode'] == 200
    assert body['chat'] == {'status': 'invalid', 'reason': 'invalid_model_id',
                            'message': 'The configured model id is not valid.'}
    assert body['scan']['status'] == 'invalid' and body['scan']['same_as_chat'] is True
    assert 'two words' not in result['body']


def test_a_malformed_scan_model_does_not_hide_a_working_chat_model(audit, monkeypatch):
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'two words')

    _, body = get()

    assert body['chat']['status'] == 'ok'
    assert body['scan'] == {'status': 'invalid', 'reason': 'invalid_model_id',
                            'message': 'The configured model id is not valid.', 'same_as_chat': False}


def test_it_makes_no_aws_call_and_is_not_audited(audit, monkeypatch):
    def forbidden(self, operation_name, api_params):
        raise AssertionError(f'unexpected AWS call {operation_name}')

    monkeypatch.setattr(botocore.client.BaseClient, '_make_api_call', forbidden)

    result, _ = get()

    assert result['statusCode'] == 200 and audit.events == []


def test_any_signed_in_user_may_read_it_and_an_anonymous_caller_may_not(audit):
    assert get(groups=())[0]['statusCode'] == 200
    assert get(groups=('quota-approvers',))[0]['statusCode'] == 200
    result, body = get(sub='')
    assert result['statusCode'] == 401 and body['error'] == 'unauthorized'


def test_health_stays_public_and_static(audit):
    result, body = get('/health', sub='')

    assert result['statusCode'] == 200 and body['status'] == 'healthy'
    assert set(body) == {'status', 'correlation_id'}


def test_only_get_is_allowed(audit):
    result, body = get(method='POST')

    assert result['statusCode'] == 405 and body['error'] == 'method_not_allowed'


def test_the_response_holds_no_account_id_or_arn(audit, monkeypatch):
    monkeypatch.setenv('HUB_ACCOUNT_ID', '111122223333')

    result, _ = get()

    assert '111122223333' not in result['body'] and 'arn:' not in result['body']


def test_a_deployment_without_any_price_reports_not_set_for_the_default_model_too(audit, monkeypatch):
    monkeypatch.delenv('MODEL_INPUT_USD_PER_MILLION')
    monkeypatch.delenv('MODEL_OUTPUT_USD_PER_MILLION')

    _, body = get()

    assert body['chat']['model_id'] == SONNET
    assert body['chat']['price'] is None and body['chat']['price_status'] == 'not_set'


def test_one_missing_price_is_enough_to_leave_the_model_unpriced(audit, monkeypatch):
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '0')

    _, body = get()

    assert body['chat']['price'] is None and body['chat']['price_status'] == 'not_set'
