# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The agent builds a fresh Strands Agent per request on top of a stored, per-user history."""

import dataclasses

import pytest
from botocore.exceptions import ClientError
from strands import tool
from strands.types.exceptions import ModelThrottledException

from context import Actor, RequestContext, get_current_context, reset_current_context, set_current_context
from data.models import AgentConfig
from tests.fakes.model import ScriptedModel, text_turn, tool_turn

import agent.core as core


@tool
def lookup_quota(service_code: str) -> str:
    """Return the utilization of a service's main quota."""
    return f'{service_code}: 42 percent'


seen_actors = []


@tool
def whoami() -> str:
    """Report the caller the tool runs for."""
    seen_actors.append(get_current_context().actor.sub)
    return 'ok'


@tool
def failing_tool() -> str:
    """Always fails."""
    raise RuntimeError('boom')


class MemoryStore:
    def __init__(self):
        self.items = {}
        self.saves = 0

    def load(self, sub, session_id):
        return self.items.get((sub, session_id), [])

    def save(self, sub, session_id, messages):
        self.saves += 1
        self.items[(sub, session_id)] = list(messages)


def make_ctx(sub='user-a') -> RequestContext:
    base = RequestContext.system()
    return dataclasses.replace(base, actor=Actor(sub=sub, username='u', email='', groups=(), source_ip='',
                                                 user_agent_hash=''))


@pytest.fixture
def bedrock_calls(monkeypatch):
    """Replace BedrockModel with the scripted model and capture how it was constructed."""
    created = []

    def factory(**kwargs):
        model = ScriptedModel(**{k: v for k, v in kwargs.items() if k == 'turns'})
        model.init_kwargs = kwargs
        created.append(model)
        return model

    monkeypatch.setattr(core, 'BedrockModel', factory)
    return created


MODEL = 'us.anthropic.claude-sonnet-4-6'


def build_agent(turns, store=None, tools=(lookup_quota,), accounts=(), model_id=MODEL, **kwargs):
    config = AgentConfig(hub_account_id='111111111111', aws_region='us-east-1', model_id=model_id)
    agent = core.QuotaIntelligenceAgent(config, session_store=store, tools=list(tools),
                                        accounts_provider=lambda ctx: list(accounts), **kwargs)
    agent.model.turns = list(turns)
    return agent


def run(agent, message='hello', session_id='session-0001', sub='user-a', **kwargs):
    token = set_current_context(make_ctx(sub))
    try:
        return agent.invoke(message, session_id, **kwargs)
    finally:
        reset_current_context(token)


def test_answer_usage_and_cost_come_from_the_model_metadata(bedrock_calls, monkeypatch):
    monkeypatch.setenv('MODEL_ID', MODEL)
    monkeypatch.setenv('MODEL_INPUT_USD_PER_MILLION', '3.3')
    monkeypatch.setenv('MODEL_OUTPUT_USD_PER_MILLION', '16.5')
    agent = build_agent([text_turn('All good', input_tokens=1000, output_tokens=200, cache_read=500, cache_write=100)])

    response = run(agent)

    assert response.message == 'All good'
    assert response.usage['input_tokens'] == 1000
    assert response.usage['output_tokens'] == 200
    assert response.usage['cache_read_tokens'] == 500
    assert response.usage['cache_write_tokens'] == 100
    assert response.usage['model_id'] == 'us.anthropic.claude-sonnet-4-6'
    assert response.usage['cost_basis'] == 'list_price' and 'degraded' not in response.usage
    assert response.usage['cost_usd_estimate'] == pytest.approx(0.003300 + 0.0033 + 0.000165 + 0.0004125, abs=1e-6)


def test_tool_calls_are_recorded_with_hashed_arguments(bedrock_calls):
    agent = build_agent([tool_turn('lookup_quota', {'service_code': 'ec2'}), text_turn('EC2 is at 42 percent')])

    response = run(agent)

    assert [c['name'] for c in response.tool_calls] == ['lookup_quota']
    call = response.tool_calls[0]
    assert call['status'] == 'success'
    assert len(call['args_sha256']) == 64
    assert 'ec2' not in str(call)
    assert isinstance(call['duration_ms'], int)


def test_tools_run_under_the_requesting_users_context(bedrock_calls):
    seen_actors.clear()
    agent = build_agent([tool_turn('whoami', {}), text_turn('done')], tools=[whoami])

    run(agent, sub='user-z')

    assert seen_actors == ['user-z']


