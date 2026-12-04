# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Model ids are used as configured: stripped, validated for shape only, never replaced."""

import pytest

from agent import model_config
from agent.model_config import (MODEL_ID_MAX_CHARS, ModelConfigError, chat_model_id_from_env, normalize_model_id,
                                scan_model_id_from_env)

SHAPES = [
    'global.anthropic.claude-sonnet-4-6',
    'us.anthropic.claude-haiku-4-5-20251001-v1:0',
    'eu.amazon.nova-pro-v1:0',
    'anthropic.claude-opus-4-1-20250805-v1:0',
    'openai.gpt-oss-120b-1:0',
    'deepseek.v3.2',
    'qwen.qwen3-235b-a22b-2507-v1:0',
    'us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0',
    'some.model-that-does-not-exist',
]


@pytest.mark.parametrize('model_id', SHAPES)
def test_every_id_shape_is_returned_unchanged(model_id):
    assert normalize_model_id(model_id) == model_id


@pytest.mark.parametrize('raw, expected', [(' global.anthropic.claude-sonnet-4-6 ', 'global.anthropic.claude-sonnet-4-6'),
                                           ('\tdeepseek.v3.2\n', 'deepseek.v3.2')])
def test_surrounding_whitespace_is_stripped(raw, expected):
    assert normalize_model_id(raw) == expected


@pytest.mark.parametrize('raw', [None, '', '   ', '\n\t'])
def test_empty_or_missing_is_not_configured(raw):
    with pytest.raises(ModelConfigError) as caught:
        normalize_model_id(raw)
    assert caught.value.reason == 'not_configured'


@pytest.mark.parametrize('raw', [
    'two words', 'tab\tinside', 'new\nline', 'bell\x07', 'del\x7f', 'x' * (MODEL_ID_MAX_CHARS + 1), 123, ['a'],
])
def test_spaces_control_characters_and_oversize_ids_are_invalid(raw):
    with pytest.raises(ModelConfigError) as caught:
        normalize_model_id(raw)
    assert caught.value.reason == 'invalid_model_id'


def test_the_longest_accepted_id_is_2048_characters():
    assert normalize_model_id('a' * MODEL_ID_MAX_CHARS) == 'a' * MODEL_ID_MAX_CHARS
    assert MODEL_ID_MAX_CHARS == 2048


def test_nothing_else_is_rejected():
    # Whether Bedrock offers the model is Bedrock's answer to give: an ARN, a slash and unusual characters pass.
    for raw in ('arn:aws:bedrock:us-east-1::foundation-model/x', 'a/b', 'weird:id@1'):
        assert normalize_model_id(raw) == raw


def test_model_config_error_is_not_a_value_error():
    assert not issubclass(ModelConfigError, ValueError)
    assert ModelConfigError('not_configured').reason == 'not_configured'
    assert 'ModelId' in str(ModelConfigError('not_configured'))


def test_the_chat_model_comes_from_model_id_and_is_never_defaulted(monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    with pytest.raises(ModelConfigError) as caught:
        chat_model_id_from_env()
    assert caught.value.reason == 'not_configured'
    monkeypatch.setenv('MODEL_ID', ' eu.anthropic.claude-sonnet-4-6 ')
    assert chat_model_id_from_env() == 'eu.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('MODEL_ID', 'bad id')
    with pytest.raises(ModelConfigError) as caught:
        chat_model_id_from_env()
    assert caught.value.reason == 'invalid_model_id'


def test_the_scan_model_is_proactive_model_id_else_model_id(monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    with pytest.raises(ModelConfigError):
        scan_model_id_from_env()
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-4-6')
    assert scan_model_id_from_env() == 'global.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', '   ')
    assert scan_model_id_from_env() == 'global.anthropic.claude-sonnet-4-6'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', ' global.anthropic.claude-haiku-4-5-20251001-v1:0 ')
    assert scan_model_id_from_env() == 'global.anthropic.claude-haiku-4-5-20251001-v1:0'


def test_a_malformed_scan_model_is_an_error_not_a_silent_fall_back(monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-4-6')
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'two words')
    with pytest.raises(ModelConfigError) as caught:
        scan_model_id_from_env()
    assert caught.value.reason == 'invalid_model_id'


def test_the_scan_model_without_any_id_is_not_configured(monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    monkeypatch.setenv('PROACTIVE_MODEL_ID', '')
    with pytest.raises(ModelConfigError) as caught:
        scan_model_id_from_env()
    assert caught.value.reason == 'not_configured'


@pytest.mark.parametrize('name', [
    'DEFAULT_MODEL_ID', '_BASE_MODEL_IDS', 'GEOGRAPHY_PREFIXES', 'ALLOWED_MODEL_IDS', 'default_model_id',
    'validated_model_id', 'resolve_model_id', 'boto3'])
def test_the_allowlist_the_default_and_the_parameter_store_indirection_do_not_exist(name):
    assert not hasattr(model_config, name)


def test_no_built_in_model_id_is_left_in_the_code():
    import pathlib
    src = pathlib.Path(model_config.__file__).resolve().parents[1]
    offenders = []
    for path in src.rglob('*.py'):
        text = path.read_text()
        if 'MODEL_ID_PARAMETER' in text or '/quota-monitor/agent/model-id' in text:
            offenders.append(str(path.relative_to(src)))
    assert offenders == []


def test_guardrail_settings_are_empty_without_a_guardrail(monkeypatch):
    monkeypatch.delenv('BEDROCK_GUARDRAIL_ID', raising=False)
    assert model_config.guardrail_settings() == {}


def test_guardrail_settings_carry_the_published_version(monkeypatch):
    monkeypatch.setenv('BEDROCK_GUARDRAIL_ID', 'gr-1')
    monkeypatch.setenv('BEDROCK_GUARDRAIL_VERSION', '7')
    assert model_config.guardrail_settings() == {'guardrail_id': 'gr-1', 'guardrail_version': '7'}


@pytest.mark.parametrize('version', [None, '', 'DRAFT', 'draft'])
def test_a_guardrail_without_a_published_version_is_refused_not_defaulted_to_draft(monkeypatch, version):
    monkeypatch.setenv('BEDROCK_GUARDRAIL_ID', 'gr-1')
    if version is None:
        monkeypatch.delenv('BEDROCK_GUARDRAIL_VERSION', raising=False)
    else:
        monkeypatch.setenv('BEDROCK_GUARDRAIL_VERSION', version)
    with pytest.raises(model_config.GuardrailConfigError):
        model_config.guardrail_settings()
