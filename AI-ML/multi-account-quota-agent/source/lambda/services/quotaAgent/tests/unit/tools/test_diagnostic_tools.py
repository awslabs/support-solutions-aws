# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""correlate_events, analyze_throttle_events, quota_health_summary, multi_region_rollup, estimate_cost_impact."""

import json
from datetime import datetime, timezone

import pytest

from tools import correlate_events, cost_impact, health_summary, multi_region_rollup, throttle_events
from .fakes import HUB, FakeCloudWatch, FakeServiceQuotas, client_error, hourly, metric_key, quota, spoke


def load(raw):
    return json.loads(raw)


def cloudtrail_event(name, user, arn='arn:aws:sts::1:assumed-role/dev/alice'):
    return {'EventName': name, 'Username': user, 'EventTime': datetime(2026, 10, 9, 5, 0, tzinfo=timezone.utc),
            'AwsRegion': 'us-east-1', 'CloudTrailEvent': json.dumps({'userIdentity': {'type': 'AssumedRole', 'arn': arn}})}


class FakeCloudTrail:
    def __init__(self, events=None, fail=None):
        self.events, self.fail, self.queries = events or {}, fail, []

    def get_paginator(self, name):
        outer = self

        class Paginator:
            def paginate(self, LookupAttributes, **kwargs):
                name_ = LookupAttributes[0]['AttributeValue']
                outer.queries.append((name_, kwargs['StartTime'], kwargs['EndTime']))
                if outer.fail:
                    raise outer.fail
                yield {'Events': outer.events.get(name_, [])}
        return Paginator()


class TestCorrelateEvents:
    def run(self, **kwargs):
        return load(correlate_events.correlate_events(service_code='ec2', quota_code='L-1216C47A', **kwargs))

    def test_summarizes_principals_and_automation(self, factory):
        factory.add_client('cloudtrail', FakeCloudTrail({
            'RunInstances': [cloudtrail_event('RunInstances', 'alice')] * 3
            + [cloudtrail_event('RunInstances', 'ci', 'arn:aws:sts::1:assumed-role/codebuild-role/x')]}))
        result = self.run()
        assert result['total_events'] == 4 and result['automation_count'] == 1
        assert result['top_principals'][0] == {'principal': 'alice', 'count': 3}
        assert 'Likely root cause: alice' in result['analysis_summary'] and result['account_id'] == HUB

    def test_naive_timestamps_are_treated_as_utc(self, factory):
        trail = FakeCloudTrail()
        factory.add_client('cloudtrail', trail)
        result = self.run(start_time='2026-10-09T01:00:00', end_time='2026-10-09T05:00:00')
        assert 'error' not in result and trail.queries[0][1].tzinfo is not None

    def test_window_rules(self, factory):
        factory.add_client('cloudtrail', FakeCloudTrail())
        assert self.run(start_time='2026-10-09T05:00:00Z', end_time='2026-10-09T01:00:00Z')['error'] == 'invalid_window'
        assert self.run(start_time='2026-09-01T00:00:00Z', end_time='2026-10-09T00:00:00Z')['error'] == 'max_window_exceeded'

    def test_every_lookup_failing_is_an_error_not_an_empty_result(self, factory):
        factory.add_client('cloudtrail', FakeCloudTrail(fail=client_error('AccessDeniedException', 'LookupEvents')))
        result = self.run()
        assert result['error'] == 'cloudtrail_lookup_failed' and result['data_state'] == 'ERROR'

    @pytest.mark.parametrize('service_code, quota_code, events', [
        ('ec2', 'L-0263D0A3', ['AllocateAddress']),     # EC2-VPC Elastic IPs
        ('vpc', 'L-FE5A380F', ['CreateNatGateway']),    # NAT gateways per Availability Zone
    ])
    def test_corrected_quota_codes_look_up_their_events(self, factory, service_code, quota_code, events):
        trail = FakeCloudTrail()
        factory.add_client('cloudtrail', trail)
        result = load(correlate_events.correlate_events(service_code=service_code, quota_code=quota_code))
        assert 'error' not in result and [q[0] for q in trail.queries] == events

    def test_x_instances_quota_is_not_read_as_elastic_ips(self, factory):
        # L-7295265B is Running On-Demand X instances, so it falls back to the ec2 service events.
        trail = FakeCloudTrail()
        factory.add_client('cloudtrail', trail)
        load(correlate_events.correlate_events(service_code='ec2', quota_code='L-7295265B'))
        assert [q[0] for q in trail.queries] == correlate_events._SERVICE_EVENT_MAP['ec2']

    def test_unmapped_quota_says_so(self, factory):
        result = load(correlate_events.correlate_events(service_code='glue', quota_code='L-X'))
        assert result['data_state'] == 'EMPTY' and 'No event mapping' in result['analysis_summary']

    def test_spoke_region_must_be_enabled(self, factory):
        factory.views['222222222222'] = spoke('222222222222', 'alpha')
        result = self.run(account_id='222222222222', region='eu-west-1')
        assert result['status'] == 'ACCOUNT_ACCESS_ERROR'