def test_failed_tool_is_recorded_as_error(bedrock_calls):
    agent = build_agent([tool_turn('failing_tool', {}), text_turn('That tool failed')], tools=[failing_tool])

    assert run(agent).tool_calls[0]['status'] == 'error'


def test_history_is_loaded_per_user_and_saved_after_the_turn(bedrock_calls):
    store = MemoryStore()
    agent = build_agent([text_turn('first'), text_turn('second')], store=store)

    run(agent, 'one', sub='user-a')
    run(agent, 'two', sub='user-a')

    sent = agent.model.calls[1]['messages']
    assert [m['content'][0]['text'] for m in sent if m['role'] == 'user'] == ['one', 'two']
    assert len(store.items[('user-a', 'session-0001')]) == 4


def test_a_second_user_never_sees_the_first_users_conversation(bedrock_calls):
    store = MemoryStore()
    agent = build_agent([text_turn('private answer'), text_turn('fresh answer')], store=store)

    run(agent, 'my secret question', sub='user-a')
    run(agent, 'hello', sub='user-b')

    second_call_text = str(agent.model.calls[1]['messages'])
    assert 'my secret question' not in second_call_text
    assert 'private answer' not in second_call_text


def test_no_conversation_state_is_kept_on_the_agent_object(bedrock_calls):
    agent = build_agent([text_turn('a'), text_turn('b')])

    run(agent, 'first')
    run(agent, 'second')

    assert [m['role'] for m in agent.model.calls[1]['messages']] == ['user']


def test_nothing_is_saved_when_the_turn_fails(bedrock_calls):
    store = MemoryStore()
    agent = build_agent([], store=store)
    agent.model.failure = RuntimeError('model down')

    with pytest.raises(RuntimeError):
        run(agent)

    assert store.saves == 0


def test_model_throttling_surfaces_quickly(bedrock_calls, monkeypatch):
    sleeps = []
    monkeypatch.setattr('asyncio.sleep', lambda s: sleeps.append(s) or _noop())
    agent = build_agent([])
    agent.model.failure = ModelThrottledException('slow down')

    with pytest.raises(ModelThrottledException):
        run(agent)

    assert len(agent.model.calls) == 3
    assert max(sleeps) <= core._MODEL_RETRY['max_delay']


async def _noop():
    return None


def test_system_prompt_lists_accessible_accounts_by_alias_and_last_four(bedrock_calls):
    view = type('View', (), {'alias': 'prod-payments', 'account_id': '222233334444'})()
    agent = build_agent([text_turn('ok')], accounts=[view])

    run(agent, accounts=['222233334444'], regions=['eu-west-1'])

    prompt = agent.model.calls[0]['system_prompt']
    assert 'prod-payments (…4444)' in prompt
    assert '222233334444' not in prompt
    assert 'limit the analysis to them: prod-payments (…4444)' in prompt
    assert 'eu-west-1' in prompt


def test_prompt_cache_checkpoint_sits_between_static_and_deployment_parts(bedrock_calls):
    agent = build_agent([text_turn('ok')])

    run(agent)

    blocks = agent.model.calls[0]['system_prompt_content']
    assert [list(b)[0] for b in blocks] == ['text', 'cachePoint', 'text']
    assert 'About this deployment' in blocks[2]['text']
    assert 'About this deployment' not in blocks[0]['text']


def test_prompt_cache_can_be_disabled(bedrock_calls, monkeypatch):
    monkeypatch.setenv('ENABLE_PROMPT_CACHE', 'false')
    agent = build_agent([text_turn('ok')])

    run(agent)

    assert 'cache_tools' not in bedrock_calls[0].init_kwargs
    assert all('cachePoint' not in b for b in agent.model.calls[0]['system_prompt_content'])


def test_model_gets_tool_cache_point_and_the_guardrail(bedrock_calls, monkeypatch):
    monkeypatch.setenv('BEDROCK_GUARDRAIL_ID', 'gr-123')
    monkeypatch.setenv('BEDROCK_GUARDRAIL_VERSION', '3')

    build_agent([])

    kwargs = bedrock_calls[0].init_kwargs
    assert kwargs['cache_tools'] == 'default'
    assert (kwargs['guardrail_id'], kwargs['guardrail_version']) == ('gr-123', '3')


