# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Rate quotas ("... throttle limit in transactions per second") publish call counts per datapoint, not a rate."""

import pytest

from usage_units import quota_period_seconds, usage_scale

RATE = {'Period': {'PeriodValue': 1, 'PeriodUnit': 'SECOND'}, 'UsageMetric': {'MetricStatisticRecommendation': 'Sum'}}


class TestQuotaPeriodSeconds:
    @pytest.mark.parametrize('period, seconds', [
        ({'PeriodValue': 1, 'PeriodUnit': 'SECOND'}, 1.0),
        ({'PeriodValue': 1, 'PeriodUnit': 'MINUTE'}, 60.0),
        ({'PeriodValue': 5, 'PeriodUnit': 'minute'}, 300.0),
        ({'PeriodValue': 1, 'PeriodUnit': 'HOUR'}, 3600.0),
        ({'PeriodValue': 1, 'PeriodUnit': 'DAY'}, 86400.0),
        ({'PeriodUnit': 'SECOND'}, 1.0),
    ])
    def test_units(self, period, seconds):
        assert quota_period_seconds(period) == seconds

    @pytest.mark.parametrize('period', [None, {}, 'x', {'PeriodValue': 1, 'PeriodUnit': 'FORTNIGHT'}, {'PeriodValue': 'a', 'PeriodUnit': 'SECOND'},
                                        {'PeriodValue': -1, 'PeriodUnit': 'SECOND'}])
    def test_not_a_rate(self, period):
        assert quota_period_seconds(period) is None


class TestUsageScale:
    def test_hourly_call_count_becomes_calls_per_second(self):
        assert usage_scale(RATE, 3600) == pytest.approx(1 / 3600)
        assert 7200 * usage_scale(RATE, 3600) == pytest.approx(2.0)

    def test_five_minute_datapoints(self):
        assert 600 * usage_scale(RATE, 300) == pytest.approx(2.0)

    def test_quota_per_minute(self):
        per_minute = {'Period': {'PeriodValue': 1, 'PeriodUnit': 'MINUTE'}, 'UsageMetric': {'MetricStatisticRecommendation': 'Sum'}}
        assert 7200 * usage_scale(per_minute, 3600) == pytest.approx(120.0)

    def test_levels_are_not_scaled(self):
        level = {'UsageMetric': {'MetricStatisticRecommendation': 'Maximum'}}
        assert usage_scale(level, 3600) == 1.0
        assert usage_scale({'Period': RATE['Period'], 'UsageMetric': {'MetricStatisticRecommendation': 'Maximum'}}, 3600) == 1.0
        assert usage_scale({'UsageMetric': {'MetricStatisticRecommendation': 'Sum'}}, 3600) == 1.0  # a Sum without a Period
        assert usage_scale({}, 3600) == 1.0
        assert usage_scale(RATE, 0) == 1.0
