# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import contextvars
import json
from datetime import datetime, timezone
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from src.audit.reader import AuditReader
from src.audit.writer import AuditWriter
from src.pipeline import orchestrator as orch
from tests.unit.audit.conftest import make_ctx
from tests.unit.pipeline.fakes import (HUB, SPOKE_A, SPOKE_B, AccountDenied, FakeAudit, FakeCT, FakeCW, FakeFactory,
                                       FakeSQ, quota)

SELF = 'self'  # how the hub account is addressed and tagged in results

CTX = make_ctx('user-1', groups=('quota-approvers',), correlation_id='corr-pipe-0001')
VIEWER = make_ctx('viewer-1', groups=('quota-viewers',), correlation_id='corr-pipe-0002')
GROWING = [10.0 + i for i in range(60)]


def account_clients(usage, quotas=None, history=None, events=None, ct_failing=(), fail_history=()):
    quotas = quotas or {'ec2': [quota('L-1', 'Running On-Demand instances', 100.0, 'vcpu'),
                                quota('L-2', 'Elastic IPs', 50.0, 'eips', adjustable=False)]}
    return {'service-quotas': FakeSQ(quotas), 'cloudwatch': FakeCW(usage, history or {'vcpu': GROWING}, fail_history),
            'cloudtrail': FakeCT(events or {}, ct_failing)}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ('SCAN_SERVICES', 'ALLOW_QUOTA_INCREASE', 'DEFAULT_REGION'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HUB_ACCOUNT_ID', HUB)
    monkeypatch.setenv('AWS_REGION', 'us-east-1')


@pytest.fixture
def audit():
    return FakeAudit()


def run(factory, audit, config=None, ctx=CTX, **kwargs):
    base = {'threshold_pct': 60, 'services': ['ec2']}
    return orch.run_pipeline('pipe-0001-aaaa', {**base, **(config or {})}, ctx=ctx, factory=factory, audit=audit, **kwargs)


class TestSingleAccount:
    def test_default_target_is_the_hub_in_the_default_region(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0, 'eips': 10.0})})
        result = run(factory, audit)
        assert result['status'] == 'complete'
        assert result['correlation_id'] == 'corr-pipe-0001'
        assert result['config']['accounts'] == [SELF] and result['config']['regions'] == ['us-east-1']
        assert factory.accounts_called() == {('', 'us-east-1')}
        (found,) = result['steps']['detect']['quotas']
        assert (found['account_id'], found['region'], found['service']) == (SELF, 'us-east-1', 'ec2')
        assert (found['utilization_pct'], found['status'], found['limit']) == (95.0, 'ERROR', 100.0)

    def test_every_step_result_is_tagged(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        steps = run(factory, audit)['steps']
        for item in steps['predict']['predictions'] + steps['diagnose']['diagnoses'] + steps['act']['actions']:
            assert (item['account_id'], item['region']) == (SELF, 'us-east-1')

    def test_steps_run_in_order_with_start_before_end(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        run(factory, audit)
        assert audit.order() == [
            ('start', 'META'), ('start', 'detect'), ('end', 'detect'), ('start', 'predict'), ('end', 'predict'),
            ('start', 'diagnose'), ('end', 'diagnose'), ('start', 'act'), ('end', 'act'),
            ('start', 'report'), ('end', 'report'), ('end', 'META')]
        statuses = {step: status for step, (status, _) in audit.ends().items()}
        assert set(statuses.values()) == {'complete'}
        status, meta = audit.ends()['META']
        assert meta['severity'] == 'CRITICAL' and meta['quotas_found'] == 1
        assert meta['accounts'] == [SELF] and meta['regions'] == ['us-east-1']

    def test_report_severity_thresholds(self, audit):
        for usage, severity in ((95.0, 'CRITICAL'), (85.0, 'WARNING'), (70.0, 'HEALTHY')):
            factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': usage})})
            assert run(factory, FakeAudit())['steps']['report']['severity'] == severity

    def test_prediction_is_computed_from_history(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        (prediction,) = run(factory, audit)['steps']['predict']['predictions']
        assert prediction['trend'] == 'increasing' and prediction['days_to_exhaustion'] > 0
        assert prediction['confidence'] in ('high', 'medium', 'low')

    def test_no_quotas_skips_the_remaining_steps(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 5.0})})
        result = run(factory, audit)
        assert result['status'] == 'complete'
        assert result['steps']['predict'] == {'skipped': True, 'reason': 'No quotas above threshold'}
        assert result['steps']['report']['severity'] == 'HEALTHY'
        assert [audit.ends()[s][0] for s in ('predict', 'diagnose', 'act')] == ['skipped'] * 3

    def test_default_services_come_from_scan_services(self, audit, monkeypatch):
        monkeypatch.setenv('SCAN_SERVICES', 'ec2,rds')
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        result = orch.run_pipeline('pipe-0001-aaaa', {'threshold_pct': 60}, ctx=CTX, factory=factory, audit=audit)
        assert result['config']['services'] == ['ec2', 'rds']

    def test_legacy_region_key_is_honored(self, audit):
        factory = FakeFactory({('', 'eu-west-1'): account_clients({'vcpu': 95.0})})
        assert run(factory, audit, {'region': 'eu-west-1'})['config']['regions'] == ['eu-west-1']

    def test_default_regions_follow_scan_regions(self, audit, monkeypatch):
        monkeypatch.setenv('SCAN_REGIONS', 'us-east-1,eu-west-1')
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0}),
                               ('', 'eu-west-1'): account_clients({'vcpu': 95.0})})
        assert run(factory, audit)['config']['regions'] == ['us-east-1', 'eu-west-1']
        assert orch._resolve_targets({})[2] == ['us-east-1', 'eu-west-1']
        assert orch._resolve_targets({'regions': ['eu-west-1']})[2] == ['eu-west-1']

    def test_threshold_out_of_range_falls_back(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        assert run(factory, audit, {'threshold_pct': 250})['config']['threshold_pct'] == 60.0


class TestMultiAccount:
    def clients(self):
        return {
            ('', 'us-east-1'): account_clients({'vcpu': 70.0}),
            (SPOKE_A, 'us-east-1'): account_clients({'vcpu': 95.0}),
            (SPOKE_A, 'eu-west-1'): account_clients({'vcpu': 85.0}),
            (SPOKE_B, 'us-east-1'): account_clients({'vcpu': 10.0}),
        }

    def test_each_account_and_region_is_scanned_and_tagged(self, audit):
        factory = FakeFactory(self.clients())
        result = run(factory, audit, {'accounts': [SPOKE_A, SPOKE_B], 'regions': ['us-east-1', 'eu-west-1']})
        calls = factory.accounts_called()
        assert (SPOKE_A, 'eu-west-1') in calls and (SPOKE_B, 'us-east-1') in calls
        found = result['steps']['detect']['quotas']
        assert [(q['account_id'], q['region']) for q in found] == [(SPOKE_A, 'us-east-1'), (SPOKE_A, 'eu-west-1')]
        assert result['config']['accounts'] == [SPOKE_A, SPOKE_B]

    def test_severity_is_the_worst_across_accounts_and_listed_per_account(self, audit):
        factory = FakeFactory({**self.clients(), ('', 'eu-west-1'): account_clients({'vcpu': 1.0})})
        result = run(factory, audit, {'accounts': ['', SPOKE_A], 'regions': ['us-east-1', 'eu-west-1']})
        report = result['steps']['report']
        assert report['severity'] == 'CRITICAL'
        per = {(e['account_id'], e['region']): e['severity'] for e in report['by_account']}
        assert per == {(SELF, 'us-east-1'): 'HEALTHY', (SELF, 'eu-west-1'): 'HEALTHY',
                       (SPOKE_A, 'us-east-1'): 'CRITICAL', (SPOKE_A, 'eu-west-1'): 'WARNING'}
        assert report['coverage'] == 'complete'

    def test_empty_and_self_both_address_the_hub_and_are_scanned_once(self, audit):
        factory = FakeFactory(self.clients())
        run(factory, audit, {'accounts': ['', 'self', '']})
        assert factory.accounts_called() == {('', 'us-east-1')}

    def test_the_hubs_real_id_is_a_registered_account_scanned_through_its_role(self, audit):
        clients = {**self.clients(), (HUB, 'us-east-1'): account_clients({'vcpu': 95.0})}
        factory = FakeFactory(clients)
        result = run(factory, audit, {'accounts': ['self', HUB]})
        assert factory.accounts_called() == {('', 'us-east-1'), (HUB, 'us-east-1')}
        assert [e['account_id'] for e in result['steps']['report']['by_account']] == [SELF, HUB]

    def test_failed_account_is_isolated_and_reported(self, audit):
        clients = self.clients()
        clients[(SPOKE_B, 'us-east-1')] = AccountDenied('role could not be assumed')
        result = run(FakeFactory(clients), audit, {'accounts': [SPOKE_A, SPOKE_B]})
        assert result['status'] == 'complete'
        assert result['steps']['detect']['account_errors'] == [{
            'account_id': SPOKE_B, 'region': 'us-east-1', 'error_type': 'AccountDenied',
            'message': 'role could not be assumed'}]
        assert result['account_errors'] == result['steps']['detect']['account_errors']
        assert [q['account_id'] for q in result['steps']['detect']['quotas']] == [SPOKE_A]
        report = result['steps']['report']
        assert report['coverage'] == 'partial' and 'partial' in report['summary']
        assert {e['account_id']: e['severity'] for e in report['by_account']}[SPOKE_B] == 'UNKNOWN'

    def test_run_fails_only_when_every_account_fails(self, audit):
        denied = AccountDenied('nope')
        factory = FakeFactory({(SPOKE_A, 'us-east-1'): denied, (SPOKE_B, 'us-east-1'): denied})
        result = run(factory, audit, {'accounts': [SPOKE_A, SPOKE_B]})
        assert result['status'] == 'failed' and result['error'] == 'NoAccountScanned'
        assert audit.ends()['detect'][0] == 'failed'
        assert audit.ends()['META'][0] == 'failed'

    def test_a_failure_in_a_later_step_for_one_account_is_isolated(self, audit):
        clients = self.clients()
        broken_ct = FakeCT(failing={'RunInstances', 'StartInstances', 'AllocateAddress', 'CreateNatGateway'})
        clients[(SPOKE_A, 'us-east-1')]['cloudtrail'] = broken_ct
        clients[(SPOKE_A, 'eu-west-1')]['cloudwatch'] = FakeCW({'vcpu': 85.0}, {'vcpu': GROWING}, fail_history={'vcpu'})
        result = run(FakeFactory(clients), audit, {'accounts': [SPOKE_A], 'regions': ['us-east-1', 'eu-west-1']})
        assert result['status'] == 'complete'
        diagnoses = {(d['account_id'], d['region']): d for d in result['steps']['diagnose']['diagnoses']}
        assert len(diagnoses[(SPOKE_A, 'us-east-1')]['errors']) == 4
        predictions = {p['region']: p for p in result['steps']['predict']['predictions']}
        assert predictions['eu-west-1']['prediction'] == 'error' and predictions['us-east-1']['trend'] == 'increasing'

    def test_account_unreachable_in_diagnose_is_reported_not_raised(self, audit):
        clients = self.clients()
        factory = FakeFactory(clients)
        original = factory.client

        def client(service, *, account_id='', region=''):
            if account_id == SPOKE_A and region == 'us-east-1' and service == 'cloudtrail':
                raise AccountDenied('session expired')
            return original(service, account_id=account_id, region=region)
        factory.client = client
        result = run(factory, audit, {'accounts': [SPOKE_A]})
        assert result['status'] == 'complete'
        assert result['steps']['diagnose']['account_errors'][0]['message'] == 'session expired'

    def test_invalid_accounts_and_regions_are_skipped_with_a_reason(self, audit):
        factory = FakeFactory(self.clients())
        result = run(factory, audit, {'accounts': [SPOKE_A, 'not-an-account', '123'], 'regions': ['us-east-1', 'mars-1', 'us east']})
        kinds = sorted(e['error_type'] for e in result['steps']['detect']['account_errors'])
        assert kinds == ['InvalidAccountId', 'InvalidAccountId', 'InvalidRegion', 'InvalidRegion']
        assert factory.accounts_called() == {(SPOKE_A, 'us-east-1')}

    def test_nothing_valid_to_scan_fails_the_run(self, audit):
        result = run(FakeFactory({}), audit, {'accounts': ['bad'], 'regions': ['us-east-1']})
        assert result['status'] == 'failed' and result['error'] == 'NoAccountScanned'

    def test_account_and_region_counts_are_capped(self, audit):
        accounts = [f'{i:012d}' for i in range(1, 31)]
        clients = {(a, r): account_clients({'vcpu': 1.0}) for a in accounts for r in ('us-east-1', 'us-west-2', 'eu-west-1',
                                                                                       'eu-west-2', 'eu-west-3', 'ap-south-1')}
        factory = FakeFactory(clients)
        result = run(factory, audit, {'accounts': accounts, 'regions': ['us-east-1', 'us-west-2', 'eu-west-1', 'eu-west-2',
                                                                         'eu-west-3', 'ap-south-1']})
        assert len(factory.accounts_called()) == orch.MAX_ACCOUNTS * orch.MAX_REGIONS
        assert {e['error_type'] for e in result['steps']['detect']['account_errors']} == {'TooManyAccounts', 'TooManyRegions'}


class TestConcurrency:
    def test_request_context_reaches_worker_threads(self, audit):
        probe = contextvars.ContextVar('probe')
        probe.set('request-42')
        accounts = [f'{i:012d}' for i in range(1, 4)]
        factory = FakeFactory({(a, 'us-east-1'): account_clients({'vcpu': 95.0}) for a in accounts}, context_probe=probe)
        run(factory, audit, {'accounts': accounts})
        assert factory.seen_contexts and set(factory.seen_contexts) == {'request-42'}

    def test_at_most_four_accounts_are_scanned_at_once(self, audit):
        accounts = [f'{i:012d}' for i in range(1, 13)]
        factory = FakeFactory({(a, 'us-east-1'): account_clients({'vcpu': 1.0}) for a in accounts}, delay=0.02)
        run(factory, audit, {'accounts': accounts})
        assert 1 < factory.max_active <= orch.MAX_WORKERS


class TestSizeLimits:
    def many_quotas(self, count):
        quotas = [quota(f'L-{i}', f'quota {i}', 100.0, f'm{i}') for i in range(count)]
        usage = {f'm{i}': 61.0 + (i % 39) for i in range(count)}
        return account_clients(usage, {'ec2': quotas}, history={f'm{i}': GROWING for i in range(count)})

    def test_detect_payload_is_summarized_but_keeps_the_true_total(self, audit):
        factory = FakeFactory({('', 'us-east-1'): self.many_quotas(300)})
        detect = run(factory, audit)['steps']['detect']
        assert detect['quotas_found'] == 300
        assert len(detect['quotas']) == detect['quotas_returned'] == orch.MAX_DETECT_QUOTAS
        assert detect['quotas_truncated'] is True
        pct = [q['utilization_pct'] for q in detect['quotas']]
        assert pct == sorted(pct, reverse=True)

    def test_predict_diagnose_and_actions_are_bounded(self, audit):
        accounts = [f'{i:012d}' for i in range(1, 9)]
        factory = FakeFactory({(a, 'us-east-1'): self.many_quotas(12) for a in accounts})
        steps = run(factory, audit, {'accounts': accounts})['steps']
        assert len(steps['predict']['predictions']) == orch.PREDICT_TOTAL and steps['predict']['predictions_truncated']
        assert len(steps['diagnose']['diagnoses']) == orch.DIAGNOSE_TOTAL and steps['diagnose']['diagnoses_truncated']
        per_account = {}
        for p in steps['predict']['predictions']:
            per_account[p['account_id']] = per_account.get(p['account_id'], 0) + 1
        assert max(per_account.values()) <= orch.PREDICT_PER_TARGET

    def test_metric_queries_are_batched_and_paginated(self, audit):
        clients = self.many_quotas(620)
        factory = FakeFactory({('', 'us-east-1'): clients})
        run(factory, audit)
        assert clients['cloudwatch'].metric_data_calls == [500, 120]

    def test_metric_data_next_token_is_followed(self):
        class Paged:
            def __init__(self):
                self.calls = 0

            def get_metric_data(self, **kwargs):
                self.calls += 1
                if 'NextToken' not in kwargs:
                    return {'MetricDataResults': [], 'NextToken': 'more'}
                return {'MetricDataResults': [{'Id': 'q0', 'Timestamps': [1, 2], 'Values': [5.0, 9.0]}]}
        cw = Paged()
        assert orch._latest_usage(cw, [quota('L-1', 'x', 10.0, 'm')]) == {0: 9.0}
        assert cw.calls == 2

    def test_values_of_decimal_type_are_safe(self, audit):
        clients = account_clients({'vcpu': 95.0}, {'ec2': [quota('L-1', 'x', Decimal('100'), 'vcpu')]})
        result = run(FakeFactory({('', 'us-east-1'): clients}), audit)
        assert result['status'] == 'complete'
        json.dumps(result)


class StubUsageProvider:
    """A plug-in usage provider for the Bedrock-style quotas that Service Quotas has no usage metric for."""
    name = 'stub_usage'

    def __init__(self, values, fail=False):
        self.values, self.fail, self.factories = values, fail, []

    def supports(self, service_code, quota):
        return service_code == 'bedrock'

    def get_usage(self, factory, *, account_id, region, service_code, quota):
        self.factories.append(factory)
        if self.fail:
            raise RuntimeError('metrics unavailable')
        value = self.values.get(quota['QuotaCode'])
        if value is None:
            return None
        from src.plugins.base import UsageSample
        return UsageSample(value=value, unit='tokens/minute', period_seconds=60, source='bedrock_cloudwatch')


def tokens_quota(code, value):
    return {'QuotaCode': code, 'QuotaName': f'Cross-region model inference tokens per minute for Model {code}',
            'Value': value, 'Adjustable': True}


class TestUsageProviders:
    """The pipeline sees the same quotas as the chat scan tool: plug-in providers are asked before CloudWatch."""

    @pytest.fixture
    def providers(self, monkeypatch):
        from src.tools import _metrics

        def use(*stubs):
            monkeypatch.setattr(_metrics, '_providers', list(stubs))
            return stubs
        return use

    def test_quotas_without_a_usage_metric_are_measured_by_the_provider(self, audit, providers):
        (stub,) = providers(StubUsageProvider({'L-B1': 900.0}))
        factory = FakeFactory({('', 'us-east-1'): account_clients(
            {}, quotas={'bedrock': [tokens_quota('L-B1', 1000.0), tokens_quota('L-B2', 1000.0)]})})
        detect = run(factory, audit, {'services': ['bedrock'], 'threshold_pct': 50})['steps']['detect']
        (found,) = detect['quotas']
        assert (found['quota_code'], found['utilization_pct'], found['limit']) == ('L-B1', 90.0, 1000.0)
        assert found['usage_source'] == 'plugin:bedrock_cloudwatch' and found['status'] == 'ERROR'
        assert detect['services_scanned'] == 1 and detect['errors'] == []

    def test_the_provider_gets_the_factory_the_run_was_given(self, audit, providers):
        (stub,) = providers(StubUsageProvider({'L-B1': 10.0}))
        factory = FakeFactory({('', 'us-east-1'): account_clients({}, quotas={'bedrock': [tokens_quota('L-B1', 1000.0)]})})
        run(factory, audit, {'services': ['bedrock'], 'threshold_pct': 0})
        assert stub.factories and all(f is factory for f in stub.factories)

    def test_a_quota_with_a_usage_metric_keeps_the_cloudwatch_path(self, audit, providers):
        providers(StubUsageProvider({}))
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        (found,) = run(factory, audit)['steps']['detect']['quotas']
        assert found['utilization_pct'] == 95.0 and 'usage_source' not in found

    def test_a_failing_provider_does_not_fail_the_run(self, audit, providers):
        providers(StubUsageProvider({'L-B1': 900.0}, fail=True))
        factory = FakeFactory({('', 'us-east-1'): account_clients({}, quotas={'bedrock': [tokens_quota('L-B1', 1000.0)]})})
        result = run(factory, audit, {'services': ['bedrock'], 'threshold_pct': 0})
        assert result['status'] == 'complete' and result['steps']['detect']['quotas'] == []

    def test_running_out_of_time_while_reading_provider_usage_is_reported_as_incomplete(self, audit, providers):
        providers(StubUsageProvider({'L-B1': 900.0}))
        quotas = {'bedrock': [tokens_quota(f'L-B{i}', 1000.0) for i in range(1, 13)]}
        factory = FakeFactory({('', 'us-east-1'): account_clients({}, quotas=quotas)})
        # the clock is read before the service, then every PROVIDER_CLOCK_EVERY quotas while providers read usage
        states = iter([False, True])
        detect = orch._detect_target(factory, orch.Target('', 'us-east-1'), 0.0, ['bedrock'], lambda: next(states, True))
        assert detect['incomplete'] is True and detect['errors'][0]['error_type'] == 'TimeBudget'
        assert detect['quotas'] == [] and detect['services_scanned'] == []

    def test_a_service_with_more_than_500_quotas_is_not_truncated(self, audit, providers):
        providers()
        many = [quota(f'L-{i}', f'Quota {i}', 100.0, 'vcpu') for i in range(650)]
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0}, quotas={'ec2': many})})
        detect = run(factory, audit)['steps']['detect']
        assert detect['quotas_found'] == 650
        assert detect['quotas_returned'] == orch.MAX_DETECT_QUOTAS and detect['quotas_truncated'] is True