def test_account_listing_failure_does_not_break_the_turn(bedrock_calls):
    def broken(ctx):
        raise RuntimeError('registry down')

    agent = build_agent([text_turn('still works')])
    agent._accounts_provider = broken

    assert run(agent).message == 'still works'


def test_streamed_answers_are_not_printed(bedrock_calls, capsys):
    agent = build_agent([text_turn('visible only in the response')])

    run(agent)

    assert 'visible only in the response' not in capsys.readouterr().out


def _registry_with(monkeypatch, **methods):
    registry = type('PluginRegistry', (), methods)
    monkeypatch.setattr(core, 'PluginRegistry', registry)
    monkeypatch.setattr(core, 'core_tools', lambda: [lookup_quota])


def test_load_tools_combines_core_and_plugin_tools(monkeypatch):
    _registry_with(monkeypatch, shared=classmethod(lambda cls: cls()), tool_functions=lambda self: [failing_tool])

    assert core.load_tools() == [lookup_quota, failing_tool]


def test_load_tools_survives_a_broken_plugin_registry(monkeypatch):
    def explode(cls):
        raise RuntimeError('bad QS_PLUGINS')

    _registry_with(monkeypatch, shared=classmethod(explode))

    assert core.load_tools() == [lookup_quota]


def test_load_tools_registers_every_core_tool_and_the_enabled_plugin_tools(monkeypatch):
    """The real registry and the real core tool list, as the deployed agent builds them."""
    from plugins.registry import PluginRegistry
    from tools import core_tools

    monkeypatch.setenv('QS_PLUGINS', '[{"id": "trusted_advisor"}]')
    PluginRegistry.reset_shared()
    try:
        names = [t.tool_name for t in core.load_tools()]
    finally:
        PluginRegistry.reset_shared()

    assert names[:len(core_tools())] == [t.tool_name for t in core_tools()]
    assert 'trusted_advisor_service_limits' in names
    assert len(names) == len(set(names))


# ---------------------------------------------------------------- configuration: price, id, signature

def test_a_model_without_a_configured_price_has_no_estimate(bedrock_calls, monkeypatch):
    monkeypatch.delenv('MODEL_INPUT_USD_PER_MILLION')
    monkeypatch.delenv('MODEL_OUTPUT_USD_PER_MILLION')
    response = run(build_agent([text_turn('ok', input_tokens=1000)]))

    assert response.usage['cost_usd_estimate'] is None and response.usage['cost_basis'] == 'price_not_set'
    assert response.usage['input_tokens'] == 1000


def test_the_model_id_has_no_default():
    with pytest.raises(TypeError):
        AgentConfig(hub_account_id='1', aws_region='us-east-1')


def test_invoke_accepts_the_workload_scope_and_the_selection_note(bedrock_calls):
    agent = build_agent([text_turn('ok')])

    assert run(agent, workload_scope=None, selection_note='The user\'s selection matches 40 accounts.').message == 'ok'


def test_a_generation_5_model_gets_no_temperature_and_the_output_floor(bedrock_calls):
    build_agent([], model_id='global.anthropic.claude-sonnet-5')

    kwargs = bedrock_calls[0].init_kwargs
    assert 'temperature' not in kwargs and kwargs['max_tokens'] == 4096 and kwargs['cache_tools'] == 'default'
    assert kwargs['model_id'] == 'global.anthropic.claude-sonnet-5' and kwargs['region_name'] == 'us-east-1'


def test_another_family_gets_no_cache_point_anywhere(bedrock_calls):
    agent = build_agent([text_turn('ok')], model_id='eu.amazon.nova-pro-v1:0')

    run(agent)

    kwargs = bedrock_calls[0].init_kwargs
    assert 'cache_tools' not in kwargs and kwargs['temperature'] == 0.1 and kwargs['max_tokens'] == 4096
    assert all('cachePoint' not in b for b in agent.model.calls[0]['system_prompt_content'])


def test_a_plain_claude_keeps_the_temperature_and_the_base_budget(bedrock_calls):
    build_agent([])

    kwargs = bedrock_calls[0].init_kwargs
    assert kwargs['temperature'] == 0.1 and kwargs['max_tokens'] == core.MAX_OUTPUT_TOKENS


# ---------------------------------------------------------------- the degrade loop

def _validation(message):
    return ClientError({'Error': {'Code': 'ValidationException', 'Message': message}}, 'ConverseStream')


