# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""scan_live_quotas / get_quota_history / get_quota_details: pagination, caching, budget, plug-in usage."""

import json
import time
from types import SimpleNamespace

import pytest

import tools._metrics as metrics
from tools import live_quota_scanner as scanner
from tools import quota_details
from .fakes import HUB, client_error, hourly, metric_key, quota


def call(tool, **kwargs):
    return json.loads(tool(**kwargs))


def series_for(q, values):
    return {metric_key(q['UsageMetric']): hourly(values)}


@pytest.fixture
def ec2_hub(hub):
    factory, sq, cw = hub
    quotas = [quota('L-A', 'Running vCPUs', 100), quota('L-B', 'Elastic IPs', 5), quota('L-C', 'No metric', 50, metric=False),
              quota('L-D', 'Idle', 100), quota('L-E', 'Percent limit', '100%')]
    sq.quotas['ec2'] = quotas
    cw.series.update(series_for(quotas[0], [10, 50, 85]))
    cw.series.update(series_for(quotas[1], [1, 4, 5]))
    cw.series.update(series_for(quotas[3], [1, 2, 3]))
    cw.series.update(series_for(quotas[4], [20, 40, 60]))
    return factory, sq, cw


class TestRateQuotas:
    """A quota in calls per second must not be compared with the number of calls in a one-hour datapoint."""

    def test_hourly_call_counts_are_converted_to_calls_per_second(self, hub):
        _, sq, cw = hub
        rate = quota('L-R', 'DescribeLogGroups throttle limit in transactions per second', 10, service='logs')
        rate['UsageMetric'] = {**rate['UsageMetric'], 'MetricName': 'CallCount', 'MetricStatisticRecommendation': 'Sum'}
        rate['Period'] = {'PeriodValue': 1, 'PeriodUnit': 'SECOND'}
        sq.quotas['logs'] = [rate]
        cw.series.update(series_for(rate, [3600, 7200]))  # calls in the last two hours: 1 and 2 per second
        (row,) = call(scanner.scan_live_quotas, service_code='logs', threshold_pct=0)['quotas']
        assert (row['current_usage'], row['limit'], row['utilization_pct']) == (2.0, 10.0, 20.0)

    def test_a_level_quota_keeps_its_datapoint(self, ec2_hub):
        (row, *_) = call(scanner.scan_live_quotas, service_code='ec2', threshold_pct=80)['quotas']
        assert row['current_usage'] == 5.0 and row['utilization_pct'] == 100.0


