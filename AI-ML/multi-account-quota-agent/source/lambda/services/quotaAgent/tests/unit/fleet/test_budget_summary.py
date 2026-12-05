# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from types import SimpleNamespace

import boto3
import pytest
from botocore.stub import Stubber
from moto import mock_aws

from src.fleet import summary
from src.fleet.budget import DEFAULT_MAX_PER_DAY, ModelBudget, max_per_day
from src.fleet.summary import StrandsSummarizer, plain_summary, resolve_model_id

DAY1 = 1_790_000_000      # 2026-09-21
DAY2 = DAY1 + 86400


@pytest.fixture
def table():
    with mock_aws():
        client = boto3.client('dynamodb', region_name='us-east-1')
        client.create_table(TableName='state', BillingMode='PAY_PER_REQUEST',
                            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                                  {'AttributeName': 'sk', 'AttributeType': 'S'}],
                            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'},
                                       {'AttributeName': 'sk', 'KeyType': 'RANGE'}])
        yield client


def test_budget_allows_exactly_the_daily_maximum(table):
    budget = ModelBudget(table, 'state', 4, clock=lambda: DAY1)
    assert [budget.try_consume() for _ in range(6)] == [True, True, True, True, False, False]
    item = table.scan(TableName='state')['Items'][0]
    assert item['pk']['S'].startswith('FLEETSCAN#DAY#') and item['sk']['S'] == 'MODEL'
    assert item['count']['N'] == '4' and int(item['ttl']['N']) == DAY1 + 3 * 86400


def test_budget_resets_on_the_next_utc_day(table):
    now = [DAY1]
    budget = ModelBudget(table, 'state', 1, clock=lambda: now[0])
    assert budget.try_consume() and not budget.try_consume()
    now[0] = DAY2
    assert budget.try_consume()


def test_budget_zero_means_never_and_touches_nothing(table):
    assert ModelBudget(table, 'state', 0).try_consume() is False
    assert table.scan(TableName='state')['Items'] == []


def test_budget_fails_closed_on_unexpected_errors(caplog):
    client = boto3.client('dynamodb', region_name='us-east-1')
    stubber = Stubber(client)
    stubber.add_client_error('update_item', service_error_code='ProvisionedThroughputExceededException')
    stubber.activate()
    with caplog.at_level('ERROR'):
        assert ModelBudget(client, 'state', 4).try_consume() is False
    assert 'ProvisionedThroughputExceededException' in caplog.text


@pytest.mark.parametrize('raw, expected', [(None, DEFAULT_MAX_PER_DAY), ('', DEFAULT_MAX_PER_DAY),
                                           ('abc', DEFAULT_MAX_PER_DAY), ('-2', DEFAULT_MAX_PER_DAY),
                                           ('0', 0), ('7', 7)])
