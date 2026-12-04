# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A model answer is masked where the chat and proactive routes send it out: the HTTP reply, the direct invoke, the audit
call and the alert text. Each test fails when the sanitizer call of its path is removed."""

import json

import pytest

import lambda_handler
from api import deps
from data.models import AgentResponse
from tests.fakes.accounts import AccountView, FakeAccountRegistry
from tests.fakes.audit import FakeAuditWriter

ACCESS_KEY = 'AKIAIOSFODNN7EXAMPLE'  # pragma: allowlist secret  # gitleaks:allow
SECRET_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'  # pragma: allowlist secret  # nosec B105 - AWS documentation example key  # gitleaks:allow
ARN_ACCOUNT = '111122223333'
DIRTY = (f'Use key {ACCESS_KEY} with secret_access_key={SECRET_KEY} on role '
         f'arn:aws:iam::{ARN_ACCOUNT}:role/Admin in account {ARN_ACCOUNT}.')
# Keys are redacted and the account id inside an ARN is masked. A bare account id stays: the caller works with their own ids.
MASKED = ('Use key [ACCESS_KEY_REDACTED] with secret_access_key=[SECRET_REDACTED] on role '
          f'arn:aws:iam::[ACCOUNT_ID]:role/Admin in account {ARN_ACCOUNT}.')
USAGE = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0,
         'model_id': 'us.anthropic.claude-sonnet-4-6', 'cost_usd_estimate': 0.001}


class LambdaContext:
    aws_request_id = 'req-mask'

    @staticmethod
    def get_remaining_time_in_millis():
        return 25000


class DirtyAgent:
    """Answers every prompt with a message that holds secrets."""

    def invoke(self, message, session_id, accounts=(), regions=()):
        return AgentResponse(message=DIRTY, session_id=session_id, usage=dict(USAGE), tool_calls=[])


class FakeLimiter:
    def start_request(self, sub):
        pass

    def record_tokens(self, sub, input_tokens, output_tokens):
        pass


class FakeDeduper:
    def admit(self, *args):
        return type('Admission', (), {'allowed': True, 'reason': 'admitted'})()


@pytest.fixture
def env(monkeypatch):
    class Env:
        audit = FakeAuditWriter()

    e = Env()
    monkeypatch.setattr(deps, 'audit_writer', lambda: e.audit)
    monkeypatch.setattr(deps, 'account_registry', lambda: FakeAccountRegistry([AccountView('self', 'This account')]))
    monkeypatch.setattr(deps, 'limiter', lambda: FakeLimiter())
    monkeypatch.setattr(deps, 'deduper', lambda: FakeDeduper())
    monkeypatch.setattr(deps, 'chat_model_id', lambda: 'us.anthropic.claude-sonnet-4-6')
    monkeypatch.setenv('MODEL_ID', 'us.anthropic.claude-sonnet-4-6')
    monkeypatch.setattr(deps, 'agent', lambda model_id, with_sessions=True: DirtyAgent())
    monkeypatch.setattr('errors.handler.time.sleep', lambda s: None)
    return e


def query_event(message='What are my quotas?'):
    claims = {'sub': 'sub-1', 'cognito:username': 'alex', 'email': 'alex@example.com', 'cognito:groups': ['quota-viewers']}
    return {'httpMethod': 'POST', 'path': '/query', 'headers': {'User-Agent': 'pytest'}, 'queryStringParameters': None,
            'pathParameters': None, 'body': json.dumps({'message': message}),
            'requestContext': {'identity': {'sourceIp': '198.51.100.7'}, 'authorizer': {'claims': claims}}}


def alert_event():
    check = {'Service': 'EC2', 'Limit Name': 'Running On-Demand Standard instances', 'Limit Code': 'L-1216C47A',
             'Region': 'us-east-1', 'Current Usage': 85, 'Limit Amount': 100}
    return {'id': '6a7e8feb-b491-4cf7-a9f1-bf3703467718', 'source': 'aws.quota-monitor', 'account': ARN_ACCOUNT,
            'detail-type': 'Quota Alert', 'detail': {'status': 'WARN', 'check-item-detail': check}}


def assert_no_secret(text):
    assert ACCESS_KEY not in text and SECRET_KEY not in text and f'iam::{ARN_ACCOUNT}:' not in text


# ---- POST /query and the direct invoke (api/chat.py) ---------------------------------------------------

def test_post_query_masks_the_answer_in_the_http_body_and_in_the_audit_call(env):
    result = lambda_handler.handler(query_event(), LambdaContext())

    body = json.loads(result['body'])
    assert result['statusCode'] == 200 and body['response'] == MASKED
    assert_no_secret(result['body'])
    assert env.audit.last('chat.query')['response'] == MASKED


def test_the_direct_invoke_masks_the_answer_in_the_response_and_in_the_audit_call(env):
    result = lambda_handler.handler({'message': 'status?'}, LambdaContext())

    assert result['statusCode'] == 200 and result['response'] == MASKED
    assert_no_secret(json.dumps(result))
    assert env.audit.last('chat.query')['response'] == MASKED


# ---- the EventBridge analysis (api/proactive.py) -------------------------------------------------------

def test_the_proactive_analysis_masks_the_audited_summary_and_the_alert_text(env, monkeypatch):
    monkeypatch.setenv('SLACK_ALERT_CHANNEL', '#quota')
    posted = []
    monkeypatch.setattr('api.slack.slack_integration',
                        lambda: type('S', (), {'post_proactive_alert': lambda self, a: posted.append(a)})())

    result = lambda_handler.handler(alert_event(), LambdaContext())

    assert result['statusCode'] == 200
    assert env.audit.last('proactive.analysis')['response'] == MASKED
    assert [a.recommendation for a in posted] == [MASKED]