class TestScan:
    def test_returns_quotas_at_or_above_threshold_sorted_with_status(self, ec2_hub):
        result = call(scanner.scan_live_quotas, service_code='ec2', threshold_pct=60)
        assert [(q['quota_code'], q['utilization_pct'], q['status']) for q in result['quotas']] == [
            ('L-B', 100.0, 'ERROR'), ('L-A', 85.0, 'WARN'), ('L-E', 60.0, 'WATCH')]
        assert result['account_id'] == HUB and result['region'] == 'us-east-1'
        assert result['quotas_inspected'] == 5 and result['complete'] is True and result['max_utilization_pct'] == 100.0

    def test_pages_through_every_page_of_list_service_quotas(self, ec2_hub):
        _, sq, _ = ec2_hub
        call(scanner.scan_live_quotas, service_code='ec2')
        assert sq.list_calls == ['ec2'] * 3  # 5 quotas, 2 per page

    def test_percent_string_limits_are_parsed_not_crashed_on(self, ec2_hub):
        quotas = {q['quota_code']: q for q in call(scanner.scan_live_quotas, service_code='ec2', threshold_pct=0)['quotas']}
        assert quotas['L-E']['limit'] == 100.0

    def test_batches_usage_into_one_get_metric_data_call(self, ec2_hub):
        _, _, cw = ec2_hub
        call(scanner.scan_live_quotas, service_code='ec2')
        assert len(cw.calls) == 1 and len(cw.calls[0]) == 4  # the quota without a usage metric is not queried

    def test_more_than_500_metrics_split_into_several_calls(self, hub):
        _, sq, cw = hub
        sq.page_size = 100
        sq.quotas['ec2'] = [quota(f'L-{i}', f'q{i}', 10) for i in range(1050)]
        call(scanner.scan_live_quotas, service_code='ec2')
        assert [len(c) for c in cw.calls] == [500, 500, 50]

    def test_unknown_usage_is_skipped_not_reported_as_zero(self, ec2_hub):
        _, _, cw = ec2_hub
        cw.series.clear()
        result = call(scanner.scan_live_quotas, service_code='ec2', threshold_pct=0)
        assert result['quotas'] == [] and result['complete'] is True

    def test_failing_service_is_reported_and_others_still_scanned(self, ec2_hub):
        _, sq, _ = ec2_hub
        sq.quotas['lambda'] = []
        sq.failing['dynamodb'] = client_error('AccessDeniedException', 'ListServiceQuotas', 'no')
        result = scanner.scan_quotas(services=['ec2', 'dynamodb', 'lambda'], threshold_pct=60)
        assert result['services_scanned'] == 2 and result['complete'] is False
        assert [e['service'] for e in result['errors']] == ['dynamodb']
        assert len(result['rows']) == 3

    def test_unregistered_account_returns_the_compact_access_error(self, ec2_hub):
        result = call(scanner.scan_live_quotas, service_code='ec2', account_id='999999999999')
        assert result['status'] == 'ACCOUNT_ACCESS_ERROR' and result['account_id'] == '999999999999'
        assert set(result) == {'status', 'account_id', 'reason'}

    def test_invalid_inputs_are_rejected_before_any_aws_call(self, ec2_hub):
        factory, _, _ = ec2_hub
        assert call(scanner.scan_live_quotas, service_code='ec2;x')['error'] == 'invalid_service_code'
        assert call(scanner.scan_live_quotas, threshold_pct=-5)['error'] == 'invalid_threshold'
        assert factory.calls == []

    def test_default_services_come_from_scan_services_env(self, ec2_hub, monkeypatch):
        monkeypatch.setenv('SCAN_SERVICES', 'ec2, lambda')
        assert scanner.default_services() == ['ec2', 'lambda']

    def test_default_services_fall_back_to_a_twenty_plus_list(self):
        assert len(scanner.default_services()) >= 20

    def test_result_list_is_capped(self, hub):
        _, sq, cw = hub
        sq.page_size = 100
        sq.quotas['ec2'] = [quota(f'L-{i}', f'q{i}', 10) for i in range(150)]
        for q in sq.quotas['ec2']:
            cw.series.update(series_for(q, [9]))
        result = call(scanner.scan_live_quotas, service_code='ec2')
        assert result['count'] == 150 and len(result['quotas']) == 100 and result['truncated'] is True


class TestTimeBudget:
    def test_default_scan_of_twenty_services_runs_in_parallel_within_budget(self, hub):
        _, sq, cw = hub
        services = scanner.default_services()
        assert len(services) >= 20
        for svc in services:
            sq.quotas[svc] = [quota('L-1', 'q', 100, service=svc)]
        sq.delay = 0.1
        started = time.monotonic()
        result = scanner.scan_quotas(services=services)
        elapsed = time.monotonic() - started
        assert result['services_scanned'] == len(services) and result['complete'] is True
        assert elapsed < 1.5 and elapsed < len(services) * 0.1  # serial would take 2+ seconds
        assert 1 < sq.max_active <= 8

    def test_budget_exhaustion_returns_partial_results_with_timeouts(self, hub):
        _, sq, _ = hub
        services = [f's{i}' for i in range(20)]
        for svc in services:
            sq.quotas[svc] = [quota('L-1', 'q', 100, service=svc)]
        sq.delay = 0.4
        started = time.monotonic()
        result = scanner.scan_quotas(services=services, budget_seconds=0.6)
        assert time.monotonic() - started < 2.0
        assert result['complete'] is False
        assert 0 < result['services_scanned'] < 20
        assert any(e['error_type'] == 'TimeoutError' for e in result['errors'])

    def test_budget_comes_from_the_environment(self, monkeypatch):
        monkeypatch.setenv('SCAN_BUDGET_SECONDS', '7')
        assert scanner.scan_budget_seconds() == 7.0
        monkeypatch.setenv('SCAN_BUDGET_SECONDS', 'soon')
        assert scanner.scan_budget_seconds() == 12.0


