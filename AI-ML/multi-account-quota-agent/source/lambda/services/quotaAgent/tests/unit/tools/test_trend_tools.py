# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""analyze_usage_trend and predict_exhaustion (ported from the pre-factory tests, plus account behaviour)."""

import json

import pytest

from tools import analyze_trend, predict_exhaustion
from .fakes import HUB, FakeCloudWatch, FakeServiceQuotas, hourly, metric_key, quota, spoke


def trend(**kwargs):
    return json.loads(analyze_trend.analyze_usage_trend(**{'service_code': 'ec2', 'quota_code': 'L-A', **kwargs}))


def predict(**kwargs):
    return json.loads(predict_exhaustion.predict_exhaustion(**{'service_code': 'ec2', 'quota_code': 'L-A', **kwargs}))


def setup(factory, values, limit=1000, metric=True, account_id=HUB):
    q = quota('L-A', 'Running vCPUs', limit, metric=metric)
    factory.add_client('service-quotas', FakeServiceQuotas({'ec2': [q]}), account_id)
    series = {metric_key(q['UsageMetric']): hourly(values)} if metric else {}
    factory.add_client('cloudwatch', FakeCloudWatch(series), account_id)


class TestAnalyzeUsageTrend:
    def test_linear_growth_is_increasing_with_high_r_squared(self, factory):
        setup(factory, [100.0 + i * 5.0 for i in range(30)])
        result = trend()
        assert result['trend_direction'] == 'increasing' and result['r_squared'] > 0.95
        assert result['growth_rate_per_day'] == pytest.approx(120.0, rel=0.01)
        assert result['current_value'] == 245.0 and result['limit'] == 1000 and result['confidence'] == 'medium'

    def test_flat_series_is_stable(self, factory):
        setup(factory, [500.0] * 20)
        assert trend()['trend_direction'] == 'stable'

    def test_falling_series_is_decreasing(self, factory):
        setup(factory, [500.0 - i * 5 for i in range(30)])
        assert trend()['trend_direction'] == 'decreasing'

    def test_high_confidence_needs_48_points_and_a_good_fit(self, factory):
        setup(factory, [10.0 + i for i in range(60)])
        assert trend(days=3)['confidence'] == 'high'

    def test_no_usage_metric(self, factory):
        setup(factory, [], metric=False)
        assert trend()['error'] == 'no_usage_metric'

    def test_single_datapoint_is_insufficient(self, factory):
        setup(factory, [100.0])
        assert trend()['error'] == 'insufficient_data'

    def test_no_datapoints(self, factory):
        setup(factory, [])
        assert trend()['error'] == 'no_data'

    @pytest.mark.parametrize('days', [1, 91])
    def test_days_range(self, factory, days):
        setup(factory, [1.0, 2.0])
        assert trend(days=days)['error'] == 'invalid_days'

    def test_result_names_the_account_that_was_really_read(self, factory):
        factory.views['222222222222'] = spoke('222222222222', 'alpha')
        setup(factory, [10.0, 20.0, 30.0], account_id='222222222222')
        result = trend(account_id='222222222222')
        assert result['account_id'] == '222222222222' and result['account_alias'] == 'alpha'

    def test_unregistered_account_is_refused_not_answered_from_the_hub(self, factory):
        setup(factory, [10.0, 20.0, 30.0])
        result = trend(account_id='999999999999')
        assert result['status'] == 'ACCOUNT_ACCESS_ERROR' and 'r_squared' not in result


class TestPredictExhaustion:
    def test_increasing_trend_returns_full_prediction(self, factory):
        setup(factory, [100.0 + i * 5.0 for i in range(30)])
        result = predict()
        assert result['days_until_exhaustion'] == 6 and result['r_squared'] > 0.95
        assert result['days_until_exhaustion_p10'] < result['days_until_exhaustion'] < result['days_until_exhaustion_p90']
        assert result['recommendation'].startswith('CRITICAL') and 'to 1250' in result['recommendation']
        assert result['current_utilization_pct'] == 24.5 and result['predicted_exhaustion_date']

    def test_slow_growth_is_ok(self, factory):
        setup(factory, [100.0 + i * 0.05 for i in range(40)])
        assert predict()['recommendation'].startswith('OK')

    def test_stable_trend_returns_no_exhaustion(self, factory):
        setup(factory, [500.0] * 20)
        result = predict()
        assert result['days_until_exhaustion'] is None and result['days_until_exhaustion_p10'] is None
        assert 'stable or decreasing' in result['recommendation'].lower()

    def test_already_at_the_limit(self, factory):
        setup(factory, [900.0 + i * 5 for i in range(30)], limit=1000)
        result = predict()
        assert result['days_until_exhaustion'] is None and 'already at or above' in result['recommendation']

    def test_insufficient_data(self, factory):
        setup(factory, [100.0])
        assert predict()['error'] == 'insufficient_data'

    def test_no_usage_metric(self, factory):
        setup(factory, [], metric=False)
        assert predict()['error'] == 'no_usage_metric'

    def test_zero_limit_has_no_forecast(self, factory):
        setup(factory, [1.0, 2.0, 3.0], limit=0)
        assert predict()['error'] == 'no_quota_limit'

    def test_quota_lookup_failure(self, factory):
        factory.add_client('service-quotas', FakeServiceQuotas({}))
        factory.add_client('cloudwatch', FakeCloudWatch())
        assert predict()['error'] == 'quota_lookup_failed'

    def test_forbidden_account_returns_compact_error(self, factory):
        assert predict(account_id='999999999999')['status'] == 'ACCOUNT_ACCESS_ERROR'