def test_max_per_day_env_parsing(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv('FLEET_SCAN_MODEL_MAX_PER_DAY', raising=False)
    else:
        monkeypatch.setenv('FLEET_SCAN_MODEL_MAX_PER_DAY', raw)
    assert max_per_day() == expected


# ---------------------------------------------------------------- summary

def test_plain_summary_names_the_most_urgent_finding(finding_factory):
    text = plain_summary([finding_factory(utilization=85.0), finding_factory(
        severity='ERROR', utilization=96.0, title='Lambda concurrency', account_id='999988887777')])
    assert text.startswith('2 quota finding(s) across 2 account(s), 1 at ERROR.')
    assert 'Lambda concurrency in us-east-1 (account 999988887777) at 96.0%' in text


class _FakeAgent:
    def __init__(self, text='  Sonnet 4 vCPU quota is nearly exhausted.  ', usage=None):
        self.text, self.usage, self.prompts = text, usage, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        metrics = SimpleNamespace(accumulated_usage=self.usage if self.usage is not None else
                                  {'inputTokens': 321, 'outputTokens': 45, 'cacheReadInputTokens': 7})
        return _Result(self.text, metrics)


class _Result:
    def __init__(self, text, metrics):
        self._text, self.metrics = text, metrics

    def __str__(self):
        return self._text


def test_summarizer_builds_a_fresh_agent_per_call_and_reads_usage(finding_factory):
    agents = []

    def make(model_id):
        agent = _FakeAgent()
        agents.append((model_id, agent))
        return agent

    summarizer = StrandsSummarizer('test-model', agent_factory=make)
    first = summarizer.summarize([finding_factory(utilization=82.0), finding_factory(severity='ERROR', utilization=97.0)])
    summarizer.summarize([finding_factory()])

    assert len(agents) == 2 and agents[0][1] is not agents[1][1] and agents[0][0] == 'test-model'
    assert first.text == 'Sonnet 4 vCPU quota is nearly exhausted.'
    assert (first.model_id, first.input_tokens, first.output_tokens, first.cache_read_tokens) == (
        'test-model', 321, 45, 7)
    prompt = agents[0][1].prompts[0]
    assert prompt.index('97.0% used') < prompt.index('82.0% used')   # most severe first


def test_summarizer_caps_the_findings_in_the_prompt(finding_factory):
    agent = _FakeAgent()
    findings = [finding_factory(quota_code=f'L-{i}') for i in range(40)]
    StrandsSummarizer('m', agent_factory=lambda _: agent).summarize(findings)
    assert agent.prompts[0].count('[WARN]') == 25 and '(and 15 lower-ranked findings)' in agent.prompts[0]


def test_summarizer_rejects_an_empty_answer(finding_factory):
    with pytest.raises(ValueError, match='no text'):
        StrandsSummarizer('m', agent_factory=lambda _: _FakeAgent(text='   ')).summarize([finding_factory()])


def test_summarizer_tolerates_missing_usage(finding_factory):
    agent = _FakeAgent(usage={})
    result = StrandsSummarizer('m', agent_factory=lambda _: agent).summarize([finding_factory()])
    assert (result.input_tokens, result.output_tokens) == (0, 0)


def test_default_agent_is_a_tool_free_strands_agent(monkeypatch):
    monkeypatch.delenv('BEDROCK_GUARDRAIL_ID', raising=False)
    agent = summary._new_agent('us.anthropic.claude-sonnet-4-6')
    assert agent.messages == []
    assert agent.tool_registry.get_all_tools_config() == {}
    assert agent.system_prompt == summary.SYSTEM_PROMPT
    assert agent.model.config['model_id'] == 'us.anthropic.claude-sonnet-4-6'
    assert agent.model.config['max_tokens'] == 600
    assert 'guardrail_id' not in agent.model.config


def test_default_agent_attaches_the_guardrail_when_configured(monkeypatch):
    monkeypatch.setenv('BEDROCK_GUARDRAIL_ID', 'gr-123')
    monkeypatch.setenv('BEDROCK_GUARDRAIL_VERSION', '3')
    config = summary._new_agent('m').model.config
    assert (config['guardrail_id'], config['guardrail_version']) == ('gr-123', '3')


def test_the_scan_model_is_the_proactive_override_as_configured(monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'global.anthropic.claude-sonnet-4-6')
    monkeypatch.setenv('PROACTIVE_MODEL_ID', ' us.anthropic.claude-haiku-4-5-20251001-v1:0 ')
    assert resolve_model_id() == 'us.anthropic.claude-haiku-4-5-20251001-v1:0'


def test_the_scan_model_falls_back_to_the_chat_model_id_and_never_reads_a_parameter_store(monkeypatch):
    monkeypatch.setenv('MODEL_ID', 'eu.anthropic.claude-sonnet-4-6')
    assert resolve_model_id() == 'eu.anthropic.claude-sonnet-4-6'
    # The scanner still passes its client factory; the argument is ignored and no client is ever asked for.
    assert resolve_model_id(lambda *_: pytest.fail('must not call SSM')) == 'eu.anthropic.claude-sonnet-4-6'
    assert not hasattr(summary, 'DEFAULT_MODEL_ID') and not hasattr(summary, 'DEFAULT_MODEL_PARAMETER')


def test_an_id_outside_any_list_is_used_as_configured(monkeypatch):
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'deepseek.v3.2')
    assert resolve_model_id() == 'deepseek.v3.2'