class TestQuotaListCache:
    def test_second_scan_reads_the_list_from_the_state_table(self, ec2_hub, state_table):
        _, sq, _ = ec2_hub
        first = call(scanner.scan_live_quotas, service_code='ec2')
        second = call(scanner.scan_live_quotas, service_code='ec2')
        assert len(sq.list_calls) == 3 and first['quota_list_cache_hits'] == 0 and second['quota_list_cache_hits'] == 1
        assert second['quotas'] == first['quotas']
        item = state_table.get_item(Key={'pk': f'QUOTAS#{HUB}#us-east-1#ec2', 'sk': 'LIST2'})['Item']
        assert scanner.QUOTA_LIST_TTL_SECONDS - 100 < int(item['ttl']) - time.time() <= scanner.QUOTA_LIST_TTL_SECONDS
        assert scanner.QUOTA_LIST_TTL_SECONDS == 14400  # longer than the 3-hourly fleet scan that keeps the lists warm

    def test_refresh_ignores_the_cached_list_and_replaces_it(self, ec2_hub, state_table):
        _, sq, _ = ec2_hub
        call(scanner.scan_live_quotas, service_code='ec2')
        listed_once = len(sq.list_calls)
        deadline = time.monotonic() + 30
        quotas, state = scanner.list_quotas(sq, 'self', 'us-east-1', 'ec2', deadline, refresh=True)
        assert state == 'miss' and len(sq.list_calls) > listed_once and len(quotas) == 5
        # the next interactive call reads the refreshed copy without listing again
        before = len(sq.list_calls)
        call(scanner.scan_live_quotas, service_code='ec2')
        assert len(sq.list_calls) == before

    def test_cache_is_keyed_by_account_and_region(self, ec2_hub, state_table):
        _, sq, _ = ec2_hub
        scanner.scan_quotas(services=['ec2'], region='us-east-1')
        scanner.scan_quotas(services=['ec2'], region='us-east-1')
        assert len(sq.list_calls) == 3
        scanner.scan_quotas(services=['ec2'], region='eu-west-1')
        assert len(sq.list_calls) == 6

    def test_expired_cache_entry_is_ignored(self, ec2_hub, state_table):
        _, sq, _ = ec2_hub
        scanner.scan_quotas(services=['ec2'])
        state_table.update_item(Key={'pk': f'QUOTAS#{HUB}#us-east-1#ec2', 'sk': 'LIST2'},
                                UpdateExpression='SET #t = :t', ExpressionAttributeNames={'#t': 'ttl'},
                                ExpressionAttributeValues={':t': 1})
        scanner.scan_quotas(services=['ec2'])
        assert len(sq.list_calls) == 6

    def test_cache_failure_degrades_to_live_listing(self, ec2_hub, monkeypatch):
        monkeypatch.setenv('STATE_TABLE', 'table-that-does-not-exist')  # no moto table: calls fail
        result = call(scanner.scan_live_quotas, service_code='ec2')
        assert result['complete'] is True and result['count'] == 3


class FakeProvider:
    name = 'fake_provider'

    def __init__(self, value=None, fail=False):
        self.value, self.fail, self.seen = value, fail, []

    def supports(self, service_code, quota):
        return quota['QuotaCode'] == 'L-A'

    def get_usage(self, factory, *, account_id, region, service_code, quota):
        self.seen.append((account_id, region, service_code, quota['QuotaCode']))
        if self.fail:
            raise RuntimeError('provider down')
        return None if self.value is None else SimpleNamespace(value=self.value, unit='Count', period_seconds=60,
                                                               source='fake')


