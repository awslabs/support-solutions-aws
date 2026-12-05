# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import datetime, timedelta, timezone

import pytest
from botocore.stub import ANY

from src.plugins import UsageSample
from src.plugins.builtin.bedrock_usage import BedrockUsagePlugin, model_matches

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
SONNET = 'anthropic.claude-sonnet-4-20250514-v1:0'
SONNET_45 = 'anthropic.claude-sonnet-4-5-20250929-v1:0'
SONNET_XR = 'us.anthropic.claude-sonnet-4-20250514-v1:0'
HAIKU3 = 'anthropic.claude-3-haiku-20240307-v1:0'

TOKENS_QUOTA = {'QuotaName': 'On-demand model inference tokens per minute for Anthropic Claude Sonnet 4',
                'QuotaCode': 'L-AAA', 'Value': 200000.0}


def _plugin():
    return BedrockUsagePlugin({}, clock=lambda: 0.0, now=lambda: NOW)


def _list_metrics(stubber, model_ids):
    stubber.add_response('list_metrics', {'Metrics': [
        {'Namespace': 'AWS/Bedrock', 'MetricName': 'Invocations',
         'Dimensions': [{'Name': 'ModelId', 'Value': m}]} for m in model_ids]},
        {'Namespace': 'AWS/Bedrock', 'MetricName': 'Invocations'})


def _metric_data(stubber, results, **extra):
    stubber.add_response('get_metric_data', {'MetricDataResults': results, **extra},
                         {'MetricDataQueries': ANY, 'StartTime': NOW - timedelta(hours=1), 'EndTime': NOW})


def _at(minutes):
    return NOW - timedelta(minutes=minutes)


@pytest.mark.parametrize('name, supported', [
    ('On-demand model inference tokens per minute for Anthropic Claude Sonnet 4', True),
    ('Cross-region model inference requests per minute for Amazon Nova Pro', True),
    ('Model invocation max tokens per day', False),
    ('Batch inference jobs per model', False),
    ('', False),
])
def test_supports_only_per_minute_model_quotas(name, supported):
    assert _plugin().supports('bedrock', {'QuotaName': name}) is supported


def test_supports_nothing_outside_bedrock():
    assert not _plugin().supports('ec2', TOKENS_QUOTA)


@pytest.mark.parametrize('name_tokens, model_id, expected', [
    (['anthropic', 'claude', 'sonnet', '4'], SONNET, True),
    (['anthropic', 'claude', 'sonnet', '4'], SONNET_45, False),
    (['anthropic', 'claude', 'sonnet', '4', '5'], SONNET_45, True),
    (['claude', '3', 'sonnet'], 'anthropic.claude-3-5-sonnet-20240620-v1:0', False),
    (['claude', '3', '5', 'sonnet'], 'anthropic.claude-3-5-sonnet-20240620-v1:0', True),
    (['claude', '3', '5', 'sonnet'], 'anthropic.claude-3-5-sonnet-20241022-v2:0', False),
    (['claude', '3', '5', 'sonnet', 'v2'], 'anthropic.claude-3-5-sonnet-20241022-v2:0', True),
    (['amazon', 'nova', 'pro'], 'amazon.nova-pro-v1:0', True),
    (['amazon', 'nova', 'pro'], 'us.amazon.nova-pro-v1:0', True),
    (['amazon', 'nova', 'pro'], 'amazon.nova-premier-v1:0', False),
    ([], SONNET, False),
])
def test_model_matching(name_tokens, model_id, expected):
    assert model_matches(name_tokens, model_id) is expected


def test_tokens_peak_is_the_busiest_minute_of_summed_input_and_output(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [SONNET, SONNET_45, SONNET_XR, HAIKU3])
    _metric_data(cw, [{'Id': 'q0', 'Label': 'x', 'Timestamps': [_at(5), _at(4), _at(3)],
                       'Values': [1000.0, 52000.0, 8000.0], 'StatusCode': 'Complete'}])

    sample = _plugin().get_usage(factory, account_id='111122223333', region='us-east-1',
                                 service_code='bedrock', quota=TOKENS_QUOTA)

    assert sample == UsageSample(52000.0, 'tokens/minute', 60, 'bedrock_cloudwatch')
    assert factory.calls == [('cloudwatch', '111122223333', 'us-east-1')]
    cw.assert_no_pending_responses()