class TestPerServiceErrors:
    def test_failing_service_is_reported_and_others_continue(self, audit):
        clients = account_clients({'vcpu': 95.0})
        clients['service-quotas'].failing_services = {'rds'}
        result = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': ['rds', 'ec2']})
        detect = result['steps']['detect']
        assert detect['services_scanned'] == 1 and detect['quotas_found'] == 1
        assert detect['errors'][0]['service'] == 'rds' and detect['errors'][0]['account_id'] == SELF
        assert 'cannot list rds' in detect['errors'][0]['message']

    def test_a_failed_service_makes_the_report_coverage_partial(self, audit):
        clients = account_clients({'vcpu': 95.0})
        clients['service-quotas'].failing_services = {'rds'}
        result = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': ['rds', 'ec2']})
        report = result['steps']['report']
        assert report['coverage'] == 'partial'
        assert 'Coverage is partial: 1 service scan(s) failed' in report['summary']

    def test_a_clean_scan_stays_complete(self, audit):
        clients = account_clients({'vcpu': 95.0})
        result = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': ['ec2']})
        assert result['steps']['report']['coverage'] == 'complete'

    def test_the_failure_count_is_not_limited_by_the_stored_error_cap(self, audit):
        clients = account_clients({'vcpu': 95.0})
        failing = {f'svc{i}' for i in range(orch.MAX_DETECT_ERRORS + 5)}
        clients['service-quotas'].failing_services = failing
        result = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': sorted(failing) + ['ec2']})
        assert len(result['steps']['detect']['errors']) == orch.MAX_DETECT_ERRORS
        assert f'{len(failing)} service scan(s) failed' in result['steps']['report']['summary']

    def test_time_budget_stops_the_scan_and_marks_it_incomplete(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        result = run(factory, audit, {'services': ['ec2', 'rds']}, remaining_ms_fn=lambda: 100)
        detect = result['steps']['detect']
        assert detect['incomplete'] is True and detect['services_scanned'] == 0
        assert detect['errors'][0]['error_type'] == 'TimeBudget'
        assert result['steps']['report']['coverage'] == 'partial'


class TestRateQuotas:
    def test_a_rate_quota_is_compared_in_calls_per_second(self, audit):
        rate = quota('L-R', 'PutLogEvents throttle limit in transactions per second', 10.0, 'CallCount')
        rate['UsageMetric']['MetricStatisticRecommendation'] = 'Sum'
        rate['Period'] = {'PeriodValue': 1, 'PeriodUnit': 'SECOND'}
        clients = account_clients({'CallCount': 7200.0}, quotas={'logs': [rate]})  # 7,200 calls in the hour
        (found,) = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': ['logs'], 'threshold_pct': 0})['steps']['detect']['quotas']
        assert (found['current_usage'], found['utilization_pct'], found['status']) == (2.0, 20.0, 'WATCH')


class TestParallelDetect:
    def test_services_are_scanned_in_parallel_but_reported_in_the_order_requested(self, audit):
        services = [f'svc{i}' for i in range(9)]
        quotas = {name: [quota(f'L-{i}', f'Quota {i}', 100.0, 'vcpu')] for i, name in enumerate(services)}
        clients = account_clients({'vcpu': 95.0}, quotas=quotas)
        clients['service-quotas'].failing_services = {'svc4'}
        detect = run(FakeFactory({('', 'us-east-1'): clients}), audit, {'services': services})['steps']['detect']
        assert [q['service'] for q in detect['quotas']] == [name for name in services if name != 'svc4']
        assert [e['service'] for e in detect['errors']] == ['svc4']
        assert detect['services_scanned'] == 8 and detect['incomplete'] is False


class TestTimeoutAndCrash:
    def test_timeout_between_steps(self, audit):
        # clock reads: the scan deadline, the scan itself, the check before predict; time is up at the third check
        calls = iter([60_000, 60_000, 60_000, 1_000])
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        result = run(factory, audit, remaining_ms_fn=lambda: next(calls, 1_000))
        assert result['status'] == 'timeout'
        assert 'predict' in result['steps'] and 'diagnose' not in result['steps']
        status, meta = audit.ends()['META']
        assert status == 'timeout' and meta['final_status'] == 'timeout'

    def test_broken_timeout_callback_is_ignored(self, audit):
        def broken():
            raise RuntimeError('no clock')
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        assert run(factory, audit, remaining_ms_fn=broken)['status'] == 'complete'

    def test_crashed_step_is_marked_failed_and_the_run_fails(self, audit, monkeypatch):
        def explode(*args, **kwargs):
            raise KeyError('token=hunter2hunter2')
        monkeypatch.setattr(orch, '_step_predict', explode)
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        result = run(factory, audit)
        assert result['status'] == 'failed' and result['error'] == 'KeyError'
        assert 'hunter2hunter2' not in result['message']
        status, payload = audit.ends()['predict']
        assert status == 'failed' and payload['error'] == 'KeyError' and 'hunter2' not in json.dumps(payload)
        assert audit.ends()['META'][0] == 'failed'
        assert 'diagnose' not in audit.ends()


class TestAct:
    def factory(self, spokes=()):
        clients = {('', 'us-east-1'): account_clients({'vcpu': 95.0, 'eips': 45.0})}
        for spoke in spokes:
            clients[(spoke, 'us-east-1')] = account_clients({'vcpu': 95.0})
        return FakeFactory(clients)

    def test_recommend_only_by_default(self, audit):
        act = run(self.factory(), audit)['steps']['act']
        kinds = sorted(a['action'] for a in act['actions'])
        assert kinds == ['increase_recommended', 'manual_review_needed']
        recommended = next(a for a in act['actions'] if a['action'] == 'increase_recommended')
        assert (recommended['current_limit'], recommended['recommended_limit']) == (100.0, 150.0)
        assert act['actions_taken'] == 0 and act['actions_recommended'] == 1

    def test_auto_increase_is_downgraded_when_the_flag_is_off(self, audit, monkeypatch):
        submitted = []
        monkeypatch.setattr(orch, 'submit_quota_increase', lambda *a, **k: submitted.append(a))
        result = run(self.factory(), audit, {'auto_increase': True})
        assert result['config']['auto_increase'] is False
        assert 'ALLOW_QUOTA_INCREASE' in result['config']['auto_increase_note']
        assert submitted == []

    def test_auto_increase_is_downgraded_for_a_non_approver(self, audit, monkeypatch):
        monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
        monkeypatch.setattr(orch, 'submit_quota_increase', lambda *a, **k: pytest.fail('must not submit'))
        result = run(self.factory(), audit, {'auto_increase': True}, ctx=VIEWER)
        assert result['config']['auto_increase'] is False and 'approver' in result['config']['auto_increase_note']

    def test_approver_with_flag_submits_through_the_tool_checks(self, audit, monkeypatch):
        monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
        calls = []

        def fake_submit(ctx, service, code, value, **kwargs):
            calls.append((ctx, service, code, value, kwargs))
            return {'status': 'PENDING', 'request_id': 'req-9', 'desired_value': value}
        monkeypatch.setattr(orch, 'submit_quota_increase', fake_submit)
        result = run(self.factory([SPOKE_A]), audit, {'auto_increase': True, 'accounts': ['', SPOKE_A]})
        assert result['config']['auto_increase'] is True
        by_account = {c[4]['account_id']: c for c in calls}
        assert set(by_account) == {'', SPOKE_A}
        ctx, service, code, value, kwargs = by_account[SPOKE_A]
        assert (ctx, service, code, value) == (CTX, 'ec2', 'L-1', 150.0)
        assert kwargs['confirm'] == 'yes' and kwargs['region'] == 'us-east-1' and 'pipeline pipe-0001-aaaa' in kwargs['reason']
        act = result['steps']['act']
        assert act['actions_taken'] == 2
        assert {a['account_id'] for a in act['actions'] if a['action'] == 'increase_requested'} == {SELF, SPOKE_A}

    @pytest.mark.parametrize('submit_result,expected', [
        ({'status': 'ALREADY_PENDING', 'reason': 'x'}, 'already_pending'),
        ({'status': 'ERROR', 'error_code': 'AccessDeniedException', 'message': 'no'}, 'increase_failed'),
        ({'status': 'REFUSED', 'reason': 'cap'}, 'increase_refused'),
        ({'status': 'ACCOUNT_ACCESS_ERROR', 'account_id': 'x', 'reason': 'role'}, 'increase_refused'),
    ])
    def test_tool_outcomes_map_to_actions(self, audit, monkeypatch, submit_result, expected):
        monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
        monkeypatch.setattr(orch, 'submit_quota_increase', lambda *a, **k: submit_result)
        act = run(self.factory(), audit, {'auto_increase': True})['steps']['act']
        assert expected in {a['action'] for a in act['actions']}

    def test_automatic_submissions_are_capped_per_run(self, audit, monkeypatch):
        monkeypatch.setenv('ALLOW_QUOTA_INCREASE', 'true')
        count = []
        monkeypatch.setattr(orch, 'submit_quota_increase',
                            lambda *a, **k: count.append(1) or {'status': 'PENDING', 'request_id': 'r', 'desired_value': a[3]})
        accounts = [f'{i:012d}' for i in range(1, 9)]
        factory = FakeFactory({(a, 'us-east-1'): account_clients({'vcpu': 95.0}) for a in accounts})
        act = run(factory, audit, {'auto_increase': True, 'accounts': accounts})['steps']['act']
        assert len(count) == orch.MAX_AUTO_INCREASES_PER_RUN
        assert act['actions_taken'] == 5 and act['actions_recommended'] == 3


class TestDiagnose:
    def test_cloudtrail_lookups_are_cached_per_event_name(self, audit):
        stamp = datetime(2026, 10, 9, tzinfo=timezone.utc)
        ct = FakeCT({'RunInstances': [{'EventName': 'RunInstances', 'Username': 'alice', 'EventTime': stamp}] * 2})
        clients = account_clients({'vcpu': 95.0, 'eips': 45.0}, {'ec2': [
            quota('L-1', 'a', 100.0, 'vcpu'), quota('L-3', 'b', 50.0, 'eips')]}, events=None)
        clients['cloudtrail'] = ct
        diagnoses = run(FakeFactory({('', 'us-east-1'): clients}), audit)['steps']['diagnose']['diagnoses']
        assert ct.calls.count('RunInstances') == 1
        assert diagnoses[0]['top_principals'] == [{'principal': 'alice', 'count': 2}]
        assert 'top caller: alice (2 calls)' in diagnoses[0]['root_cause']
        assert diagnoses[0]['related_events'][0]['time'] == stamp.isoformat()

    def test_no_activity(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0})})
        (diagnosis,) = run(factory, audit)['steps']['diagnose']['diagnoses']
        assert diagnosis['related_events'] == [] and 'No recent API activity' in diagnosis['root_cause']