def test_no_scan_model_configured_is_an_error_not_a_default(monkeypatch):
    from agent.model_config import ModelConfigError
    monkeypatch.delenv('MODEL_ID')
    with pytest.raises(ModelConfigError) as caught:
        resolve_model_id()
    assert caught.value.reason == 'not_configured'
    monkeypatch.setenv('PROACTIVE_MODEL_ID', 'bad id')
    with pytest.raises(ModelConfigError) as caught:
        resolve_model_id()
    assert caught.value.reason == 'invalid_model_id'


# ---------------------------------------------------------------- model features and output budget

def test_the_scan_agent_uses_the_capability_rules_for_a_generation_5_model(monkeypatch):
    monkeypatch.delenv('BEDROCK_GUARDRAIL_ID', raising=False)
    config = summary._new_agent('global.anthropic.claude-sonnet-5').model.config
    assert 'temperature' not in config and config['max_tokens'] == 2048 and 'cache_tools' not in config


def test_the_scan_agent_for_another_family_gets_the_larger_output_budget(monkeypatch):
    monkeypatch.delenv('BEDROCK_GUARDRAIL_ID', raising=False)
    config = summary._new_agent('eu.amazon.nova-pro-v1:0').model.config
    assert config['temperature'] == 0.1 and config['max_tokens'] == 2048


def test_the_scan_agent_never_sends_a_feature_the_container_has_switched_off(monkeypatch):
    from agent.model_capabilities import DEGRADED
    DEGRADED.clear()
    try:
        DEGRADED.add('eu.amazon.nova-pro-v1:0', 'temperature')
        assert 'temperature' not in summary._new_agent('eu.amazon.nova-pro-v1:0').model.config
    finally:
        DEGRADED.clear()


def _validation_error(message):
    from botocore.exceptions import ClientError
    return ClientError({'Error': {'Code': 'ValidationException', 'Message': message}}, 'Converse')


class _FailingThenOk:
    def __init__(self, failures):
        self.failures = list(failures)
        self.built = 0

    def factory(self, model_id):
        self.built += 1
        failure = self.failures.pop(0) if self.failures else None
        if failure is None:
            return _FakeAgent()

        def failing(prompt):
            raise failure
        return failing


def test_the_summary_retries_once_without_a_rejected_feature(finding_factory, caplog):
    from agent.model_capabilities import DEGRADED
    DEGRADED.clear()
    try:
        script = _FailingThenOk([_validation_error('The model does not support the temperature parameter')])
        with caplog.at_level('WARNING'):
            result = StrandsSummarizer('m-x', agent_factory=script.factory).summarize([finding_factory()])
        assert result.text and script.built == 2
        assert DEGRADED.disabled('m-x') == frozenset({'temperature'})
        assert 'model feature degraded: feature=temperature model_id=m-x error_code=ValidationException' in caplog.text
    finally:
        DEGRADED.clear()


def test_the_summary_retries_only_once_and_only_for_a_degradable_feature(finding_factory):
    from agent.model_capabilities import DEGRADED
    DEGRADED.clear()
    try:
        twice = _FailingThenOk([_validation_error('temperature is not supported'), _validation_error('temperature again')])
        with pytest.raises(Exception, match='temperature again'):
            StrandsSummarizer('m-y', agent_factory=twice.factory).summarize([finding_factory()])
        assert twice.built == 2
        other = _FailingThenOk([_validation_error('some other problem')])
        with pytest.raises(Exception, match='some other problem'):
            StrandsSummarizer('m-z', agent_factory=other.factory).summarize([finding_factory()])
        assert other.built == 1
    finally:
        DEGRADED.clear()