class SharedScript:
    """One script of outcomes (an exception to raise or a turn to replay) shared by every model the agent builds."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.models = []

    def factory(self, **kwargs):
        script = self

        class Model(ScriptedModel):
            async def stream(self, messages, tool_specs=None, system_prompt=None, **extra):
                self.calls.append({'system_prompt_content': extra.get('system_prompt_content'), 'tool_names': [
                    t['name'] for t in (tool_specs or [])]})
                outcome = script.outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                for event in outcome:
                    yield event

        model = Model()
        model.init_kwargs = kwargs
        self.models.append(model)
        return model


@pytest.fixture
def script(monkeypatch):
    holder = {}

    def use(outcomes):
        holder['script'] = SharedScript(outcomes)
        monkeypatch.setattr(core, 'BedrockModel', holder['script'].factory)
        return holder['script']
    return use


def agent_with_script(use, outcomes, **kwargs):
    shared = use(outcomes)
    config = AgentConfig(hub_account_id='111111111111', aws_region='us-east-1', model_id=kwargs.pop('model_id', MODEL))
    agent = core.QuotaIntelligenceAgent(config, session_store=kwargs.pop('store', None), tools=[lookup_quota],
                                        accounts_provider=lambda ctx: [])
    return agent, shared


def test_a_rejected_cache_point_is_dropped_and_the_turn_is_built_again(script, caplog):
    from agent.model_capabilities import DEGRADED
    agent, shared = agent_with_script(script, [_validation('The model does not support the cachePoint block'),
                                               text_turn('answer without caching')])

    with caplog.at_level('WARNING'):
        response = run(agent)

    assert response.message == 'answer without caching'
    assert len(shared.models) == 2 and 'cache_tools' in shared.models[0].init_kwargs
    assert 'cache_tools' not in shared.models[1].init_kwargs
    assert all('cachePoint' not in b for b in shared.models[1].calls[0]['system_prompt_content'])
    assert any('cachePoint' in b for b in shared.models[0].calls[0]['system_prompt_content'])
    assert DEGRADED.disabled(MODEL) == frozenset({'cache'})
    assert response.usage['degraded'] == ['cache']
    assert 'model feature degraded: feature=cache model_id=' + MODEL + ' error_code=ValidationException' in caplog.text


def test_the_degrade_is_remembered_for_the_next_turn_of_the_container(script):
    agent, shared = agent_with_script(script, [_validation('cachePoint is not supported'), text_turn('one'),
                                               text_turn('two')])

    run(agent, 'first')
    second = run(agent, 'second', session_id='session-0002')

    assert second.message == 'two' and len(shared.models) == 2     # no further model was built for the second turn
    assert all('cachePoint' not in b for b in shared.models[1].calls[1]['system_prompt_content'])
    assert second.usage['degraded'] == ['cache']


def test_a_new_agent_in_the_same_container_starts_without_the_rejected_feature(script):
    from agent.model_capabilities import DEGRADED
    DEGRADED.add(MODEL, 'cache')

    _, shared = agent_with_script(script, [])

    assert 'cache_tools' not in shared.models[0].init_kwargs


def test_a_rejected_temperature_is_dropped(script):
    agent, shared = agent_with_script(script, [_validation('temperature is not supported for this model'),
                                               text_turn('ok')], model_id='eu.amazon.nova-pro-v1:0')

    assert run(agent).message == 'ok'
    assert shared.models[0].init_kwargs['temperature'] == 0.1 and 'temperature' not in shared.models[1].init_kwargs


def test_the_error_code_gates_the_degrade(script):
    denied = ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'cachePoint temperature'}}, 'ConverseStream')
    agent, shared = agent_with_script(script, [denied])

    with pytest.raises(Exception) as caught:
        run(agent)

    assert len(shared.models) == 1
    assert caught.value.partial_usage is None


def test_no_retry_once_a_tool_has_run(script):
    store = MemoryStore()
    agent, shared = agent_with_script(script, [tool_turn('lookup_quota', {'service_code': 'ec2'}),
                                               _validation('cachePoint is not supported')], store=store)

    with pytest.raises(Exception):
        run(agent)

    assert len(shared.models) == 1 and store.saves == 0       # replaying would run the tool a second time


def test_a_feature_is_retried_once_only(script):
    from agent.model_capabilities import DEGRADED
    DEGRADED.add(MODEL, 'cache')                                # already off: a further rejection is not degradable again
    agent, shared = agent_with_script(script, [_validation('cachePoint is not supported')])
    shared.models.clear()

    with pytest.raises(Exception):
        run(agent)

    assert len(shared.models) == 0 and len(shared.outcomes) == 0


def test_at_most_two_degrade_retries_per_turn(script):
    agent, shared = agent_with_script(script, [_validation('cachePoint rejected'), _validation('temperature rejected'),
                                               _validation('cachePoint rejected again'), text_turn('never reached')])

    with pytest.raises(Exception, match='rejected again'):
        run(agent)

    assert len(shared.models) == 3 and len(shared.outcomes) == 1


def test_both_features_can_be_dropped_in_one_turn(script):
    from agent.model_capabilities import DEGRADED
    agent, shared = agent_with_script(script, [_validation('cachePoint rejected'), _validation('temperature rejected'),
                                               text_turn('ok')])

    response = run(agent)

    assert response.message == 'ok' and len(shared.models) == 3
    assert DEGRADED.disabled(MODEL) == frozenset({'cache', 'temperature'})
    assert response.usage['degraded'] == ['cache', 'temperature']
    last = shared.models[2].init_kwargs
    assert 'cache_tools' not in last and 'temperature' not in last


def test_the_degrade_emits_its_metric(script, monkeypatch):
    emitted = []
    monkeypatch.setattr(core, 'emit_metric', lambda *args, **kwargs: emitted.append(args[:3]))
    agent, _ = agent_with_script(script, [_validation('cachePoint rejected'), text_turn('ok')])

    run(agent)

    assert emitted == [('ModelFeatureDegraded', 1, 'Count')]


def test_the_history_is_unchanged_by_a_degrade_retry(script):
    store = MemoryStore()
    agent, shared = agent_with_script(script, [_validation('cachePoint rejected'), text_turn('ok')], store=store)

    run(agent, 'hello')

    assert [m['role'] for m in store.items[('user-a', 'session-0001')]] == ['user', 'assistant']


# ---------------------------------------------------------------- the turn budget

class StepClock:
    """core._now: the first reading starts the turn, later readings are `later` seconds after it."""

    def __init__(self, later):
        self.later, self.readings = later, 0

    def __call__(self):
        self.readings += 1
        return 0.0 if self.readings == 1 else self.later


def test_a_turn_past_22_seconds_does_not_start_a_further_model_call(script, monkeypatch):
    from errors.bedrock import ModelTooSlow
    monkeypatch.setattr(core, '_now', StepClock(23.0))
    agent, shared = agent_with_script(script, [tool_turn('lookup_quota', {'service_code': 'ec2', }, input_tokens=50),
                                               text_turn('never reached')])

    with pytest.raises(ModelTooSlow) as caught:
        run(agent)

    assert caught.value.model_id == MODEL and core.MODEL_TURN_BUDGET_SECONDS == 22
    assert len(shared.models[0].calls) == 1 and len(shared.outcomes) == 1
    assert caught.value.partial_usage['input_tokens'] == 50      # the first call was billed and is handed to the caller


def test_a_turn_under_the_budget_continues(script, monkeypatch):
    monkeypatch.setattr(core, '_now', StepClock(21.9))
    agent, _ = agent_with_script(script, [tool_turn('lookup_quota', {'service_code': 'ec2'}), text_turn('done')])

    assert run(agent).message == 'done'


def test_the_first_model_call_is_never_refused(script, monkeypatch):
    monkeypatch.setattr(core, '_now', StepClock(500.0))
    agent, _ = agent_with_script(script, [text_turn('a single slow call')])

    assert run(agent).message == 'a single slow call'


def test_a_slow_turn_is_not_saved(script, monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(core, '_now', StepClock(40.0))
    agent, _ = agent_with_script(script, [tool_turn('lookup_quota', {'service_code': 'ec2'}), text_turn('x')], store=store)

    with pytest.raises(Exception):
        run(agent)

    assert store.saves == 0


def test_the_prompt_account_list_limit_defaults_to_20_and_is_read_from_the_environment():
    assert core.PROMPT_ACCOUNT_LIST_MAX == 20


def test_the_scope_and_the_selection_note_reach_the_prompt_builder_hook(bedrock_calls):
    seen = []
    agent = build_agent([text_turn('ok')])
    original = agent._system_prompt
    agent._system_prompt = lambda *args: seen.append(args[3:]) or original(*args)

    run(agent, workload_scope='scope', selection_note='note')

    assert seen == [('note', 'scope')]