class FakeLogs:
    def __init__(self, groups=('/aws/lambda/a',), results=None, deny_on=None):
        self.groups, self.results, self.deny_on = list(groups), results or [], deny_on
        self.started = []

    def _deny(self, op):
        if self.deny_on == op:
            raise client_error('AccessDeniedException', op, 'not allowed')

    def get_paginator(self, name):
        outer = self

        class Paginator:
            def paginate(self, **kwargs):
                outer._deny('DescribeLogGroups')
                yield {'logGroups': [{'logGroupName': g} for g in outer.groups]}
        return Paginator()

    def start_query(self, **kwargs):
        self._deny('StartQuery')
        self.started.append(kwargs)
        return {'queryId': 'q1'}

    def get_query_results(self, queryId):
        return {'status': 'Complete', 'results': self.results}

    def stop_query(self, queryId):
        pass


def log_row(message, log='/aws/lambda/a'):
    return [{'field': '@timestamp', 'value': 't'}, {'field': '@log', 'value': log}, {'field': '@message', 'value': message}]


class TestThrottleEvents:
    def run(self, **kwargs):
        return load(throttle_events.analyze_throttle_events(**kwargs))

    def test_groups_errors_and_maps_to_quota_families(self, factory):
        factory.add_client('logs', FakeLogs(results=[log_row('ThrottlingException: rate'), log_row('ThrottlingException: x'),
                                                     log_row('ProvisionedThroughputExceededException on table')]))
        result = self.run()
        assert result['total_throttle_events'] == 3 and result['error_groups'][0]['error_type'] == 'ThrottlingException'
        assert result['error_groups'][0]['count'] == 2 and 'DynamoDB' in result['error_groups'][1]['likely_quota']
        assert result['data_state'] == 'FRESH' and result['incomplete_queries'] == 0

    @pytest.mark.parametrize('denied_op', ['DescribeLogGroups', 'StartQuery'])
    def test_access_denied_degrades_with_a_clear_message(self, factory, denied_op):
        factory.add_client('logs', FakeLogs(deny_on=denied_op))
        result = self.run()
        assert result['status'] == 'UNAVAILABLE' and result['data_state'] == 'UNAVAILABLE'
        assert 'logs:StartQuery' in result['reason'] and 'AccessDeniedException' in result['reason']

    def test_denied_with_explicit_groups_also_degrades(self, factory):
        factory.add_client('logs', FakeLogs(deny_on='StartQuery'))
        assert self.run(log_group_names=['/aws/lambda/x'])['status'] == 'UNAVAILABLE'

    def test_no_log_groups(self, factory):
        factory.add_client('logs', FakeLogs(groups=()))
        assert self.run()['error'] == 'no_log_groups'

    def test_more_than_fifty_groups_are_chunked(self, factory):
        logs = FakeLogs()
        factory.add_client('logs', logs)
        names = [f'/aws/lambda/f{i}' for i in range(120)]
        result = self.run(log_group_names=names)
        assert [len(q['logGroupNames']) for q in logs.started] == [50, 50, 20] and result['log_groups_scanned'] == 120

    def test_only_lambda_log_groups_can_be_named(self, factory):
        logs = FakeLogs()
        factory.add_client('logs', logs)
        result = self.run(log_group_names=['/aws/apigw/quota-agent-multi-account-quota-agent'])
        assert result['error'] == 'invalid_log_group' and logs.started == []

    def test_multi_account_quota_agent_own_log_groups_are_refused(self, factory, monkeypatch):
        monkeypatch.setenv('AWS_LAMBDA_FUNCTION_NAME', 'quota-agent')
        monkeypatch.setenv('OWN_LOG_GROUPS', '/aws/lambda/multi-account-quota-agent-scanner')
        logs = FakeLogs()
        factory.add_client('logs', logs)
        for own in ('/aws/lambda/quota-agent', '/aws/lambda/multi-account-quota-agent-scanner'):
            assert self.run(log_group_names=['/aws/lambda/other', own])['error'] == 'log_group_not_allowed'
        assert logs.started == []

    def test_discovery_leaves_out_multi_account_quota_agent_own_log_groups(self, factory, monkeypatch):
        monkeypatch.setenv('OWN_LOG_GROUPS', '/aws/lambda/multi-account-quota-agent-scanner')
        logs = FakeLogs(groups=('/aws/lambda/a', '/aws/lambda/multi-account-quota-agent-scanner'))
        factory.add_client('logs', logs)
        self.run()
        assert logs.started[0]['logGroupNames'] == ['/aws/lambda/a']

    @pytest.mark.parametrize('kwargs,error', [({'hours': 0}, 'invalid_hours'), ({'hours': 169}, 'invalid_hours'),
                                              ({'limit': 0}, 'invalid_limit'),
                                              ({'log_group_names': ['bad name!']}, 'invalid_log_group')])
    def test_validation(self, factory, kwargs, error):
        assert self.run(**kwargs)['error'] == error

    def test_other_client_errors_are_reported_not_hidden(self, factory):
        class Broken(FakeLogs):
            def start_query(self, **kwargs):
                raise client_error('ThrottlingException', 'StartQuery')
        factory.add_client('logs', Broken())
        assert self.run()['error'] == 'log_query_failed'


