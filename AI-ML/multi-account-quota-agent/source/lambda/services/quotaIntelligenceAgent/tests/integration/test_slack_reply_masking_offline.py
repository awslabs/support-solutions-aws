# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Slack reply is masked like the chat answer: keys and the account id inside an ARN, not a bare account id."""

import json
from unittest.mock import MagicMock

import pytest

from data.models import AgentResponse, SlackConfig
from integrations.slack_handler import SlackIntegration

ACCESS_KEY = 'AKIAIOSFODNN7EXAMPLE'  # pragma: allowlist secret  # gitleaks:allow
SECRET_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'  # pragma: allowlist secret  # nosec B105 - AWS documentation example key  # gitleaks:allow
ARN_ACCOUNT = '111122223333'
DIRTY = (f'Use key {ACCESS_KEY} with secret_access_key={SECRET_KEY} on role '
         f'arn:aws:iam::{ARN_ACCOUNT}:role/Admin in account {ARN_ACCOUNT}.')
MASKED = ('Use key [ACCESS_KEY_REDACTED] with secret_access_key=[SECRET_REDACTED] on role '
          f'arn:aws:iam::[ACCOUNT_ID]:role/Admin in account {ARN_ACCOUNT}.')
USAGE = {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 0, 'cache_write_tokens': 0}


class DirtyAgent:
    """Answers every prompt with a message that holds secrets."""

    def invoke(self, message, session_id, accounts=(), regions=()):
        return AgentResponse(message=DIRTY, session_id=session_id, usage=dict(USAGE), tool_calls=[])


@pytest.fixture
def slack(monkeypatch):
    monkeypatch.setattr('integrations.slack_handler.App', MagicMock())
    monkeypatch.setattr('integrations.slack_handler.SlackRequestHandler', MagicMock())
    return SlackIntegration(SlackConfig('bot-token-placeholder', 'signing-secret-placeholder', '#quota'), DirtyAgent(), None)


def test_a_slack_mention_is_answered_with_the_masked_text(slack):
    client, say = MagicMock(), MagicMock()
    client.auth_test.return_value = {'user_id': 'UBOT'}

    slack.handle_mention({'text': '<@UBOT> what is my usage?', 'user': 'U1', 'channel': 'C1', 'ts': '1.2'}, say, client)

    blocks = say.call_args.kwargs['blocks']
    assert blocks[0]['text']['text'] == MASKED
    assert ACCESS_KEY not in json.dumps(blocks) and SECRET_KEY not in json.dumps(blocks)


def test_a_slack_direct_message_is_answered_with_the_masked_text(slack):
    say = MagicMock()

    slack.handle_dm({'text': 'what is my usage?', 'user': 'U1', 'channel': 'D1'}, say, MagicMock())

    assert say.call_args.kwargs['blocks'][0]['text']['text'] == MASKED