class TestPrediction:
    def predict(self, history, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0}, history={'vcpu': history})})
        return run(factory, audit)['steps']['predict']['predictions'][0]

    def test_flat_usage_is_not_increasing(self, audit):
        assert self.predict([50.0] * 60, audit)['trend'] == 'stable_or_decreasing'

    def test_too_little_history(self, audit):
        prediction = self.predict([1.0, 2.0], audit)
        assert prediction['prediction'] == 'insufficient_data' and prediction['confidence'] == 'low'

    def test_urgent_count(self, audit):
        factory = FakeFactory({('', 'us-east-1'): account_clients({'vcpu': 95.0}, history={'vcpu': [float(i) for i in range(60)]})})
        step = run(factory, audit)['steps']['predict']
        assert step['urgent_count'] == 1


class TestWithRealAuditTrail:
    @pytest.fixture
    def trail(self):
        with mock_aws():
            ddb = boto3.resource('dynamodb', region_name='us-east-1')
            ddb.create_table(
                TableName='audit', BillingMode='PAY_PER_REQUEST',
                KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
                AttributeDefinitions=[{'AttributeName': n, 'AttributeType': 'S'} for n in ('pk', 'sk', 'gsi1pk', 'gsi1sk')],
                GlobalSecondaryIndexes=[{'IndexName': 'actor-time', 'Projection': {'ProjectionType': 'ALL'},
                                         'KeySchema': [{'AttributeName': 'gsi1pk', 'KeyType': 'HASH'},
                                                       {'AttributeName': 'gsi1sk', 'KeyType': 'RANGE'}]}])
            yield AuditWriter(table_name='audit', ddb_resource=ddb), AuditReader(table_name='audit', ddb_resource=ddb), ddb.Table('audit')

    def test_run_can_be_read_back_with_its_accounts_and_listed(self, trail):
        writer, reader, table = trail
        clients = {('', 'us-east-1'): account_clients({'vcpu': 95.0}), (SPOKE_A, 'us-east-1'): account_clients({'vcpu': 85.0})}
        result = orch.run_pipeline('pipe-0001-aaaa', {'threshold_pct': 60, 'services': ['ec2'], 'accounts': ['', SPOKE_A]},
                                   ctx=CTX, factory=FakeFactory(clients), audit=writer)
        stored = reader.get_pipeline('pipe-0001-aaaa', 'user-1', False)
        assert stored['status'] == 'complete' and stored['severity'] == 'CRITICAL'
        assert stored['accounts'] == [SELF, SPOKE_A]
        assert stored['steps']['detect']['quotas_found'] == result['steps']['detect']['quotas_found'] == 2
        assert [t['step'] for t in stored['timeline']] == ['detect', 'predict', 'diagnose', 'act', 'report']
        (listed,) = reader.list_runs('user-1')
        assert listed['pipeline_id'] == 'pipe-0001-aaaa' and listed['accounts'] == [SELF, SPOKE_A]
        assert all(i['sk'].split('#')[0] in ('START', 'STEP', 'EVT') for i in table.scan()['Items'])

    def test_oversized_detect_data_is_stored_as_valid_json(self, trail):
        writer, reader, table = trail
        quotas = [quota(f'L-{i}', 'q' * 120, 100.0, f'm{i}') for i in range(400)]
        usage = {f'm{i}': 61.0 + (i % 39) for i in range(400)}
        clients = {('', 'us-east-1'): account_clients(usage, {'ec2': quotas}, history={f'm{i}': GROWING for i in range(400)})}
        orch.run_pipeline('pipe-0002-bbbb', {'threshold_pct': 60, 'services': ['ec2']}, ctx=CTX,
                          factory=FakeFactory(clients), audit=writer)
        stored = reader.get_pipeline('pipe-0002-bbbb', 'user-1', False)
        assert stored['steps']['detect']['quotas_found'] == 400
        item = table.get_item(Key={'pk': 'PIPELINE#pipe-0002-bbbb', 'sk': 'STEP#detect'})['Item']
        json.loads(item['data'])

    def test_failed_run_is_visible_with_the_crashed_step(self, trail, monkeypatch):
        writer, reader, _ = trail
        monkeypatch.setattr(orch, '_step_predict', lambda *a, **k: 1 / 0)
        clients = {('', 'us-east-1'): account_clients({'vcpu': 95.0})}
        orch.run_pipeline('pipe-0003-cccc', {'threshold_pct': 60, 'services': ['ec2']}, ctx=CTX,
                          factory=FakeFactory(clients), audit=writer)
        stored = reader.get_pipeline('pipe-0003-cccc', 'user-1', False)
        assert stored['status'] == 'failed'
        assert {t['step']: t['status'] for t in stored['timeline']}['predict'] == 'failed'
        assert reader.list_runs('user-1')[0]['status'] == 'failed'
        assert reader.get_pipeline('pipe-0003-cccc', 'someone-else', False) is None


class TestDefaults:
    def test_default_writer_reads_the_environment(self, monkeypatch):
        monkeypatch.setattr(orch, '_audit', None)
        monkeypatch.setenv('AUDIT_TABLE', 'env-table')
        assert orch._get_audit()._table_name == 'env-table'
