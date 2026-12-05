# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What Multi-Account Quota Agent asks of a model follows from its id alone; unknown ids get the conservative rules."""

import threading

import pytest
from botocore.exceptions import ClientError
from strands.types.exceptions import EventLoopException

from agent.model_capabilities import (DEGRADED, GEO_RE, OUTPUT_TOKEN_FLOOR, DegradeRegistry, ModelProfile,
                                      degradable_feature, model_kwargs, profile_for, routing_of)

CLAUDE_BARE = {
    '3.5': 'anthropic.claude-3-5-sonnet-20241022-v2:0',
    '3 haiku': 'anthropic.claude-3-haiku-20240307-v1:0',
    '4': 'anthropic.claude-sonnet-4-20250514-v1:0',
    '4.1': 'anthropic.claude-opus-4-1-20250805-v1:0',
    '4.5': 'anthropic.claude-haiku-4-5-20251001-v1:0',
    '4.6': 'anthropic.claude-sonnet-4-6',
}


@pytest.mark.parametrize('label', sorted(CLAUDE_BARE))
@pytest.mark.parametrize('prefix, kind, routing', [('', 'model', 'single_region'), ('us.', 'profile', 'geographic'),
                                                   ('eu.', 'profile', 'geographic'), ('apac.', 'profile', 'geographic'),
                                                   ('global.', 'profile', 'global')])
def test_claude_before_generation_5_is_plain_whatever_its_routing(label, prefix, kind, routing):
    model_id = prefix + CLAUDE_BARE[label]
    profile = profile_for(model_id)
    assert (profile.model_id, profile.kind, profile.routing) == (model_id, kind, routing)
    assert (profile.provider, profile.family) == ('anthropic', 'claude')
    assert profile.thinking_by_default is False
    assert (profile.prompt_cache, profile.temperature, profile.plain) == (True, True, True)


@pytest.mark.parametrize('model_id', [
    'anthropic.claude-sonnet-5', 'global.anthropic.claude-sonnet-5', 'us.anthropic.claude-opus-5-5',
    'anthropic.claude-haiku-5-5', 'eu.anthropic.claude-haiku-5-5-20260101-v1:0', 'anthropic.claude-fable-5',
])
def test_generation_5_claude_thinks_by_default_so_it_has_no_temperature_and_is_not_plain(model_id):
    profile = profile_for(model_id)
    assert profile.family == 'claude' and profile.thinking_by_default is True
    assert (profile.prompt_cache, profile.temperature, profile.plain) == (True, False, False)


def test_claude_generation_is_read_from_the_family_not_from_digits_anywhere_in_the_id():
    # the date and version suffixes hold digits too; claude-3-5-sonnet has a 5 that is not a generation
    assert profile_for('anthropic.claude-sonnet-4-20250514-v1:0').thinking_by_default is False
    assert profile_for('anthropic.claude-3-5-sonnet-20241022-v2:0').thinking_by_default is False
    assert profile_for('anthropic.claude-sonnet-4-5-20250929-v1:0').thinking_by_default is False
    assert profile_for('anthropic.claude-instant-v1').plain is True


@pytest.mark.parametrize('model_id, family, provider, kind, routing', [
    ('amazon.nova-pro-v1:0', 'nova', 'amazon', 'model', 'single_region'),
    ('us.amazon.nova-pro-v1:0', 'nova', 'amazon', 'profile', 'geographic'),
    ('global.amazon.nova-2-lite-v1:0', 'nova', 'amazon', 'profile', 'global'),
    ('meta.llama3-3-70b-instruct-v1:0', 'other', 'meta', 'model', 'single_region'),
    ('us.meta.llama3-3-70b-instruct-v1:0', 'other', 'meta', 'profile', 'geographic'),
    ('mistral.mistral-large-2407-v1:0', 'other', 'mistral', 'model', 'single_region'),
    ('openai.gpt-oss-120b-1:0', 'other', 'openai', 'model', 'single_region'),
    ('deepseek.v3.2', 'other', 'deepseek', 'model', 'single_region'),
    ('qwen.qwen3-235b-a22b-2507-v1:0', 'other', 'qwen', 'model', 'single_region'),
    ('us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0', 'claude', 'anthropic', 'profile', 'geographic'),
    ('us-gov.amazon.nova-pro-v1:0', 'nova', 'amazon', 'profile', 'geographic'),
    ('jp.anthropic.claude-sonnet-4-6', 'claude', 'anthropic', 'profile', 'geographic'),
    ('au.anthropic.claude-sonnet-4-6', 'claude', 'anthropic', 'profile', 'geographic'),
    ('in.anthropic.claude-sonnet-4-6', 'claude', 'anthropic', 'profile', 'geographic'),
])
def test_provider_family_kind_and_routing_come_from_the_id_shape(model_id, family, provider, kind, routing):
    profile = profile_for(model_id)
    assert (profile.family, profile.provider, profile.kind, profile.routing) == (family, provider, kind, routing)
    assert routing_of(model_id) == routing


