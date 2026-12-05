# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import datetime, timezone

import pytest
from botocore.stub import ANY

from src.fleet import detect, predict
from src.fleet.detect import Candidate, severity_for
from src.plugins import UsageSample

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)


def _quota(code, value, name='Q', metric=None, dimensions=None):
    item = {'QuotaCode': code, 'QuotaName': name, 'Value': value}
    if metric:
        item['UsageMetric'] = {'MetricNamespace': 'AWS/Usage', 'MetricName': metric,
                               'MetricDimensions': dimensions if dimensions is not None else {'Service': 'EC2'},
                               'MetricStatisticRecommendation': 'Maximum'}
    return item


def _quotas_response(stubber, quotas, token=None, request_token=None):
    response = {'Quotas': quotas}
    if token:
        response['NextToken'] = token
    expected = {'ServiceCode': 'ec2', 'MaxResults': 100}
    if request_token:
        expected['NextToken'] = request_token
    stubber.add_response('list_service_quotas', response, expected)


def _metric_response(stubber, values_by_id, token=None):
    stubber.add_response('get_metric_data', {
        'MetricDataResults': [{'Id': i, 'Label': 'l', 'Timestamps': [NOW] * len(v), 'Values': v,
                               'StatusCode': 'Complete'} for i, v in values_by_id.items()]},
        {'MetricDataQueries': ANY, 'StartTime': ANY, 'EndTime': ANY, 'ScanBy': 'TimestampDescending'})


@pytest.mark.parametrize('utilization, expected', [
    (0, None), (79.99, None), (80.0, 'WARN'), (89.99, 'WARN'), (90.0, 'ERROR'), (150.0, 'ERROR')])
def test_severity_rules(utilization, expected):
    assert severity_for(utilization) == expected


def _scan(factory, providers=()):
    return detect.scan_service(factory, providers, client_account='', account_id='111122223333',
                               region='us-east-1', service_code='ec2', now=NOW)


