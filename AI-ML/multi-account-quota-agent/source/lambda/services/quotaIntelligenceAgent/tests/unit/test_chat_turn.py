# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""run_chat_turn: failed attempts are counted and a retry never replays a turn that is already slow."""

from types import SimpleNamespace

import pytest

import api.chat as chat
from api import deps
from data.models import AgentResponse
from errors import AgentOperationError

USAGE = {'input_tokens': 100, 'output_tokens': 20, 'cache_read_tokens': 5, 'cache_write_tokens': 0,
         'model_id': 'm', 'cost_usd_estimate': 0.0}


class Boom(Exception):
    """Classified as a retryable model error because the message names bedrock."""

    def __init__(self, partial=None):
        super().__init__('bedrock stream failed')
        self.partial_usage = partial


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class FakeAgent:
    def __init__(self, outcomes, clock, advance_per_call=0.0):
        self.outcomes = list(outcomes)
        self.calls = 0
        self.clock = clock
        self.advance = advance_per_call

    def invoke(self, message, session_id, accounts, regions):
        self.calls += 1
        self.clock.now += self.advance
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeLimiter:
    def __init__(self):
        self.recorded = []

    def record_tokens(self, sub, input_tokens, output_tokens):
        self.recorded.append((sub, input_tokens, output_tokens))


@pytest.fixture
def env(monkeypatch):
    clock = Clock()
    limiter = FakeLimiter()
    monkeypatch.setattr(chat.time, 'monotonic', clock)
    monkeypatch.setattr('errors.handler.time.sleep', lambda s: None)
    monkeypatch.setattr(deps, 'chat_model_id', lambda: 'm')
    monkeypatch.setattr(deps, 'limiter', lambda: limiter)
    monkeypatch.setattr(chat, 'audit', lambda *a, **k: None)
    monkeypatch.setattr(chat, 'emit_metric', lambda *a, **k: None)

    def use(agent):
        monkeypatch.setattr(deps, 'agent', lambda model_id: agent)
    return SimpleNamespace(clock=clock, limiter=limiter, use=use)


def ctx():
    return SimpleNamespace(actor=SimpleNamespace(sub='sub-1'), session_id='sess-0001')


def good_turn():
    return AgentResponse(message='ok', session_id='sess-0001', usage=dict(USAGE), tool_calls=[])


def test_tokens_of_a_failed_attempt_are_counted_even_when_the_retry_succeeds(env):
    agent = FakeAgent([Boom(partial=dict(USAGE)), good_turn()], env.clock)
    env.use(agent)
    turn = chat.run_chat_turn(ctx(), 'hello', [], [])
    assert turn.message == 'ok' and agent.calls == 2
    assert env.limiter.recorded == [('sub-1', 105, 20)]


def test_tokens_of_a_turn_that_fails_for_good_are_counted(env):
    agent = FakeAgent([Boom(partial=dict(USAGE)), Boom(partial=dict(USAGE))], env.clock)
    env.use(agent)
    with pytest.raises(chat.ApiError):
        chat.run_chat_turn(ctx(), 'hello', [], [])
    assert env.limiter.recorded == [('sub-1', 105, 20), ('sub-1', 105, 20)]


def test_a_failure_without_usage_records_nothing(env):
    env.use(FakeAgent([Boom(), Boom()], env.clock))
    with pytest.raises(chat.ApiError):
        chat.run_chat_turn(ctx(), 'hello', [], [])
    assert env.limiter.recorded == []


def test_a_slow_failed_attempt_is_not_replayed(env):
    agent = FakeAgent([Boom(), good_turn()], env.clock, advance_per_call=chat.RETRY_ONLY_BEFORE_SECONDS + 1)
    env.use(agent)
    with pytest.raises(chat.ApiError):
        chat.run_chat_turn(ctx(), 'hello', [], [])
    assert agent.calls == 1


def test_a_fast_failed_attempt_is_still_retried(env):
    agent = FakeAgent([Boom(), good_turn()], env.clock, advance_per_call=1.0)
    env.use(agent)
    assert chat.run_chat_turn(ctx(), 'hello', [], []).message == 'ok' and agent.calls == 2


def test_partial_usage_reads_the_agents_accumulated_usage():
    from agent.usage import partial_usage
    agent = SimpleNamespace(event_loop_metrics=SimpleNamespace(
        accumulated_usage={'inputTokens': 40, 'outputTokens': 7, 'cacheReadInputTokens': 3}))
    summary = partial_usage(agent, 'us.anthropic.claude-sonnet-4-6')
    assert (summary['input_tokens'], summary['output_tokens'], summary['cache_read_tokens']) == (40, 7, 3)
    assert partial_usage(SimpleNamespace(event_loop_metrics=SimpleNamespace(accumulated_usage={})), 'm') is None
    assert partial_usage(object(), 'm') is None


# ---------------------------------------------------------------- inputs of the system prompt and the audit details

class KwargsAgent:
    def __init__(self):
        self.calls = []

    def invoke(self, message, session_id, accounts=(), regions=(), **kwargs):
        self.calls.append(kwargs)
        return good_turn()


def test_the_selection_note_and_the_scope_reach_the_agent_only_when_they_are_set(env):
    agent = KwargsAgent()
    env.use(agent)

    chat.run_chat_turn(ctx(), 'hello', [], [])
    chat.run_chat_turn(ctx(), 'hello', [], [], selection_note='The user\'s selection matches 40 accounts.',
                       workload_scope='scope')

    assert agent.calls == [{}, {'selection_note': 'The user\'s selection matches 40 accounts.', 'workload_scope': 'scope'}]


def test_extra_audit_details_are_added_to_the_success_record(env, monkeypatch):
    recorded = []
    monkeypatch.setattr(chat, 'audit', lambda *args, **kwargs: recorded.append((args, kwargs)))
    env.use(KwargsAgent())

    chat.run_chat_turn(ctx(), 'hello', ['self'], ['eu-west-1'], audit_details={'selectors': ['o-abc'], 'matched': 40})

    [(args, kwargs)] = recorded
    assert args[1:3] == ('chat.query', 'success')
    assert kwargs['details'] == {'accounts': ['self'], 'regions': ['eu-west-1'], 'selectors': ['o-abc'], 'matched': 40}


def test_degraded_features_are_added_to_the_success_details_only_when_there_are_some(env, monkeypatch):
    recorded = []
    monkeypatch.setattr(chat, 'audit', lambda *args, **kwargs: recorded.append(kwargs))

    class Degraded(KwargsAgent):
        def invoke(self, *args, **kwargs):
            turn = good_turn()
            turn.usage['degraded'] = ['cache']
            return turn

    env.use(Degraded())
    chat.run_chat_turn(ctx(), 'hello', [], [])
    env.use(KwargsAgent())
    chat.run_chat_turn(ctx(), 'hello', [], [])

    assert recorded[0]['details']['model_degraded'] == ['cache'] and 'model_degraded' not in recorded[1]['details']
