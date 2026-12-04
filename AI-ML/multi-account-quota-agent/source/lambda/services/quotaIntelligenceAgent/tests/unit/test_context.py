# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import re

import pytest

from context import (ANONYMOUS_SUB, EVENTBRIDGE_SUB, RequestContext, get_current_context, reset_current_context,
                     set_current_context)

UUID_RE = re.compile(r'^[0-9a-f-]{36}$')


class LambdaContext:
    aws_request_id = 'req-123'


def api_event(**overrides):
    event = {
        'httpMethod': 'POST', 'path': '/query',
        'headers': {'X-Correlation-Id': 'abcd1234-ef56', 'User-Agent': 'unit-test'},
        'requestContext': {
            'identity': {'sourceIp': '203.0.113.9'},
            'authorizer': {'claims': {'sub': 'sub-1', 'cognito:username': 'alex', 'email': 'r@example.com',
                                      'cognito:groups': ['quota-approvers', 'other']}},
        },
        'body': json.dumps({'session_id': 'session-12345678'}),
    }
    event.update(overrides)
    return event


def test_identity_comes_from_the_cognito_claims():
    ctx = RequestContext.from_apigw_event(api_event(), LambdaContext())

    assert (ctx.actor.sub, ctx.actor.username, ctx.actor.email) == ('sub-1', 'alex', 'r@example.com')
    assert ctx.actor.groups == ('quota-approvers', 'other')
    assert ctx.actor.source_ip == '203.0.113.9'
    assert len(ctx.actor.user_agent_hash) == 16
    assert ctx.request_id == 'req-123'
    assert (ctx.method, ctx.path) == ('POST', '/query')


def test_valid_correlation_and_session_ids_are_kept():
    ctx = RequestContext.from_apigw_event(api_event(), LambdaContext())

    assert ctx.correlation_id == 'abcd1234-ef56'
    assert ctx.session_id == 'session-12345678'


@pytest.mark.parametrize('bad', ['short', 'has spaces in it!', 'x' * 65, '<script>alert(1)</script>'])
def test_an_invalid_correlation_id_is_replaced(bad):
    ctx = RequestContext.from_apigw_event(api_event(headers={'x-correlation-id': bad}), LambdaContext())

    assert UUID_RE.match(ctx.correlation_id)


def test_an_invalid_session_id_is_replaced_and_a_missing_one_generated():
    bad = RequestContext.from_apigw_event(api_event(body=json.dumps({'session_id': '../etc'})), LambdaContext())
    missing = RequestContext.from_apigw_event(api_event(body=None), LambdaContext())

    assert UUID_RE.match(bad.session_id) and UUID_RE.match(missing.session_id)


def test_the_session_id_in_the_path_wins_over_the_body():
    event = api_event(pathParameters={'session_id': 'from-the-path-1'})

    assert RequestContext.from_apigw_event(event, LambdaContext()).session_id == 'from-the-path-1'


@pytest.mark.parametrize('raw,expected', [
    ('a,b', ('a', 'b')), ('[a b]', ('a', 'b')), (['a', 'b'], ('a', 'b')), ('', ()), (None, ()), ('solo', ('solo',)),
])
def test_group_claims_are_normalized(raw, expected):
    claims = {'sub': 's', 'cognito:groups': raw}
    event = api_event()
    event['requestContext']['authorizer']['claims'] = claims

    assert RequestContext.from_apigw_event(event, LambdaContext()).actor.groups == expected


def test_a_request_without_claims_is_anonymous():
    ctx = RequestContext.from_apigw_event({'httpMethod': 'GET', 'path': '/health'}, LambdaContext())

    assert ctx.actor.sub == ANONYMOUS_SUB
    assert ctx.actor.groups == ()


def test_malformed_body_does_not_break_context_creation():
    ctx = RequestContext.from_apigw_event(api_event(body='{not json'), LambdaContext())

    assert UUID_RE.match(ctx.session_id)


def test_eventbridge_context_reuses_the_event_id():
    event = {'id': '6a7e8feb-b491-4cf7-a9f1-bf3703467718', 'detail-type': 'Quota Alert'}

    ctx = RequestContext.from_eventbridge(event, LambdaContext())

    assert ctx.correlation_id == event['id']
    assert ctx.actor.sub == EVENTBRIDGE_SUB
    assert ctx.path == 'Quota Alert'


def test_slack_context_has_no_groups_and_a_per_user_sub():
    ctx = RequestContext.from_slack('U123')

    assert ctx.actor.sub == 'slack:U123'
    assert ctx.actor.groups == ()


def test_current_context_is_scoped_and_resettable():
    ctx = RequestContext.system()
    assert get_current_context() is None

    token = set_current_context(ctx)
    assert get_current_context() is ctx
    reset_current_context(token)

    assert get_current_context() is None


def test_current_context_is_visible_in_worker_threads_started_with_a_copied_context():
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    ctx = RequestContext.system()
    token = set_current_context(ctx)
    try:
        with ThreadPoolExecutor() as pool:
            seen = pool.submit(contextvars.copy_context().run, get_current_context).result()
    finally:
        reset_current_context(token)

    assert seen is ctx