@pytest.mark.parametrize('model_id', ['amazon.nova-pro-v1:0', 'eu.amazon.nova-lite-v1:0', 'meta.llama3-3-70b-instruct-v1:0',
                                      'mistral.mistral-large-2407-v1:0', 'openai.gpt-oss-120b-1:0', 'deepseek.v3.2',
                                      'qwen.qwen3-235b-a22b-2507-v1:0', 'brand.new-model-v9', 'weird'])
def test_everything_that_is_not_claude_is_treated_conservatively(model_id):
    profile = profile_for(model_id)
    assert (profile.prompt_cache, profile.temperature, profile.plain, profile.thinking_by_default) == (
        False, True, False, False)


def test_dots_are_never_counted_and_no_prefix_list_exists():
    assert GEO_RE.match('deepseek.v3.2') is None            # a provider, not a profile
    assert GEO_RE.match('qwen.qwen3-235b-a22b-2507-v1:0') is None
    assert GEO_RE.match('anthropic.claude-sonnet-4-6') is None
    assert GEO_RE.match('us.anthropic.claude-sonnet-4-6').group(1) == 'us'
    assert GEO_RE.match('us-gov.anthropic.claude-sonnet-4-5').group(1) == 'us-gov'
    assert GEO_RE.match('zz.anthropic.claude-sonnet-4-6') is not None     # a prefix nobody listed is still a prefix
    assert GEO_RE.match('us.') is None                                     # a lone prefix is not a profile
    assert routing_of('ap-south.mystery.model') == 'geographic'


def test_the_id_is_stripped_and_kept_as_configured():
    assert profile_for('  global.anthropic.claude-sonnet-4-6  ').model_id == 'global.anthropic.claude-sonnet-4-6'
    assert profile_for('').model_id == '' and profile_for('').kind == 'model'


# ---------------------------------------------------------------- model_kwargs

def kwargs_for(model_id, purpose='chat', base=1536, cache=True, disabled=frozenset()):
    return model_kwargs(profile_for(model_id), purpose=purpose, base_max_tokens=base, cache_enabled=cache,
                        disabled=frozenset(disabled))


def test_a_plain_claude_gets_temperature_the_base_budget_and_the_tool_cache_point():
    assert kwargs_for('global.anthropic.claude-sonnet-4-6') == {
        'model_id': 'global.anthropic.claude-sonnet-4-6', 'temperature': 0.1, 'max_tokens': 1536, 'cache_tools': 'default'}


def test_generation_5_claude_has_no_temperature_and_the_output_floor():
    chat = kwargs_for('global.anthropic.claude-sonnet-5')
    scan = kwargs_for('global.anthropic.claude-sonnet-5', purpose='scan', base=600, cache=False)
    assert 'temperature' not in chat and chat['max_tokens'] == 4096 == OUTPUT_TOKEN_FLOOR['chat']
    assert 'temperature' not in scan and scan['max_tokens'] == 2048 == OUTPUT_TOKEN_FLOOR['scan']
    assert chat['cache_tools'] == 'default' and 'cache_tools' not in scan


def test_a_base_budget_above_the_floor_is_kept():
    assert kwargs_for('anthropic.claude-opus-5-5', base=8000)['max_tokens'] == 8000
    assert kwargs_for('deepseek.v3.2', base=8000)['max_tokens'] == 8000