def test_token_query_fills_gaps_and_only_matched_model_is_queried(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [SONNET, SONNET_45, SONNET_XR])
    plugin = _plugin()
    captured = {}
    original = factory.clients['cloudwatch'].get_metric_data

    def spy(**kwargs):
        captured.update(kwargs)
        return original(**kwargs)

    factory.clients['cloudwatch'].get_metric_data = spy
    _metric_data(cw, [])
    plugin.get_usage(factory, account_id='', region='us-east-1', service_code='bedrock', quota=TOKENS_QUOTA)

    queries = {q['Id']: q for q in captured['MetricDataQueries']}
    assert set(queries) == {'i0', 'o0', 'q0'}
    assert queries['q0']['Expression'] == 'FILL(i0, 0) + FILL(o0, 0)'
    assert queries['i0']['MetricStat']['Metric']['Dimensions'] == [{'Name': 'ModelId', 'Value': SONNET}]
    assert queries['i0']['MetricStat']['Metric']['MetricName'] == 'InputTokenCount'
    assert queries['o0']['MetricStat']['Metric']['MetricName'] == 'OutputTokenCount'
    assert queries['i0']['MetricStat']['Period'] == 60 and queries['i0']['MetricStat']['Stat'] == 'Sum'


def test_requests_use_invocations_and_no_traffic_is_zero(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [HAIKU3])
    _metric_data(cw, [])
    quota = {'QuotaName': 'On-demand model inference requests per minute for Anthropic Claude 3 Haiku'}

    sample = _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock',
                                 quota=quota)

    assert sample == UsageSample(0.0, 'requests/minute', 60, 'bedrock_cloudwatch')


def test_cross_region_quota_reads_the_inference_profile_not_the_base_model(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [SONNET, SONNET_XR])
    captured = {}
    original = factory.clients['cloudwatch'].get_metric_data
    factory.clients['cloudwatch'].get_metric_data = lambda **kw: (captured.update(kw), original(**kw))[1]
    _metric_data(cw, [])
    quota = {'QuotaName': 'Cross-region model inference tokens per minute for Anthropic Claude Sonnet 4'}

    _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock', quota=quota)

    dims = [q['MetricStat']['Metric']['Dimensions'][0]['Value']
            for q in captured['MetricDataQueries'] if 'MetricStat' in q]
    assert dims == [SONNET_XR, SONNET_XR]


def test_usage_is_summed_across_models_that_share_a_quota(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, ['us.amazon.nova-pro-v1:0', 'eu.amazon.nova-pro-v1:0'])
    _metric_data(cw, [
        {'Id': 'q0', 'Timestamps': [_at(2), _at(1)], 'Values': [10.0, 5.0], 'StatusCode': 'Complete'},
        {'Id': 'q1', 'Timestamps': [_at(2), _at(1)], 'Values': [1.0, 30.0], 'StatusCode': 'Complete'},
    ])
    quota = {'QuotaName': 'Cross-region model inference requests per minute for Amazon Nova Pro'}

    sample = _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock',
                                 quota=quota)

    assert sample.value == 35.0


def test_paginated_metric_data_is_followed(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [SONNET])
    cw.add_response('get_metric_data', {'MetricDataResults': [
        {'Id': 'q0', 'Timestamps': [_at(2)], 'Values': [4.0], 'StatusCode': 'PartialData'}],
        'NextToken': 'tok'}, {'MetricDataQueries': ANY, 'StartTime': ANY, 'EndTime': ANY})
    cw.add_response('get_metric_data', {'MetricDataResults': [
        {'Id': 'q0', 'Timestamps': [_at(1)], 'Values': [9.0], 'StatusCode': 'Complete'}]},
        {'MetricDataQueries': ANY, 'StartTime': ANY, 'EndTime': ANY, 'NextToken': 'tok'})

    sample = _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock',
                                 quota=TOKENS_QUOTA)

    assert sample.value == 9.0


def test_unmatched_model_returns_none_without_fetching_data(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [HAIKU3])
    assert _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock',
                               quota=TOKENS_QUOTA) is None
    cw.assert_no_pending_responses()


def test_non_bedrock_or_unparseable_quota_returns_none(factory):
    plugin = _plugin()
    assert plugin.get_usage(factory, account_id='', region='r', service_code='ec2', quota=TOKENS_QUOTA) is None
    assert plugin.get_usage(factory, account_id='', region='r', service_code='bedrock',
                            quota={'QuotaName': 'Something else'}) is None
    assert factory.calls == []