class TestHealthSummary:
    def setup_quotas(self, hub):
        factory, sq, cw = hub
        hot, grow, idle = (quota('L-HOT', 'Hot', 100), quota('L-GROW', 'Growing', 1000), quota('L-IDLE', 'Idle', 100))
        sq.quotas['ec2'] = [hot, grow, idle]
        sq.pending = [{'ServiceCode': 'ec2', 'QuotaName': 'Hot', 'DesiredValue': 200, 'Status': 'PENDING',
                       'Created': datetime(2026, 10, 8, tzinfo=timezone.utc)}]
        cw.series[metric_key(hot['UsageMetric'])] = hourly([40, 91])
        cw.series[metric_key(grow['UsageMetric'])] = hourly([100, 400])
        cw.series[metric_key(idle['UsageMetric'])] = hourly([1, 1])
        return hot

    def run(self, **kwargs):
        return load(health_summary.quota_health_summary(services=['ec2'], **kwargs))

    def test_critical_with_pending_requests_and_growth(self, hub):
        self.setup_quotas(hub)
        result = self.run()
        assert result['severity'] == 'CRITICAL' and result['counts'] == {'critical': 1, 'warn': 0, 'pending_requests': 1}
        assert [q['quota_code'] for q in result['top_at_risk_quotas']] == ['L-HOT']
        assert result['pending_increase_requests'][0]['requested_value'] == 200.0
        assert result['recent_high_growth'][0]['quota_name'] == 'Growing'  # growth is reported below the risk threshold too
        assert result['complete'] is True
        assert any('90% or more' in i for i in result['actionable_insights'])

    def test_healthy_when_nothing_is_above_the_threshold(self, hub):
        self.setup_quotas(hub)
        assert self.run(threshold_pct=95)['severity'] == 'HEALTHY'

    def test_pending_lookup_failure_marks_the_summary_incomplete(self, hub):
        _, sq, _ = hub
        self.setup_quotas(hub)
        sq.get_paginator = lambda name: (_ for _ in ()).throw(client_error('AccessDenied', 'List'))
        result = self.run()
        assert result['complete'] is False and result['errors'][0]['phase'] == 'pending_increases'
        assert any('may be incomplete' in i for i in result['actionable_insights'])

    def test_service_failure_is_reported(self, hub):
        _, sq, _ = hub
        sq.failing['ec2'] = client_error('AccessDenied', 'ListServiceQuotas')
        sq.pending = []
        result = self.run()
        assert result['complete'] is False and result['errors'][0]['service'] == 'ec2'


