# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Slack integration: identity, daily caps, generic failure text, and alert posting."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from context import get_current_context
from data.models import AgentResponse, ExhaustionPrediction, QuotaAlert, SlackConfig
from integrations.slack_handler import FAILURE_TEXT, GREETING, SlackIntegration
from limits import LimitExceeded

USAGE = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 100, 'cache_write_tokens': 20}


class FakeAgent:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def invoke(self, message, session_id, accounts=(), regions=()):
        self.calls.append({'message': message, 'session_id': session_id, 'sub': get_current_context().actor.sub})
        if self.error:
            raise self.error
        return AgentResponse(message='EC2 is fine', session_id=session_id, usage=dict(USAGE),
                             tool_calls=[{'name': 'scan', 'args_sha256': 'c' * 64, 'duration_ms': 1, 'status': 'success'},
                                         {'name': 'scan', 'args_sha256': 'd' * 64, 'duration_ms': 1, 'status': 'success'}])


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr('integrations.slack_handler.App', MagicMock())
    monkeypatch.setattr('integrations.slack_handler.SlackRequestHandler', MagicMock())

    def build(agent=None, limiter=None, alert_channel='#quota'):
        return SlackIntegration(SlackConfig('bot-token-placeholder', 'signing-secret-placeholder', alert_channel), agent or FakeAgent(), limiter)

    return build


@pytest.fixture
def client():
    client = MagicMock()
    client.auth_test.return_value = {'user_id': 'UBOT'}
    return client


def test_a_mention_runs_under_the_slack_users_identity_with_a_threaded_reply(make, client):
    slack = make()
    say = MagicMock()

    slack.handle_mention({'text': '<@UBOT> what is my EC2 usage?', 'user': 'U1', 'channel': 'C1', 'ts': '1.2'}, say, client)

    assert slack.agent.calls == [{'message': 'what is my EC2 usage?', 'session_id': 'slack-C1-1.2', 'sub': 'slack:U1'}]
    assert say.call_args.kwargs['thread_ts'] == '1.2'
    blocks = say.call_args.kwargs['blocks']
    assert blocks[0]['text']['text'] == 'EC2 is fine'
    assert blocks[1]['elements'][0]['text'] == '_Tools used: scan_'


def test_the_context_is_cleared_after_each_message(make, client):
    make().handle_dm({'text': 'hi', 'user': 'U1', 'channel': 'D1'}, MagicMock(), client)

    assert get_current_context() is None


def test_an_empty_mention_gets_the_greeting(make, client):
    slack, say = make(), MagicMock()

    slack.handle_mention({'text': '<@UBOT>', 'user': 'U1', 'channel': 'C1', 'ts': '1.2'}, say, client)

    assert say.call_args.kwargs['text'] == GREETING and slack.agent.calls == []


def test_dms_from_bots_and_empty_dms_are_ignored(make, client):
    slack, say = make(), MagicMock()

    slack.handle_dm({'text': 'hi', 'bot_id': 'B1', 'user': 'U1', 'channel': 'D1'}, say, client)
    slack.handle_dm({'text': '', 'user': 'U1', 'channel': 'D1'}, say, client)

    assert slack.agent.calls == [] and not say.called


def test_a_dm_session_is_per_user(make, client):
    slack = make()

    slack.handle_dm({'text': 'hi', 'user': 'U7', 'channel': 'D1'}, MagicMock(), client)

    assert slack.agent.calls[0]['session_id'] == 'slack-dm-U7'


def test_failures_show_a_generic_message_not_the_exception(make, client):
    slack, say = make(FakeAgent(RuntimeError('secret detail')), None), MagicMock()

    slack.handle_dm({'text': 'hi', 'user': 'U1', 'channel': 'D1'}, say, client)

    assert say.call_args.kwargs['text'] == FAILURE_TEXT


def test_the_daily_cap_applies_to_slack_users(make, client):
    limiter = MagicMock()
    limiter.start_request.side_effect = LimitExceeded(200, 200, '2026-10-10T00:00:00+00:00')
    slack, say = make(limiter=limiter), MagicMock()

    slack.handle_dm({'text': 'hi', 'user': 'U1', 'channel': 'D1'}, say, client)

    assert 'daily requests limit' in say.call_args.kwargs['text']
    assert slack.agent.calls == []


def test_tokens_are_recorded_against_the_slack_user(make, client):
    limiter = MagicMock()

    make(limiter=limiter).handle_dm({'text': 'hi', 'user': 'U1', 'channel': 'D1'}, MagicMock(), client)

    limiter.start_request.assert_called_once_with('slack:U1')
    limiter.record_tokens.assert_called_once_with('slack:U1', 130, 5)


def alert(prediction=None):
    return QuotaAlert('ec2', 'L-1216C47A', 'Running instances', '111122223333', 'us-east-1', 85.0, 'WARN', prediction,
                      'Request an increase', datetime(2026, 10, 9, tzinfo=timezone.utc))


def test_a_proactive_alert_is_posted_to_the_configured_channel(make):
    slack = make()

    assert slack.post_proactive_alert(alert(ExhaustionPrediction(12, None, 85.0, 1.0, 'high', 'x'))) is True

    kwargs = slack.app.client.chat_postMessage.call_args.kwargs
    assert kwargs['channel'] == '#quota'
    blocks = kwargs['attachments'][0]['blocks']
    assert any('about *12 days*' in str(b) for b in blocks)
    assert any('85.0%' in str(b) for b in blocks)


def test_an_alert_without_a_channel_is_not_posted(make):
    slack = make(alert_channel=None)

    assert slack.post_proactive_alert(alert()) is False
    assert not slack.app.client.chat_postMessage.called


def test_a_slack_api_error_returns_false(make):
    slack = make()
    slack.app.client.chat_postMessage.side_effect = SlackApiError('nope', {'error': 'channel_not_found'})

    assert slack.post_proactive_alert(alert()) is False


def test_lambda_events_are_delegated_to_the_bolt_handler(make):
    slack = make()
    slack.handler.handle.return_value = {'statusCode': 200}

    assert slack.handle_lambda_event({'e': 1}, object()) == {'statusCode': 200}