def test_other_families_get_temperature_the_floor_and_no_cache_point():
    for model_id in ('amazon.nova-pro-v1:0', 'meta.llama3-3-70b-instruct-v1:0', 'deepseek.v3.2'):
        chat = kwargs_for(model_id)
        assert chat == {'model_id': model_id, 'temperature': 0.1, 'max_tokens': 4096}
        assert kwargs_for(model_id, purpose='scan', base=600, cache=False)['max_tokens'] == 2048


def test_the_cache_point_needs_the_switch_the_family_and_no_degrade():
    assert 'cache_tools' not in kwargs_for('global.anthropic.claude-sonnet-4-6', cache=False)
    assert 'cache_tools' not in kwargs_for('global.anthropic.claude-sonnet-4-6', disabled={'cache'})
    assert 'cache_tools' in kwargs_for('global.anthropic.claude-sonnet-4-6', disabled={'temperature'})


def test_a_degraded_temperature_is_left_out():
    assert 'temperature' not in kwargs_for('amazon.nova-pro-v1:0', disabled={'temperature'})
    assert kwargs_for('global.anthropic.claude-sonnet-4-6', disabled={'temperature'})['model_id']


def test_no_additional_model_request_fields_are_ever_sent():
    for model_id in ('global.anthropic.claude-sonnet-5', 'amazon.nova-pro-v1:0', 'global.anthropic.claude-sonnet-4-6'):
        assert 'additional_request_fields' not in kwargs_for(model_id)
        assert set(kwargs_for(model_id)) <= {'model_id', 'temperature', 'max_tokens', 'cache_tools'}


# ---------------------------------------------------------------- degradable_feature

def validation(message, code='ValidationException'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, 'ConverseStream')


@pytest.mark.parametrize('message, feature', [
    ('This model does not support the temperature parameter', 'temperature'),
    ('`temperature` may only be set to 1 when thinking is enabled', 'temperature'),
    ('The model does not support the cachePoint block', 'cache'),
    ('Malformed input request: cache point is not supported', 'cache'),
    ('prompt caching is not enabled for this model, caching unavailable', 'cache'),
    ('something else entirely', None),
    ('', None),
])
def test_the_message_only_picks_the_feature(message, feature):
    assert degradable_feature(validation(message)) == feature
    assert degradable_feature(EventLoopException(validation(message))) == feature


def test_the_error_code_gates_the_degrade():
    assert degradable_feature(validation('temperature is not supported', code='AccessDeniedException')) is None
    assert degradable_feature(validation('temperature is not supported', code='ThrottlingException')) is None
    assert degradable_feature(validation('temperature is not supported', code='validationexception')) == 'temperature'
    assert degradable_feature(RuntimeError('temperature is not supported')) is None


def test_a_cause_chain_is_followed():
    try:
        try:
            raise validation('cachePoint rejected')
        except ClientError as caught:
            raise RuntimeError('wrapper') from caught
    except RuntimeError as outer:
        assert degradable_feature(outer) == 'cache'


# ---------------------------------------------------------------- DegradeRegistry

def test_a_feature_is_added_once_per_model():
    registry = DegradeRegistry()
    assert registry.add('m', 'cache') is True
    assert registry.add('m', 'cache') is False
    assert registry.add('m', 'temperature') is True
    assert registry.disabled('m') == frozenset({'cache', 'temperature'})


def test_the_registry_is_keyed_by_the_configured_model_id():
    registry = DegradeRegistry()
    registry.add('a', 'cache')
    assert registry.disabled('a') == frozenset({'cache'}) and registry.disabled('b') == frozenset()
    assert isinstance(registry.disabled('b'), frozenset)


def test_clear_forgets_everything():
    registry = DegradeRegistry()
    registry.add('a', 'cache')
    registry.clear()
    assert registry.disabled('a') == frozenset() and registry.add('a', 'cache') is True


def test_concurrent_adds_report_success_exactly_once():
    registry = DegradeRegistry()
    results = []

    def worker():
        results.append(registry.add('m', 'cache'))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1 and len(results) == 16


def test_the_module_singleton_is_a_registry():
    assert isinstance(DEGRADED, DegradeRegistry)


def test_model_profile_is_immutable():
    profile = profile_for('global.anthropic.claude-sonnet-4-6')
    assert isinstance(profile, ModelProfile)
    with pytest.raises(Exception):
        profile.family = 'other'
