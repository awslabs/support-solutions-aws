# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The model probe: one tiny tool-using call that proves the configured model works."""

import json

import pytest
from botocore.exceptions import ClientError

from agent import model_probe
from agent.model_capabilities import DEGRADED
from tests.fakes.audit import FakeAuditWriter
from tests.fakes.model import ScriptedModel, guardrail_turn, text_turn, tool_turn

SONNET = 'global.anthropic.claude-sonnet-4-6'
HAIKU = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'


class Script:
    """One script of outcomes (an exception to raise or a turn to replay) shared by every model the probe builds."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.models = []

    def factory(self, **kwargs):
        script = self

        class Model(ScriptedModel):
            async def stream(self, messages, tool_specs=None, system_prompt=None, **extra):
                self.calls.append({'tool_names': [t['name'] for t in (tool_specs or [])], 'messages': messages})
                outcome = script.outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                for event in outcome:
                    yield event

        model = Model()
        model.init_kwargs = kwargs
        script.models.append(model)
        return model


@pytest.fixture
def probe(monkeypatch):
    audit = FakeAuditWriter()
    monkeypatch.setattr(model_probe, '_audit_writer', lambda: audit)
    monkeypatch.setenv('AWS_REGION', 'eu-west-1')

    def use(outcomes):
        script = Script(outcomes)
        monkeypatch.setattr(model_probe, 'BedrockModel', script.factory)
        return script
    use.audit = audit
    return use


def good_probe():
    return [tool_turn('echo', {'text': 'ok'}, input_tokens=31), text_turn('done', input_tokens=44, output_tokens=3)]


def bedrock_error(code, message='x'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, 'ConverseStream')


def test_a_working_chat_model_reports_a_tool_call_and_its_tokens(probe):
    script = probe(good_probe())

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is True and result['model_id'] == SONNET and result['role'] == 'chat'
    assert result['region'] == 'eu-west-1' and result['tool_call'] is True and result['degraded'] == []
    assert result['input_tokens'] == 75 and result['output_tokens'] == 10
    assert isinstance(result['latency_ms'], int) and result['latency_ms'] >= 0
    assert set(result) == {'ok', 'model_id', 'role', 'region', 'tool_call', 'input_tokens', 'output_tokens',
                           'latency_ms', 'degraded'}
    assert script.models[0].calls[0]['tool_names'] == ['echo']


def test_the_probe_asks_for_one_echo_call_in_a_plain_sentence(probe):
    script = probe(good_probe())

    model_probe.run_probe('chat', None)

    first = script.models[0].calls[0]['messages']
    # The wording that passed the stack's own guardrail on a real deployment (live check, 2026-10-13).
    assert first[0]['content'][0]['text'] == 'Please check connectivity by calling the echo tool once with the word ok.'


def test_the_probe_text_avoids_the_phrases_that_the_prompt_attack_filter_blocked():
    """The first version, 'Call the echo tool with the text ok, then answer done.' with the system text 'Follow the
    instruction exactly', was blocked by the guardrail (PROMPT_ATTACK, high) on a real stack. Imperatives that command
    the model and role assignments read as an attack; a plain request does not."""
    blocked = ('follow the instruction', 'exactly', 'you are a', 'ignore', 'then answer')
    for text in (model_probe.PROBE_PROMPT, model_probe.PROBE_SYSTEM_PROMPT):
        assert not [phrase for phrase in blocked if phrase in text.lower()], text


def test_the_chat_probe_builds_the_model_like_the_chat_agent(probe):
    script = probe(good_probe())

    model_probe.run_probe('chat', None)

    assert script.models[0].init_kwargs == {
        'model_id': SONNET, 'temperature': 0.1, 'max_tokens': 1536, 'cache_tools': 'default', 'region_name': 'eu-west-1'}


def test_the_scan_probe_uses_the_scan_model_and_the_scan_budget_without_caching(probe, monkeypatch):
    monkeypatch.setenv('PROACTIVE_MODEL_ID', HAIKU)
    script = probe(good_probe())

    result = model_probe.run_probe('scan', None)

    assert result['ok'] and result['model_id'] == HAIKU and result['role'] == 'scan'
    assert script.models[0].init_kwargs == {
        'model_id': HAIKU, 'temperature': 0.1, 'max_tokens': 600, 'region_name': 'eu-west-1'}


def test_the_probe_uses_the_capability_rules_for_the_model(probe, monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-5')
    script = probe(good_probe())

    model_probe.run_probe('chat', None)

    kwargs = script.models[0].init_kwargs
    assert 'temperature' not in kwargs and kwargs['max_tokens'] == 4096


def test_a_success_is_audited_as_model_probe(probe):
    probe(good_probe())

    model_probe.run_probe('chat', None)

    recorded = probe.audit.last('model.probe')
    assert recorded['outcome'] == 'success' and recorded['resource'] == {'role': 'chat'}
    assert recorded['model'] == {'model_id': SONNET, 'input_tokens': 75, 'output_tokens': 10, 'cache_read_tokens': 0,
                                 'cache_write_tokens': 0}
    assert recorded['details'] == {'tool_call': True, 'degraded': [], 'reason': ''}
    assert isinstance(recorded['latency_ms'], int)


@pytest.mark.parametrize('code, reason, error', [
    ('AccessDeniedException', 'access_denied', 'model_config:access_denied'),
    ('ResourceNotFoundException', 'model_not_found', 'model_config:model_not_found'),
    ('ThrottlingException', 'throttled', 'model:throttled'),
    ('InternalServerException', 'temporarily_unavailable', 'model:temporarily_unavailable'),
])
def test_a_refused_model_reports_the_classified_reason(probe, code, reason, error):
    from strands.types.exceptions import EventLoopException
    probe([EventLoopException(bedrock_error(code))])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == reason and result['bedrock_error_code'] == code
    assert result['model_id'] == SONNET and set(result) == {'ok', 'reason', 'bedrock_error_code', 'message', 'model_id'}
    recorded = probe.audit.last('model.probe')
    assert recorded['outcome'] == 'error' and recorded['error'] == error
    assert recorded['details']['reason'] == reason and recorded['details']['tool_call'] is False


def test_the_failure_message_is_the_documented_text_for_the_reason(probe):
    probe([bedrock_error('AccessDeniedException')])

    result = model_probe.run_probe('chat', None)

    assert result['message'].startswith(f'Amazon Bedrock refused the call to {SONNET} in eu-west-1.')


def test_a_model_that_never_calls_the_tool_is_reported_as_not_usable(probe):
    probe([text_turn('done')])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == 'tool_use_unsupported'
    assert 'probably does not support tool use' in result['message']
    assert probe.audit.last('model.probe')['outcome'] == 'error'


def test_a_guardrail_that_blocks_the_check_is_reported_as_the_guardrail_not_as_the_model(probe):
    """Live: the stack's guardrail answered stop reason guardrail_intervened, the model was never asked, and the probe
    blamed the model (tool_use_unsupported)."""
    probe([guardrail_turn()])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == 'guardrail_blocked' and result['bedrock_error_code'] == ''
    assert result['model_id'] == SONNET and 'was not tested' in result['message']
    assert 'tool use' not in result['message']
    recorded = probe.audit.last('model.probe')
    assert recorded['outcome'] == 'error' and recorded['error'] == 'model:guardrail_blocked'
    assert recorded['details']['reason'] == 'guardrail_blocked' and recorded['details']['tool_call'] is False


def test_a_model_that_answers_without_the_tool_is_still_reported_as_not_usable_for_tool_use(probe):
    probe([text_turn('done')])

    assert model_probe.run_probe('chat', None)['reason'] == 'tool_use_unsupported'


def test_a_guardrail_that_only_blocks_the_final_answer_does_not_hide_a_working_tool_call(probe):
    probe([tool_turn('echo', {'text': 'ok'}), guardrail_turn()])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is True and result['tool_call'] is True


def test_an_unclassified_failure_is_reported_without_its_text(probe):
    probe([RuntimeError('secret internal detail')])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == 'unrecognized_error' and result['bedrock_error_code'] == ''
    assert 'secret' not in json.dumps(result)


def test_no_configured_model_calls_nothing(probe, monkeypatch):
    monkeypatch.delenv('MODEL_ID')
    script = probe([])

    result = model_probe.run_probe('chat', None)

    assert result == {'ok': False, 'reason': 'not_configured', 'bedrock_error_code': '',
                      'message': 'No model is configured. Set the ModelId stack parameter.', 'model_id': ''}
    assert script.models == []
    assert probe.audit.last('model.probe')['error'] == 'model_config:not_configured'


def test_a_malformed_scan_model_is_reported(probe, monkeypatch):
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'two words')
    script = probe([])

    result = model_probe.run_probe('scan', None)

    assert result['ok'] is False and result['reason'] == 'invalid_model_id' and script.models == []


def test_an_unknown_role_is_refused(probe):
    script = probe([])

    result = model_probe.run_probe('both', None)

    assert result['ok'] is False and result['reason'] == 'invalid_role' and script.models == []


def test_a_rejected_cache_point_is_dropped_once_and_the_probe_succeeds(probe, caplog):
    script = probe([bedrock_error('ValidationException', 'cachePoint is not supported'), *good_probe()])

    with caplog.at_level('WARNING'):
        result = model_probe.run_probe('chat', None)

    assert result['ok'] is True and result['degraded'] == ['cache']
    assert 'cache_tools' in script.models[0].init_kwargs and 'cache_tools' not in script.models[1].init_kwargs
    assert DEGRADED.disabled(SONNET) == frozenset({'cache'})
    assert probe.audit.last('model.probe')['details']['degraded'] == ['cache']
    assert f'model feature degraded: feature=cache model_id={SONNET}' in caplog.text


def test_both_features_can_be_dropped_but_never_more_than_twice(probe):
    script = probe([bedrock_error('ValidationException', 'cachePoint rejected'),
                    bedrock_error('ValidationException', 'temperature rejected'),
                    bedrock_error('ValidationException', 'cachePoint rejected again'), *good_probe()])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == 'model_rejected_request' and len(script.models) == 3


def test_no_degrade_retry_once_the_tool_ran(probe):
    script = probe([tool_turn('echo', {'text': 'ok'}), bedrock_error('ValidationException', 'cachePoint rejected')])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and len(script.models) == 1


def test_an_incomplete_guardrail_is_reported_not_raised(probe, monkeypatch):
    monkeypatch.setenv('BEDROCK_GUARDRAIL_ID', 'gr-1')
    monkeypatch.delenv('BEDROCK_GUARDRAIL_VERSION', raising=False)
    probe([])

    result = model_probe.run_probe('chat', None)

    assert result['ok'] is False and result['reason'] == 'guardrail_not_configured'


def test_the_response_never_carries_the_prompt_credentials_or_account_ids(probe, monkeypatch):
    monkeypatch.setenv('HUB_ACCOUNT_ID', '111122223333')
    probe(good_probe())

    text = json.dumps(model_probe.run_probe('chat', None))

    assert 'Call the echo tool' not in text and '111122223333' not in text and 'arn:' not in text


def test_an_audit_failure_never_changes_the_answer(probe, monkeypatch):
    probe(good_probe())

    def broken():
        raise RuntimeError('audit table gone')

    monkeypatch.setattr(model_probe, '_audit_writer', broken)

    assert model_probe.run_probe('chat', None)['ok'] is True


# ---------------------------------------------------------------- the direct-invoke entry point

class LambdaContext:
    aws_request_id = 'req-probe'


def test_handle_defaults_to_the_scan_model_and_runs_as_the_synthetic_actor(probe, monkeypatch):
    monkeypatch.setenv('PROACTIVE_MODEL_ID', HAIKU)
    probe(good_probe())

    result = model_probe.handle({'service_quota_agent_action': 'model_probe'}, LambdaContext())

    assert result['ok'] and result['role'] == 'scan' and result['model_id'] == HAIKU
    ctx = probe.audit.last('model.probe')['ctx']
    assert ctx.actor.sub == 'system:model-probe' and ctx.actor.username == 'model-probe'
    assert ctx.actor.groups == () and ctx.actor.email == '' and ctx.request_id == 'req-probe'


def test_handle_probes_the_chat_model_when_asked(probe):
    probe(good_probe())

    result = model_probe.handle({'service_quota_agent_action': 'model_probe', 'model': 'chat'}, LambdaContext())

    assert result['role'] == 'chat' and result['model_id'] == SONNET


def test_handle_survives_an_empty_event(probe):
    probe(good_probe())

    assert model_probe.handle({}, None)['role'] == 'scan'