def test_metric_quotas_are_scored_from_latest_datapoint_across_pages(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    _quotas_response(sq, [_quota('L-A', 100, 'A', 'm-a'), _quota('L-B', 100, 'B', 'm-b')], token='t')  # nosec B106 - dummy paging cursor in a test
    _quotas_response(sq, [_quota('L-C', 100, 'C', 'm-c'), _quota('L-D', 0, 'zero', 'm-d')], request_token='t')  # nosec B106 - dummy paging cursor in a test
    # q0..q2 map to A, B, C in order; D has a zero limit and is not queried.
    _metric_response(cw, {'q0': [92.0, 10.0], 'q1': [50.0], 'q2': [80.0]})

    scan = _scan(factory)

    assert scan.quotas_inspected == 3
    assert [(c.quota_code, c.severity, c.utilization) for c in scan.candidates] == [
        ('L-A', 'ERROR', 92.0), ('L-C', 'WARN', 80.0)]
    assert scan.candidates[0].source == 'service_quotas_usage_metric'
    sq.assert_no_pending_responses()
    cw.assert_no_pending_responses()


def test_metric_query_shape_converts_dimension_map_to_pairs(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    listed = [_quota('L-A', 10, 'A', 'm-a', {'Service': 'EC2', 'Type': 'Resource'})]
    _quotas_response(sq, listed)
    seen = {}
    original = factory.clients['cloudwatch'].get_metric_data
    factory.clients['cloudwatch'].get_metric_data = lambda **kw: (seen.update(kw), original(**kw))[1]
    _metric_response(cw, {})

    _scan(factory)

    dims = [q['MetricStat']['Metric']['Dimensions'] for q in seen['MetricDataQueries']]
    assert dims == [[{'Name': 'Service', 'Value': 'EC2'}, {'Name': 'Type', 'Value': 'Resource'}]]
    assert seen['MetricDataQueries'][0]['MetricStat']['Stat'] == 'Maximum'
    assert seen['MetricDataQueries'][0]['MetricStat']['Period'] == 300


def test_more_than_500_metric_quotas_use_several_calls(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    _quotas_response(sq, [_quota(f'L-{i}', 100, f'N{i}', f'm-{i}') for i in range(501)])
    _metric_response(cw, {f'q{i}': [85.0] for i in range(500)})
    _metric_response(cw, {'q0': [95.0]})

    scan = _scan(factory)

    assert len(scan.candidates) == 501
    assert {c.quota_code: c.severity for c in scan.candidates}['L-500'] == 'ERROR'
    cw.assert_no_pending_responses()


def test_a_rate_quota_is_scored_in_calls_per_second_not_calls_per_datapoint(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    rate = _quota('L-R', 10, 'DescribeLogGroups throttle limit in transactions per second', 'CallCount')
    rate['UsageMetric']['MetricStatisticRecommendation'] = 'Sum'
    rate['Period'] = {'PeriodValue': 1, 'PeriodUnit': 'SECOND'}
    _quotas_response(sq, [rate])
    _metric_response(cw, {'q0': [2700.0]})  # 2,700 calls in a five-minute datapoint: 9 calls per second of a limit of 10

    (candidate,) = _scan(factory).candidates

    assert (candidate.usage, candidate.utilization, candidate.severity) == (9.0, 90.0, 'ERROR')
    assert candidate.period == {'PeriodValue': 1, 'PeriodUnit': 'SECOND'}


def test_quotas_without_data_are_skipped_not_errors(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    _quotas_response(sq, [_quota('L-A', 100, 'A', 'm-a')])
    _metric_response(cw, {'q0': []})
    assert _scan(factory).candidates == []


class _Provider:
    def __init__(self, sample):
        self.sample, self.asked = sample, []

    def supports(self, service_code, quota):
        self.asked.append(quota['QuotaCode'])
        return True

    def get_usage(self, factory, *, account_id, region, service_code, quota):
        return self.sample


def test_provider_is_used_only_for_quotas_without_a_usage_metric(factory):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    _quotas_response(sq, [_quota('L-M', 100, 'metric', 'm'), _quota('L-P', 1000, 'no metric')])
    _metric_response(cw, {'q0': [10.0]})
    provider = _Provider(UsageSample(950.0, 'tokens/minute', 60, 'bedrock_cloudwatch'))

    scan = _scan(factory, [provider])

    assert provider.asked == ['L-P']
    [candidate] = scan.candidates
    assert (candidate.quota_code, candidate.utilization, candidate.unit, candidate.source) == (
        'L-P', 95.0, 'tokens/minute', 'bedrock_cloudwatch')
    assert candidate.usage_metric is None


def test_provider_without_data_yields_no_candidate(factory):
    sq = factory.add('service-quotas')
    _quotas_response(sq, [_quota('L-P', 1000)])
    assert _scan(factory, [_Provider(None)]).candidates == []


def test_no_cloudwatch_client_is_built_when_no_quota_has_a_metric(factory):
    sq = factory.add('service-quotas')
    _quotas_response(sq, [_quota('L-P', 1000)])
    _scan(factory)
    assert [c[0] for c in factory.calls] == ['service-quotas']


# ---------------------------------------------------------------- predict

def _rising(count=48, start=50.0, step=1.0):
    return [start + step * i for i in range(count)]


def test_days_to_limit_for_a_steady_climb():
    # +1 unit per hour = 24 per day; 100 - 97 remaining = 3 units -> 3/24 day
    assert predict.days_to_limit(_rising(48, 50.0, 1.0), 100.0) == round(3 / 24, 1)


def test_days_to_limit_further_out():
    values = _rising(72, 100.0, 0.5)               # last value 135.5, +12/day
    assert predict.days_to_limit(values, 500.0) == round((500 - 135.5) / 12, 1)


@pytest.mark.parametrize('values', [
    [10.0] * 48,                                    # flat
    list(reversed(_rising())),                      # falling
    _rising(10),                                    # too little data
    [0, 100] * 24,                                  # noise: poor fit
])
def test_days_to_limit_is_none_when_not_predictable(values):
    assert predict.days_to_limit(values, 1000.0) is None


def test_days_to_limit_zero_when_already_at_the_limit():
    assert predict.days_to_limit(_rising(48, 60.0, 1.0), 100.0) == 0.0


def _candidate(metric=True, limit=500.0):
    return Candidate('WARN', 'ec2', 'L-A', 'A', 85.0, limit, 85.0, 'count', 'service_quotas_usage_metric',
                     {'MetricNamespace': 'AWS/Usage', 'MetricName': 'm', 'MetricDimensions': {}} if metric else None)


def test_predict_days_reads_a_week_of_history_oldest_first(factory):
    cw = factory.add('cloudwatch')
    cw.add_response('get_metric_data', {'MetricDataResults': [
        {'Id': 'q0', 'Label': 'l', 'Timestamps': [NOW] * 72, 'Values': _rising(72, 100.0, 0.5),
         'StatusCode': 'Complete'}]},
        {'MetricDataQueries': ANY, 'StartTime': datetime(2026, 10, 2, 12, 0, tzinfo=timezone.utc),
         'EndTime': NOW, 'ScanBy': 'TimestampAscending'})
    assert predict.predict_days(factory.clients['cloudwatch'], _candidate(), NOW) == round((500 - 135.5) / 12, 1)


def test_predict_days_without_usage_metric_makes_no_call(factory):
    cw = factory.add('cloudwatch')
    assert predict.predict_days(factory.clients['cloudwatch'], _candidate(metric=False), NOW) is None
    cw.assert_no_pending_responses()


# ---------------------------------------------------------------- observed, measured and trackable

def _observe(factory, quotas, values, providers=(), observe_pct=60.0):
    sq, cw = factory.add('service-quotas'), factory.add('cloudwatch')
    _quotas_response(sq, quotas)
    _metric_response(cw, values)
    return detect.scan_service(factory, providers, client_account='', account_id='111122223333', region='us-east-1',
                               service_code='ec2', now=NOW, observe_pct=observe_pct)


def test_observed_keeps_every_measured_quota_at_or_above_the_observe_level_and_candidates_stay_warn_and_error(factory):
    quotas = [_quota(f'L-{c}', 100, c, f'm-{c}') for c in 'ABCDE']
    scan = _observe(factory, quotas, {'q0': [55.0], 'q1': [62.0], 'q2': [79.99], 'q3': [85.0], 'q4': [95.0]})

    assert [(c.quota_code, c.severity, c.utilization) for c in scan.observed] == [
        ('L-B', 'WATCH', 62.0), ('L-C', 'WATCH', 79.99), ('L-D', 'WARN', 85.0), ('L-E', 'ERROR', 95.0)]
    assert [(c.quota_code, c.severity) for c in scan.candidates] == [('L-D', 'WARN'), ('L-E', 'ERROR')]


def test_without_an_observe_level_nothing_is_observed_and_the_candidates_are_the_same(factory):
    quotas = [_quota('L-A', 100, 'A', 'm-a'), _quota('L-B', 100, 'B', 'm-b')]
    scan = _observe(factory, quotas, {'q0': [70.0], 'q1': [92.0]}, observe_pct=None)

    assert scan.observed == [] and [c.quota_code for c in scan.candidates] == ['L-B']
    assert (scan.quotas_measured, scan.quotas_with_usage_source, scan.metric_queries) == (2, 2, 2)


def test_a_metric_quota_without_a_datapoint_is_trackable_and_queried_but_not_measured(factory):
    quotas = [_quota('L-A', 100, 'A', 'm-a'), _quota('L-B', 100, 'B', 'm-b'), _quota('L-C', 100, 'C', 'm-c')]
    scan = _observe(factory, quotas, {'q0': [10.0], 'q1': [], 'q2': [70.0]})

    assert scan.quotas_inspected == 3 and scan.metric_queries == 3
    assert scan.quotas_with_usage_source == 3 and scan.quotas_measured == 2
    assert [c.quota_code for c in scan.observed] == ['L-C']


def test_a_supporting_provider_that_returns_nothing_is_trackable_but_not_measured(factory):
    quotas = [_quota('L-M', 100, 'metric', 'm'), _quota('L-P', 1000, 'plug-in quota'), _quota('L-N', 1000, 'no source')]

    class Picky(_Provider):
        def supports(self, service_code, quota):
            return quota['QuotaCode'] == 'L-P'

    provider = Picky(None)
    scan = _observe(factory, quotas, {'q0': [10.0]}, providers=[provider])

    assert scan.quotas_inspected == 3 and scan.metric_queries == 1
    assert scan.quotas_with_usage_source == 2          # L-M has a metric, L-P has a provider; L-N has neither
    assert scan.quotas_measured == 1                   # only L-M returned a value


def test_a_provider_sample_is_measured_and_observed_like_a_metric_value(factory):
    sq = factory.add('service-quotas')
    _quotas_response(sq, [_quota('L-P', 1000, 'tokens per minute')])
    provider = _Provider(UsageSample(650.0, 'tokens/minute', 60, 'bedrock_cloudwatch'))
    scan = detect.scan_service(factory, [provider], client_account='', account_id='111122223333', region='us-east-1',
                               service_code='ec2', now=NOW, observe_pct=60.0)

    assert (scan.quotas_with_usage_source, scan.quotas_measured, scan.metric_queries) == (1, 1, 0)
    [seen] = scan.observed
    assert (seen.quota_code, seen.severity, seen.utilization, seen.source) == ('L-P', 'WATCH', 65.0, 'bedrock_cloudwatch')
    assert scan.candidates == []


def test_only_the_first_supporting_provider_is_asked(factory):
    sq = factory.add('service-quotas')
    _quotas_response(sq, [_quota('L-P', 1000, 'q')])
    first, second = _Provider(UsageSample(100.0, 'x', 60, 'first')), _Provider(UsageSample(999.0, 'x', 60, 'second'))
    scan = detect.scan_service(factory, [first, second], client_account='', account_id='111122223333',
                               region='us-east-1', service_code='ec2', now=NOW)
    assert first.asked == ['L-P'] and second.asked == [] and scan.quotas_measured == 1


def test_a_service_whose_quotas_publish_no_usage_has_inspected_quotas_and_nothing_measured(factory):
    sq = factory.add('service-quotas')
    _quotas_response(sq, [_quota('L-A', 50, 'A'), _quota('L-B', 10, 'B')])
    scan = detect.scan_service(factory, [], client_account='', account_id='111122223333', region='us-east-1',
                               service_code='ec2', now=NOW, observe_pct=60.0)

    assert (scan.quotas_inspected, scan.quotas_with_usage_source, scan.quotas_measured, scan.metric_queries) == (2, 0, 0, 0)
    assert scan.observed == [] and scan.candidates == []


def test_the_adjustable_flag_travels_with_the_candidate(factory):
    quotas = [{**_quota('L-A', 100, 'A', 'm-a'), 'Adjustable': True}, {**_quota('L-B', 100, 'B', 'm-b'), 'Adjustable': False},
              _quota('L-C', 100, 'C', 'm-c')]
    scan = _observe(factory, quotas, {'q0': [90.0], 'q1': [91.0], 'q2': [92.0]})
    assert {c.quota_code: c.adjustable for c in scan.candidates} == {'L-A': True, 'L-B': False, 'L-C': False}