class TestPluginUsageProviders:
    def test_provider_usage_wins_over_cloudwatch(self, ec2_hub):
        _, _, cw = ec2_hub
        provider = FakeProvider(value=95)
        metrics._providers = [provider]
        rows = {q['quota_code']: q for q in call(scanner.scan_live_quotas, service_code='ec2', threshold_pct=0)['quotas']}
        assert rows['L-A']['utilization_pct'] == 95.0 and rows['L-A']['usage_source'] == 'plugin:fake'
        assert rows['L-B']['usage_source'] == 'cloudwatch'
        assert provider.seen == [(HUB, 'us-east-1', 'ec2', 'L-A')]
        assert len(cw.calls[0]) == 3  # L-A was not queried in CloudWatch

    def test_provider_returning_none_falls_back_to_cloudwatch(self, ec2_hub):
        metrics._providers = [FakeProvider(value=None)]
        rows = {q['quota_code']: q for q in call(scanner.scan_live_quotas, service_code='ec2')['quotas']}
        assert rows['L-A']['usage_source'] == 'cloudwatch' and rows['L-A']['utilization_pct'] == 85.0

    def test_failing_provider_is_isolated(self, ec2_hub):
        metrics._providers = [FakeProvider(fail=True)]
        result = call(scanner.scan_live_quotas, service_code='ec2')
        assert result['complete'] is True and result['count'] == 3

    def test_providers_come_from_the_plugin_registry(self, monkeypatch):
        provider = FakeProvider(value=1)

        class PluginRegistry:
            @classmethod
            def shared(cls):
                return cls()

            def usage_providers(self):
                return [provider]

        monkeypatch.setattr(metrics, 'PluginRegistry', PluginRegistry)
        metrics.reset_usage_providers()
        assert metrics.usage_providers() == [provider]

    def test_a_broken_plugin_registry_never_breaks_a_scan(self, monkeypatch):
        monkeypatch.setattr(metrics, 'PluginRegistry',
                            type('PluginRegistry', (), {'shared': classmethod(lambda cls: 1 / 0)}))
        metrics.reset_usage_providers()
        assert metrics.usage_providers() == []


class TestHistory:
    def test_returns_ascending_points(self, ec2_hub):
        result = call(scanner.get_quota_history, service_code='ec2', quota_code='L-A', days=3)
        assert result['count'] == 3 and [p['value'] for p in result['data_points']] == [10.0, 50.0, 85.0]
        stamps = [p['timestamp'] for p in result['data_points']]
        assert stamps == sorted(stamps)

    def test_ninety_days_is_allowed_because_it_uses_get_metric_data(self, ec2_hub):
        assert call(scanner.get_quota_history, service_code='ec2', quota_code='L-A', days=90)['count'] == 3

    @pytest.mark.parametrize('days', [0, 91, -1])
    def test_days_out_of_range(self, ec2_hub, days):
        assert call(scanner.get_quota_history, service_code='ec2', quota_code='L-A', days=days)['error'] == 'invalid_days'

    def test_quota_without_usage_metric(self, ec2_hub):
        assert call(scanner.get_quota_history, service_code='ec2', quota_code='L-C')['error'] == 'no_usage_metric'

    def test_unknown_quota(self, ec2_hub):
        result = call(scanner.get_quota_history, service_code='ec2', quota_code='L-ZZZ')
        assert result['error'] == 'quota_lookup_failed' and result['data_points'] == []


class TestQuotaDetails:
    def test_limit_adjustable_and_live_usage(self, ec2_hub):
        result = call(quota_details.get_quota_details, service_code='ec2', quota_code='L-A')
        assert result['limit'] == 100 and result['adjustable'] is True and result['has_usage_metric'] is True
        assert result['latest_usage'] == {'current_usage': 85.0, 'utilization_pct': 85.0, 'status': 'WARN',
                                          'source': 'cloudwatch'}

    def test_lookup_failure_is_explicit(self, ec2_hub):
        result = call(quota_details.get_quota_details, service_code='ec2', quota_code='L-ZZZ')
        assert result['error'] == 'lookup_failed' and 'limit' not in result

    def test_usage_failure_keeps_the_limit(self, ec2_hub):
        _, _, cw = ec2_hub
        cw.fail = client_error('AccessDenied', 'GetMetricData')
        result = call(quota_details.get_quota_details, service_code='ec2', quota_code='L-A')
        assert result['limit'] == 100 and result['usage_lookup_error']['error_type'] == 'ClientError'
        assert 'latest_usage' not in result

    def test_account_the_caller_cannot_use(self, ec2_hub):
        result = call(quota_details.get_quota_details, service_code='ec2', quota_code='L-A', account_id='222222222222')
        assert result['status'] == 'ACCOUNT_ACCESS_ERROR'