def test_model_list_is_cached_per_account_and_region(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, [SONNET])
    _metric_data(cw, [])
    _metric_data(cw, [])
    plugin = _plugin()
    for _ in range(2):
        plugin.get_usage(factory, account_id='1', region='us-east-1', service_code='bedrock', quota=TOKENS_QUOTA)
    cw.assert_no_pending_responses()


def test_cloudwatch_errors_propagate_for_the_registry_to_contain(factory):
    cw = factory.add('cloudwatch')
    cw.add_client_error('list_metrics', service_error_code='AccessDenied', http_status_code=403)
    with pytest.raises(Exception, match='AccessDenied'):
        _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock',
                            quota=TOKENS_QUOTA)


def test_metadata_and_required_iam():
    plugin = _plugin()
    assert (plugin.id, plugin.kind) == ('bedrock_usage', 'usage_provider')
    [statement] = plugin.required_iam
    assert set(statement['Action']) == {'cloudwatch:GetMetricData', 'cloudwatch:ListMetrics'}
    assert plugin.healthcheck() is None


# ---------------------------------------------------------------- the model scope follows the capability rules

@pytest.mark.parametrize('model_id, scope', [
    ('anthropic.claude-sonnet-4-20250514-v1:0', 'regional'),
    ('us.anthropic.claude-sonnet-4-20250514-v1:0', 'geo'),
    ('eu.anthropic.claude-sonnet-4-20250514-v1:0', 'geo'),
    ('apac.anthropic.claude-sonnet-4-20250514-v1:0', 'geo'),
    ('jp.anthropic.claude-sonnet-4-6', 'geo'),
    ('au.anthropic.claude-sonnet-4-6', 'geo'),
    ('ca.anthropic.claude-sonnet-4-6', 'geo'),
    ('in.anthropic.claude-sonnet-4-6', 'geo'),
    ('us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0', 'geo'),
    ('global.anthropic.claude-sonnet-4-6', 'global'),
    ('deepseek.v3.2', 'regional'),
    ('qwen.qwen3-235b-a22b-2507-v1:0', 'regional'),
    ('openai.gpt-oss-120b-1:0', 'regional'),
])
def test_a_model_id_belongs_to_the_scope_of_its_profile_prefix(model_id, scope):
    from src.plugins.builtin.bedrock_usage import _model_scope
    assert _model_scope(model_id) == scope


@pytest.mark.parametrize('name_tokens, model_id, expected', [
    (['anthropic', 'claude', 'sonnet', '4', '6'], 'in.anthropic.claude-sonnet-4-6', True),
    (['anthropic', 'claude', 'sonnet', '4', '5'], 'us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0', True),
    (['anthropic', 'claude', 'sonnet', '4'], 'us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0', False),
    (['anthropic', 'claude', 'sonnet', '4', '6'], 'global.anthropic.claude-sonnet-4-6', True),
    (['deepseek', 'v3', '2'], 'deepseek.v3.2', True),
])
def test_model_matching_ignores_any_profile_prefix(name_tokens, model_id, expected):
    assert model_matches(name_tokens, model_id) is expected


def test_a_global_quota_reads_only_global_profiles_and_a_cross_region_quota_only_geographic_ones(factory):
    cw = factory.add('cloudwatch')
    _list_metrics(cw, ['global.anthropic.claude-sonnet-4-6', 'us-gov.anthropic.claude-sonnet-4-6',
                       'anthropic.claude-sonnet-4-6'])
    captured = {}
    original = factory.clients['cloudwatch'].get_metric_data
    factory.clients['cloudwatch'].get_metric_data = lambda **kw: (captured.update(kw), original(**kw))[1]
    _metric_data(cw, [])
    quota = {'QuotaName': 'Global cross-region model inference tokens per minute for Anthropic Claude Sonnet 4.6'}

    _plugin().get_usage(factory, account_id='', region='us-east-1', service_code='bedrock', quota=quota)

    dims = {q['MetricStat']['Metric']['Dimensions'][0]['Value'] for q in captured['MetricDataQueries'] if 'MetricStat' in q}
    assert dims == {'global.anthropic.claude-sonnet-4-6'}