class TestMultiRegionRollup:
    def test_hub_averages_utilization_across_the_requested_regions(self, factory):
        q = quota('L-A', 'vCPUs', 100)
        factory.add_client('service-quotas', FakeServiceQuotas({'ec2': [q]}))

        class Cw:
            def get_metric_data(self, MetricDataQueries, StartTime, EndTime, ScanBy):
                return {'MetricDataResults': [{'Id': MetricDataQueries[0]['Id'], 'Timestamps': [StartTime],
                                               'Values': [50.0]}]}
        factory.add_client('cloudwatch', Cw())
        result = load(multi_region_rollup.multi_region_rollup(service_code='ec2', quota_code='L-A',
                                                              regions=['us-east-1', 'eu-west-1']))
        assert result['regions_with_data'] == 2 and result['avg_utilization_pct'] == 50.0

    def test_spoke_uses_its_own_regions_and_reports_disallowed_ones_as_errors(self, factory):
        factory.views['222222222222'] = spoke('222222222222', 'alpha', regions=('us-east-1', 'eu-west-1'))
        q = quota('L-A', 'vCPUs', 100)
        factory.add_client('service-quotas', FakeServiceQuotas({'ec2': [q]}), '222222222222')
        factory.add_client('cloudwatch', FakeCloudWatch({metric_key(q['UsageMetric']): hourly([85])}), '222222222222')
        default = load(multi_region_rollup.multi_region_rollup(service_code='ec2', quota_code='L-A',
                                                               account_id='222222222222'))
        assert sorted(r['region'] for r in default['per_region']) == ['eu-west-1', 'us-east-1']
        mixed = load(multi_region_rollup.multi_region_rollup(service_code='ec2', quota_code='L-A',
                                                             account_id='222222222222',
                                                             regions=['us-east-1', 'ap-south-1']))
        assert [r['region'] for r in mixed['per_region']] == ['us-east-1']
        assert mixed['errors'][0]['region'] == 'ap-south-1' and 'not enabled' in mixed['errors'][0]['message']

    def test_rebalance_suggestion_when_one_region_is_hot_and_another_idle(self, factory):
        q = quota('L-A', 'vCPUs', 100)
        values = {'us-east-1': 90.0, 'eu-west-1': 10.0}

        def client(service, *, account_id='', region=''):
            if service == 'service-quotas':
                return FakeServiceQuotas({'ec2': [q]})
            return FakeCloudWatch({metric_key(q['UsageMetric']): hourly([values[region]])})
        factory.client = client
        result = load(multi_region_rollup.multi_region_rollup(service_code='ec2', quota_code='L-A',
                                                              regions=['us-east-1', 'eu-west-1']))
        assert result['hottest_region']['region'] == 'us-east-1' and result['coldest_region']['region'] == 'eu-west-1'
        assert 'shifting workload from us-east-1' in result['rebalance_recommendation']

    def test_region_failure_is_isolated(self, factory):
        q = quota('L-A', 'vCPUs', 100)

        def client(service, *, account_id='', region=''):
            if region == 'eu-west-1':
                raise RuntimeError('region down')
            if service == 'service-quotas':
                return FakeServiceQuotas({'ec2': [q]})
            return FakeCloudWatch({metric_key(q['UsageMetric']): hourly([30])})
        factory.client = client
        result = load(multi_region_rollup.multi_region_rollup(service_code='ec2', quota_code='L-A',
                                                              regions=['us-east-1', 'eu-west-1']))
        assert result['regions_with_data'] == 1 and result['errors'][0]['error_type'] == 'RuntimeError'


class TestCostImpact:
    def test_known_quota(self, factory):
        result = load(cost_impact.estimate_cost_impact(service_code='ec2', quota_code='L-1216C47A',
                                                       proposed_increase_units=10))
        assert result['monthly_increase_cost_usd'] == 300 and result['annual_increase_cost_usd'] == 3600
        assert result['monthly_blocking_cost_usd_estimate'] == 450 and result['confidence'] == 'low_heuristic'

    @pytest.mark.parametrize('service_code, quota_code, category', [
        ('ec2', 'L-0263D0A3', 'eip'),                     # EC2-VPC Elastic IPs
        ('elasticloadbalancing', 'L-53DA6B97', 'elb'),    # Application Load Balancers per Region
    ])
    def test_corrected_quota_codes_map_to_their_category(self, factory, service_code, quota_code, category):
        result = load(cost_impact.estimate_cost_impact(service_code=service_code, quota_code=quota_code,
                                                       proposed_increase_units=1))
        assert result['category'] == category and result['service_code'] == service_code

    @pytest.mark.parametrize('service_code, quota_code', [
        ('ec2', 'L-7295265B'),                    # Running On-Demand X instances, not Elastic IPs
        ('elasticloadbalancing', 'L-E9E9831D'),   # Classic Load Balancers, not Application Load Balancers
    ])
    def test_old_codes_are_not_priced_as_eip_or_alb(self, factory, service_code, quota_code):
        result = load(cost_impact.estimate_cost_impact(service_code=service_code, quota_code=quota_code,
                                                       proposed_increase_units=1))
        assert result['estimate_status'] == 'no_heuristic'

    def test_unknown_quota_has_no_heuristic(self, factory):
        assert load(cost_impact.estimate_cost_impact(service_code='ec2', quota_code='L-X',
                                                     proposed_increase_units=1))['estimate_status'] == 'no_heuristic'

    def test_string_units_and_bad_units(self, factory):
        assert load(cost_impact.estimate_cost_impact(service_code='ec2', quota_code='L-0263D0A3',
                                                     proposed_increase_units='10'))['monthly_increase_cost_usd'] == 36
        assert load(cost_impact.estimate_cost_impact(service_code='ec2', quota_code='L-0263D0A3',
                                                     proposed_increase_units=-1))['error'] == 'invalid_units'

    def test_refuses_an_account_the_caller_cannot_use(self, factory):
        result = load(cost_impact.estimate_cost_impact(service_code='ec2', quota_code='L-1216C47A',
                                                       proposed_increase_units=1, account_id='999999999999'))
        assert result['status'] == 'ACCOUNT_ACCESS_ERROR'
