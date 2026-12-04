# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Amazon Nova writes its reasoning as <thinking> text before it answers; the chat and the scan summary show only the answer."""

import pytest

import agent.core as core
from agent.response_text import visible_text
from data.models import AgentConfig
from src.fleet.summary import StrandsSummarizer
from tests.fakes.model import ScriptedModel, text_turn
from tests.unit.plugins.stubs import make_finding
from tests.unit.test_agent_core import MemoryStore, run

NOVA = 'amazon.nova-pro-v1:0'
NOVA_ANSWER = '<thinking>The user asks about the vCPU quota. I will answer from the tool result.</thinking>\n\nThe quota is at 42 percent.'


@pytest.mark.parametrize('raw, shown', [
    (NOVA_ANSWER, 'The quota is at 42 percent.'),
    ('<thinking>one</thinking>\n<thinking>two</thinking>\nAnswer', 'Answer'),
    ('<THINKING>Loud</THINKING> Answer', 'Answer'),
    ('Answer first <thinking>and a note that never ends', 'Answer first'),
    ('<thinking>\nmultiple\nlines\n</thinking>\nAnswer', 'Answer'),
    ('No reasoning here.', 'No reasoning here.'),
    ('  padded  ', 'padded'),
])
def test_a_reasoning_block_is_not_shown(raw, shown):
    assert visible_text(raw) == shown


def test_an_answer_that_is_only_a_reasoning_block_falls_back_to_the_text_as_it_is():
    """Showing the reasoning is better than showing nothing."""
    assert visible_text('<thinking>only this</thinking>') == '<thinking>only this</thinking>'
    assert visible_text('<thinking>unterminated') == '<thinking>unterminated'


def test_nothing_is_stripped_from_text_that_only_mentions_the_word():
    assert visible_text('The thinking tag is not used here') == 'The thinking tag is not used here'


def test_the_chat_answer_has_no_reasoning_block_and_the_stored_history_keeps_it(monkeypatch):
    created = []

    def factory(**kwargs):
        model = ScriptedModel()
        model.init_kwargs = kwargs
        created.append(model)
        return model

    monkeypatch.setattr(core, 'BedrockModel', factory)
    store = MemoryStore()
    config = AgentConfig(hub_account_id='111111111111', aws_region='us-east-1', model_id=NOVA)
    agent = core.QuotaIntelligenceAgent(config, session_store=store, tools=[], accounts_provider=lambda ctx: [])
    agent.model.turns = [text_turn(NOVA_ANSWER)]

    response = run(agent)

    assert response.message == 'The quota is at 42 percent.'
    stored = store.items[('user-a', 'session-0001')]
    assert any('<thinking>' in block.get('text', '') for message in stored for block in message['content'])


class _Result:
    metrics = None

    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


class _Agent:
    def __init__(self, text):
        self.text = text

    def __call__(self, prompt):
        return _Result(self.text)


def test_the_scan_summary_has_no_reasoning_block():
    result = StrandsSummarizer('m', agent_factory=lambda _: _Agent(NOVA_ANSWER)).summarize([make_finding()])

    assert result.text == 'The quota is at 42 percent.'


def test_the_scan_summary_still_refuses_an_answer_without_text():
    with pytest.raises(ValueError, match='no text'):
        StrandsSummarizer('m', agent_factory=lambda _: _Agent('   ')).summarize([make_finding()])