def test_an_empty_answer_names_the_output_budget(finding_factory):
    with pytest.raises(ValueError, match='output token budget may be too small for a reasoning model'):
        StrandsSummarizer('m', agent_factory=lambda _: _FakeAgent(text='')).summarize([finding_factory()])


# ---------------------------------------------------------------- refund

def _count(table, day=DAY1):
    import datetime
    key = datetime.datetime.fromtimestamp(day, tz=datetime.timezone.utc).strftime('%Y%m%d')
    item = table.get_item(TableName='state', Key={'pk': {'S': f'FLEETSCAN#DAY#{key}'}, 'sk': {'S': 'MODEL'}}).get('Item')
    return int(item['count']['N']) if item else None


def test_a_refund_gives_back_the_reserved_call(table):
    budget = ModelBudget(table, 'state', 2, clock=lambda: DAY1)
    assert budget.try_consume() and budget.try_consume() and not budget.try_consume()
    budget.refund()
    assert _count(table) == 1
    assert budget.try_consume() and _count(table) == 2


def test_a_refund_never_goes_below_zero_and_never_raises(table):
    budget = ModelBudget(table, 'state', 2, clock=lambda: DAY1)
    budget.refund()                       # nothing was ever written: the condition fails quietly
    assert _count(table) is None
    assert budget.try_consume()
    budget.refund()
    budget.refund()
    assert _count(table) == 0


def test_a_refund_returns_the_call_to_the_day_it_was_taken(table):
    now = [DAY1]
    budget = ModelBudget(table, 'state', 2, clock=lambda: now[0])
    assert budget.try_consume()
    now[0] = DAY2                         # the scan crossed midnight before the model failed
    budget.refund()
    assert _count(table, DAY1) == 0


def test_a_refund_that_cannot_reach_the_table_is_logged_and_swallowed(caplog):
    client = boto3.client('dynamodb', region_name='us-east-1')
    stubber = Stubber(client)
    stubber.add_client_error('update_item', service_error_code='ProvisionedThroughputExceededException')
    stubber.activate()
    with caplog.at_level('ERROR'):
        ModelBudget(client, 'state', 4).refund()
    assert 'ProvisionedThroughputExceededException' in caplog.text


def test_a_refund_uses_the_documented_conditional_decrement():
    calls = []

    class Recorder:
        def update_item(self, **kwargs):
            calls.append(kwargs)

    ModelBudget(Recorder(), 'state', 4, clock=lambda: DAY1).refund()
    [call] = calls
    assert call['UpdateExpression'] == 'ADD #count :minus_one'
    assert call['ConditionExpression'] == 'attribute_exists(#count) AND #count > :zero'
    assert call['ExpressionAttributeValues'] == {':minus_one': {'N': '-1'}, ':zero': {'N': '0'}}


# ---------------------------------------------------------------- model_error of a failed summary call

def test_a_failed_summary_call_is_reduced_to_a_reason_and_a_code():
    from botocore.exceptions import ClientError
    from strands.types.exceptions import EventLoopException
    from src.fleet.summary import scan_model_error
    denied = EventLoopException(ClientError({'Error': {'Code': 'AccessDeniedException', 'Message': 'secret text'}},
                                            'ConverseStream'))

    assert scan_model_error(denied) == {'reason': 'access_denied', 'bedrock_error_code': 'AccessDeniedException'}
    assert scan_model_error(ClientError({'Error': {'Code': 'ThrottlingException', 'Message': 'x'}}, 'Converse')) \
        == {'reason': 'throttled', 'bedrock_error_code': 'ThrottlingException'}


def test_an_unusable_scan_model_id_and_unclassified_failures():
    from agent.model_config import ModelConfigError
    from src.fleet.summary import scan_model_error
    assert scan_model_error(ModelConfigError('not_configured')) == {'reason': 'not_configured', 'bedrock_error_code': ''}
    assert scan_model_error(RuntimeError('boom')) is None
    assert scan_model_error(ValueError('model returned no text')) is None
