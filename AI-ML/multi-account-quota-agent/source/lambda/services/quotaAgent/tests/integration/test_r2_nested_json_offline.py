# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A deeply nested JSON body is refused with 400 before any parsing work and never raises out of the Lambda.

Python's JSON reader raises RecursionError for a body of about 20 KB of nested brackets. Before the fix the request
context read the body while it was built (outside the try of the handler), so the invocation failed: API Gateway answered
502, no audit record existed, and a handful of such requests by any signed-in user tripped the error alarms that page the
operator.
"""

import json

import pytest

import lambda_handler
from api.http import ApiError, check_body_depth, json_body
from bodylimits import MAX_JSON_DEPTH, MAX_REQUEST_BODY_BYTES, exceeds_depth
from context import RequestContext
from tests.integration.test_routes_offline import ALICE, BOB, assert_standard_headers, world  # noqa: F401
from tests.integration.test_r2_body_limit_offline import raw_call

DEEP_ARRAY = '[' * 10_000 + ']' * 10_000                                   # 20 KB
DEEP_OBJECT = '{"a":' * 10_000 + '1' + '}' * 10_000                       # 60 KB
HUGE_ARRAY = '[' * 60_000 + ']' * 60_000                                  # 120 KB, still under the cap


@pytest.mark.parametrize('body', [DEEP_ARRAY, DEEP_OBJECT, HUGE_ARRAY], ids=['array', 'object', 'huge-array'])
@pytest.mark.parametrize('method,path', [
    ('POST', '/query'), ('POST', '/workloads'), ('PUT', '/organizations/o-abcde12345'), ('POST', '/accounts/resolve'),
    ('PUT', '/accounts/111111111111'), ('POST', '/fleet/scan'), ('GET', '/accounts'),
])
def test_a_deeply_nested_body_is_a_400_on_every_route_with_the_standard_headers(world, method, path, body):  # noqa: F811
    assert len(body.encode()) <= MAX_REQUEST_BODY_BYTES

    status, headers, answer = raw_call(method, path, ALICE, body)

    assert status == 400 and answer['error'] == 'invalid_json'
    assert 'nested' in answer['message'].lower()
    assert_standard_headers(headers, answer)


def test_a_member_without_any_group_gets_the_same_answer(world):  # noqa: F811
    assert raw_call('POST', '/query', BOB, DEEP_ARRAY)[0] == 400


def test_an_anonymous_caller_is_refused_with_401_and_not_with_a_crash(world):  # noqa: F811
    status, _, answer = raw_call('POST', '/query', None, DEEP_ARRAY)

    assert status == 401 and answer['error'] == 'unauthorized'


def test_a_deep_body_above_the_size_cap_is_still_413(world):  # noqa: F811
    status, _, answer = raw_call('POST', '/query', ALICE, '[' * (MAX_REQUEST_BODY_BYTES + 1))

    assert status == 413 and answer['error'] == 'request_too_large'


def test_the_request_context_does_not_parse_a_deep_body(monkeypatch):
    event = {'httpMethod': 'POST', 'path': '/query', 'body': DEEP_ARRAY, 'headers': {}, 'requestContext': {}}

    ctx = RequestContext.from_apigw_event(event, None)          # used to raise RecursionError

    assert ctx.session_id


def test_the_request_context_does_not_parse_a_body_above_the_cap(monkeypatch):
    parsed = []
    monkeypatch.setattr(json, 'loads', lambda *a, **k: parsed.append(a) or {})
    event = {'httpMethod': 'POST', 'path': '/query', 'headers': {}, 'requestContext': {},
             'body': '{"session_id":"abcdefgh-1234","pad":"' + 'x' * MAX_REQUEST_BODY_BYTES + '"}'}

    RequestContext.from_apigw_event(event, None)

    assert parsed == []


def test_the_request_context_still_reads_the_session_id_of_a_normal_body():
    event = {'httpMethod': 'POST', 'path': '/query', 'headers': {}, 'requestContext': {},
             'body': json.dumps({'message': 'hi', 'session_id': 'abcdefgh-1234'})}

    assert RequestContext.from_apigw_event(event, None).session_id == 'abcdefgh-1234'


def test_json_body_answers_400_for_a_body_that_is_too_deep_and_names_the_reason():
    with pytest.raises(ApiError) as caught:
        json_body({'body': DEEP_ARRAY})
    assert caught.value.status == 400 and caught.value.error == 'invalid_json'
    with pytest.raises(ApiError) as again:
        check_body_depth({'body': DEEP_OBJECT})
    assert again.value.status == 400


def test_json_body_turns_a_recursion_error_into_400_even_when_the_depth_check_is_bypassed(monkeypatch):
    import api.http as http
    monkeypatch.setattr(http, 'exceeds_depth', lambda *a, **k: False)
    monkeypatch.setattr(http.json, 'loads', lambda *a, **k: (_ for _ in ()).throw(RecursionError()))

    with pytest.raises(ApiError) as caught:
        json_body({'body': '[1]'})

    assert caught.value.status == 400 and caught.value.error == 'invalid_json'


def test_a_failure_while_the_context_is_built_still_answers_with_cors_and_a_trace_id(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('the event had an unexpected shape')

    monkeypatch.setattr(RequestContext, 'from_apigw_event', classmethod(broken))
    monkeypatch.setenv('CORS_ALLOWED_ORIGINS', 'https://app.example.test')
    event = {'httpMethod': 'GET', 'path': '/accounts', 'headers': {'Origin': 'https://app.example.test'}}

    result = lambda_handler.handler(event, None)

    assert result['statusCode'] == 400
    assert result['headers']['Access-Control-Allow-Origin'] == 'https://app.example.test'
    assert result['headers']['X-Correlation-Id']
    assert 'unexpected shape' not in result['body']


@pytest.mark.parametrize('text, deeper_than_limit', [
    ('{}', False), ('[]', False), ('', False), ('not json', False),
    ('[' * MAX_JSON_DEPTH + ']' * MAX_JSON_DEPTH, False),
    ('[' * (MAX_JSON_DEPTH + 1) + ']' * (MAX_JSON_DEPTH + 1), True),
    ('{"a": "' + '[' * 500 + '"}', False),                                  # brackets inside a string do not nest
    ('{"a": "\\"' + '[' * 500 + '"}', False),                                # an escaped quote does not end the string
    ('{"a": [' * (MAX_JSON_DEPTH + 1), True),
])
def test_the_depth_counts_brackets_outside_strings_only(text, deeper_than_limit):
    assert exceeds_depth(text) is deeper_than_limit
    assert exceeds_depth(text.encode()) is deeper_than_limit


def test_the_largest_legitimate_bodies_are_far_below_the_limit():
    organization = {'alias': 'Acme', 'rules': [{'ou_id': 'ou-1', 'allowed_groups': ['a'], 'regions': ['us-east-1']}] * 50,
                    'include_ou_ids': ['*'], 'exclude_account_ids': ['111111111111'] * 500}
    assert not exceeds_depth(json.dumps(organization))
    assert MAX_JSON_DEPTH >= 8
