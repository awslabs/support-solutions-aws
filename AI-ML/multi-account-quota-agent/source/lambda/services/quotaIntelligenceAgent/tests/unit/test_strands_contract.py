# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What Multi-Account Quota Agent relies on from Strands, pinned so that an upgrade that changes it fails here.

The Lambda bundle pins strands-agents in requirements.txt (the version the sample was tested with); the development
environment may hold a newer release. These tests check the interfaces the code passes and reads, on whichever version is
installed. The run against the pinned release is documented in TEST_COMMANDS and is not a gate.
"""

import importlib.metadata
import pathlib
import re
import warnings

import pytest
from packaging.version import Version
from strands import Agent, tool
from strands.hooks import BeforeModelCallEvent, HookProvider
from strands.models import BedrockModel
from strands.types import exceptions

from tests.fakes.model import ScriptedModel, text_turn, tool_turn

AGENT_DIR = pathlib.Path(__file__).resolve().parents[2]


def pinned_version() -> Version:
    text = (AGENT_DIR / 'requirements.txt').read_text()
    return Version(re.search(r'^strands-agents==([0-9][^\s#]*)', text, re.MULTILINE).group(1))


def build_request(model, messages, tool_specs, system_prompt_content):
    """The Converse request of a BedrockModel; the method is private (`_format_request`) in the pinned release."""
    method = getattr(model, 'format_request', None) or model._format_request
    return method(messages, tool_specs, system_prompt_content=system_prompt_content)


def test_the_installed_strands_is_not_older_than_the_pin():
    assert Version(importlib.metadata.version('strands-agents')) >= pinned_version()


def test_the_bedrock_model_accepts_every_key_the_code_passes():
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', DeprecationWarning)       # newer releases deprecate cache_tools in favour of CacheConfig
        model = BedrockModel(model_id='global.anthropic.claude-sonnet-4-6', region_name='eu-west-1', temperature=0.1,
                             max_tokens=1536, cache_tools='default', guardrail_id='gr-1', guardrail_version='3')
    assert model.config['model_id'] == 'global.anthropic.claude-sonnet-4-6'
    assert (model.config['temperature'], model.config['max_tokens'], model.config['cache_tools']) == (0.1, 1536, 'default')
    assert (model.config['guardrail_id'], model.config['guardrail_version']) == ('gr-1', '3')


def test_the_request_has_a_tool_cache_point_a_system_cache_point_and_no_extra_model_fields():
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', DeprecationWarning)
        model = BedrockModel(model_id='m', region_name='eu-west-1', temperature=0.1, max_tokens=100, cache_tools='default')
    request = build_request(
        model,
        [{'role': 'user', 'content': [{'text': 'hi'}]}],
        [{'name': 't', 'description': 'd', 'inputSchema': {'json': {'type': 'object', 'properties': {}}}}],
        [{'text': 'static'}, {'cachePoint': {'type': 'default'}}, {'text': 'dynamic'}])
    assert {'cachePoint': {'type': 'default'}} in request['toolConfig']['tools']
    assert {'cachePoint': {'type': 'default'}} in request['system']
    assert request['inferenceConfig'] == {'maxTokens': 100, 'temperature': 0.1}
    assert 'additionalModelRequestFields' not in request


def test_a_model_built_without_temperature_or_cache_sends_neither():
    model = BedrockModel(model_id='m', region_name='eu-west-1', max_tokens=100)
    request = build_request(model, [{'role': 'user', 'content': [{'text': 'hi'}]}], None, None)
    assert request['inferenceConfig'] == {'maxTokens': 100} and 'toolConfig' not in request


def test_the_hook_interface_the_turn_budget_uses_exists():
    assert issubclass(HookProvider, object) and hasattr(HookProvider, 'register_hooks')
    assert BeforeModelCallEvent is not None


@tool
def noop() -> str:
    """Do nothing."""
    return 'ok'


class _Stop(Exception):
    pass


class _RaiseOnSecondCall(HookProvider):
    def __init__(self):
        self.calls = 0

    def register_hooks(self, registry, **kwargs):
        registry.add_callback(BeforeModelCallEvent, self.before)

    def before(self, event):
        self.calls += 1
        if self.calls > 1:
            raise _Stop('second model call')


def test_a_hook_that_raises_before_the_second_model_call_stops_the_turn_and_its_error_is_reachable():
    model = ScriptedModel([tool_turn('noop', {}), text_turn('never')])
    hook = _RaiseOnSecondCall()
    agent = Agent(model=model, tools=[noop], callback_handler=None, hooks=[hook])

    with pytest.raises(Exception) as caught:
        agent('hi')

    assert hook.calls == 2 and len(model.calls) == 1
    chain = []
    current = caught.value
    while current is not None and len(chain) < 6:
        chain.append(current)
        current = getattr(current, 'original_exception', None) or current.__cause__
    assert any(isinstance(item, _Stop) for item in chain)
    assert 'noop' in agent.event_loop_metrics.tool_metrics                  # the degrade loop reads this to refuse a replay


def test_tool_metrics_start_empty_and_usage_is_read_from_accumulated_usage():
    model = ScriptedModel([text_turn('hello', input_tokens=11, output_tokens=2, cache_read=5, cache_write=3)])
    agent = Agent(model=model, tools=[noop], callback_handler=None)
    assert not agent.event_loop_metrics.tool_metrics

    result = agent('hi')

    usage = result.metrics.accumulated_usage
    assert (usage['inputTokens'], usage['outputTokens'], usage['cacheReadInputTokens'], usage['cacheWriteInputTokens']) \
        == (11, 2, 5, 3)
    assert agent.event_loop_metrics.accumulated_usage == usage


def test_the_one_tool_probe_agent_records_the_call_count():
    model = ScriptedModel([tool_turn('noop', {}), text_turn('done')])
    agent = Agent(model=model, tools=[noop], callback_handler=None)

    agent('hi')

    assert agent.event_loop_metrics.tool_metrics['noop'].call_count == 1


def test_the_exceptions_the_classifier_reads_exist_with_the_attributes_it_uses():
    assert issubclass(exceptions.MaxTokensReachedException, Exception)
    assert issubclass(exceptions.ModelThrottledException, Exception)
    assert issubclass(exceptions.ContextWindowOverflowException, Exception)
    inner = RuntimeError('inner')
    assert exceptions.EventLoopException(inner).original_exception is inner
