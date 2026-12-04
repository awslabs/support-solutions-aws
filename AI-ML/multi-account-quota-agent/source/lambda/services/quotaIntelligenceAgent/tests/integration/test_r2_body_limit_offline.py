# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The API refuses a request body above the documented cap with 413 and the standard error body, and accepts one just below it.

The web ACL of the API does not bound the body (its SizeRestrictions_BODY rule only counts, because workload and organization
bodies can legitimately exceed the 8 KB default of the managed rule), so the Lambda is the one place that bounds it.
"""

import json
import pathlib
import sys

import pytest

import lambda_handler
from api.http import MAX_REQUEST_BODY_BYTES, ApiError, check_body_size, json_body
from tests.integration.test_routes_offline import ALICE, ORIGIN, LambdaContext, assert_standard_headers, world  # noqa: F401

VALID_WORKLOAD = {'name': 'Large selection', 'services': ['ec2', 'lambda'], 'accounts': ['*']}


def raw_call(method, path, user, text):
    claims = {'sub': user['sub'], 'email': user['email'], 'cognito:username': user['sub'], 'cognito:groups': user['groups']} \
        if user else {}
    event = {'httpMethod': method, 'path': path, 'resource': path,
             'headers': {'Origin': ORIGIN, 'User-Agent': 'itest'}, 'queryStringParameters': None, 'pathParameters': None,
             'body': text, 'requestContext': {'identity': {'sourceIp': '203.0.113.9'}, 'authorizer': {'claims': claims}}}
    result = lambda_handler.handler(event, LambdaContext())
    body = result.get('body') or ''
    return result['statusCode'], result['headers'], (json.loads(body) if body else None)


def padded(payload, size):
    """A valid JSON document of exactly `size` bytes: the object followed by white space."""
    text = json.dumps(payload)
    assert len(text) <= size
    return text + ' ' * (size - len(text))


def test_the_cap_is_a_documented_constant_far_below_the_service_limits():
    assert MAX_REQUEST_BODY_BYTES == 131_072
    assert 8 * 1024 < MAX_REQUEST_BODY_BYTES < 6 * 1024 * 1024 // 10          # above the 8 KB WAF default, far below Lambda's 6 MB


def test_a_nine_kilobyte_workload_is_created(world):
    status, headers, body = raw_call('POST', '/workloads', ALICE, padded(VALID_WORKLOAD, 9 * 1024))

    assert status == 201, body
    assert body['workload']['name'] == 'Large selection'


def test_the_large_workload_that_the_live_check_sends_is_created_by_the_real_route(world):
    """scripts/qs_verify/checks_r2.py request_body_limits sends a valid workload of about 10 KB; the route must accept it."""
    scripts = pathlib.Path(__file__).resolve().parents[6] / 'scripts'
    if not (scripts / 'qs_verify' / 'checks_r2.py').exists():
        pytest.skip('the verification scripts are not next to the Lambda code')
    sys.path.insert(0, str(scripts))
    try:
        from qs_verify.checks_r2 import large_workload_body
    finally:
        sys.path.remove(str(scripts))
    text = json.dumps(large_workload_body('abc12345'))
    assert 8 * 1024 < len(text.encode('utf-8')) < MAX_REQUEST_BODY_BYTES

    status, headers, body = raw_call('POST', '/workloads', ALICE, text)

    assert status == 201, body
    assert body['workload']['name'] == 'verify-abc12345-body' and body['warnings']


def test_a_body_of_exactly_the_cap_is_read_by_the_route(world):
    status, headers, body = raw_call('POST', '/workloads', ALICE, padded({**VALID_WORKLOAD, 'name': 'At the cap'}, MAX_REQUEST_BODY_BYTES))

    assert status == 201, body


@pytest.mark.parametrize('method,path', [
    ('POST', '/workloads'), ('PUT', '/workloads/all-0000'), ('PUT', '/organizations/o-abcde12345'),
    ('PUT', '/accounts/111111111111'), ('POST', '/accounts/resolve'), ('POST', '/query'), ('POST', '/pipeline'),
    ('POST', '/fleet/scan'), ('POST', '/organizations/o-abcde12345/sync'),
])
def test_a_body_one_byte_above_the_cap_is_413_on_every_route_that_takes_a_body(world, method, path):
    status, headers, body = raw_call(method, path, ALICE, padded(VALID_WORKLOAD, MAX_REQUEST_BODY_BYTES + 1))

    assert status == 413
    assert body['error'] == 'request_too_large' and body['max_bytes'] == MAX_REQUEST_BODY_BYTES
    assert '128 KiB' in body['message']
    assert_standard_headers(headers, body)


def test_the_size_is_counted_in_utf8_bytes_not_characters(world):
    text = json.dumps({'name': 'x', 'note': 'é' * (MAX_REQUEST_BODY_BYTES // 2)}, ensure_ascii=False)
    assert len(text) < MAX_REQUEST_BODY_BYTES < len(text.encode('utf-8'))

    status, _, body = raw_call('POST', '/workloads', ALICE, text)

    assert status == 413 and body['error'] == 'request_too_large'


def test_an_anonymous_caller_is_refused_before_the_size_is_judged(world):
    status, _, body = raw_call('POST', '/workloads', None, 'x' * (MAX_REQUEST_BODY_BYTES + 1))

    assert status == 401 and body['error'] == 'unauthorized'


def test_an_unknown_route_stays_404_and_a_wrong_method_405(world):
    assert raw_call('POST', '/nothing-here', ALICE, 'x' * (MAX_REQUEST_BODY_BYTES + 1))[0] == 404
    assert raw_call('PATCH', '/workloads', ALICE, 'x' * (MAX_REQUEST_BODY_BYTES + 1))[0] == 405


def test_a_request_without_a_body_is_not_affected(world):
    assert raw_call('GET', '/workloads', ALICE, None)[0] == 200


def test_the_size_check_and_the_json_reader_agree():
    event = {'body': ' ' * (MAX_REQUEST_BODY_BYTES + 1)}
    with pytest.raises(ApiError) as caught:
        check_body_size(event)
    assert caught.value.status == 413
    with pytest.raises(ApiError) as again:
        json_body(event)
    assert again.value.status == 413
    assert json_body({'body': '{"a": 1}'}) == {'a': 1} and json_body({'body': ''}) == {}
