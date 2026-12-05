# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""what_if_simulation: projections, and lookup failures that must never read as OK."""

import json

import pytest

from tools import what_if
from .fakes import FakeCloudWatch, FakeServiceQuotas, client_error, hourly, metric_key, quota


def run(**kwargs):
    return json.loads(what_if.what_if_simulation(**kwargs))


def setup(hub, limit=100, used=50, metric=True, quota_code='L-1216C47A'):
    factory, sq, cw = hub
    q = quota(quota_code, 'Running On-Demand Standard vCPUs', limit, metric=metric)
    sq.quotas['ec2'] = [q]
    if metric and used is not None:
        cw.series[metric_key(q['UsageMetric'])] = hourly([used])
    return factory, sq, cw


class TestProjection:
    def test_ok_when_headroom_remains(self, hub):
        setup(hub, limit=100, used=20)
        result = run(action='launch_ec2_instance', quantity=2, instance_type='m6i.xlarge')
        (impact,) = result['impacts']
        assert result['overall_status'] == 'OK' and impact['delta_units'] == 8 and impact['projected_usage'] == 28
        assert impact['projected_utilization_pct'] == 28.0

    def test_warning_at_eighty_percent(self, hub):
        setup(hub, limit=100, used=70)
        assert run(action='launch_ec2_instance', quantity=3, instance_type='m6i.xlarge')['overall_status'] == 'WARNING'

    def test_breach_includes_a_recommendation(self, hub):
        setup(hub, limit=100, used=90)
        result = run(action='launch_ec2_instance', quantity=10, instance_type='m6i.xlarge')
        assert result['overall_status'] == 'BREACH' and 'Request an increase to at least 156' in result['recommendations'][0]

    def test_instance_type_missing_from_the_table_uses_describe_instance_types(self, hub):
        factory, _, _ = setup(hub, limit=1000, used=0)
        ec2 = type('Ec2', (), {'describe_instance_types': lambda self, InstanceTypes: {
            'InstanceTypes': [{'VCpuInfo': {'DefaultVCpus': 192}}]}})()
        factory.add_client('ec2', ec2)
        result = run(action='launch_ec2_instance', quantity=2, instance_type='m7i.48xlarge')
        assert result['impacts'][0]['delta_units'] == 384

    def test_unknown_instance_type_is_an_error_not_a_guess(self, hub):
        factory, _, _ = setup(hub)
        ec2 = type('Ec2', (), {'describe_instance_types': lambda self, InstanceTypes: (_ for _ in ()).throw(
            client_error('InvalidInstanceType'))})()
        factory.add_client('ec2', ec2)
        assert run(action='launch_ec2_instance', instance_type='zz9.huge')['error'] == 'unknown_instance_type'


class TestLookupFailuresAreNeverOk:
    def test_quota_lookup_failure_makes_the_overall_status_lookup_failed(self, hub):
        factory, sq, _ = hub
        result = run(action='add_eip', quantity=1)  # sq has no ec2 quotas -> NoSuchResource
        assert result['overall_status'] == 'lookup_failed'
        assert result['impacts'][0]['status'] == 'lookup_failed'
        assert 'Do not treat this action as safe' in result['recommendations'][0]

    def test_usage_lookup_failure_is_lookup_failed(self, hub):
        _, _, cw = setup(hub, quota_code='L-0263D0A3')
        cw.fail = client_error('AccessDenied', 'GetMetricData')
        assert run(action='add_eip')['overall_status'] == 'lookup_failed'

    def test_quota_without_usage_metric_is_usage_unknown_not_ok(self, hub):
        setup(hub, limit=10, metric=False, quota_code='L-0263D0A3')
        result = run(action='add_eip', quantity=2)
        assert result['overall_status'] == 'usage_unknown' and result['impacts'][0]['projected_usage'] is None

    def test_added_units_alone_over_the_limit_is_a_breach_even_without_usage(self, hub):
        setup(hub, limit=1, metric=False, quota_code='L-0263D0A3')
        assert run(action='add_eip', quantity=2)['overall_status'] == 'BREACH'

    def test_overall_status_precedence(self):
        assert what_if._overall([{'status': 'lookup_failed'}, {'status': 'BREACH'}, {'status': 'OK'}]) == 'BREACH'
        assert what_if._overall([{'status': 'OK'}, {'status': 'lookup_failed'}]) == 'lookup_failed'
        assert what_if._overall([{'status': 'OK'}, {'status': 'WARNING'}]) == 'WARNING'
        assert what_if._overall([{'status': 'OK'}]) == 'OK'


class TestValidation:
    def test_unknown_action(self, hub):
        assert run(action='launch_rocket')['error'] == 'unknown_action'

    def test_vcpu_actions_need_an_instance_type(self, hub):
        setup(hub)
        assert run(action='launch_ec2_instance')['error'] == 'instance_type_required'

    def test_quantity_must_be_positive(self, hub):
        assert run(action='add_eip', quantity=0)['error'] == 'invalid_quantity'
        assert run(action='add_eip', quantity=-3)['error'] == 'invalid_quantity'

    def test_instance_type_shape(self, hub):
        assert run(action='launch_ec2_instance', instance_type='m6i.xlarge; drop')['error'] == 'invalid_instance_type'

    def test_percent_string_limit_does_not_crash(self, hub):
        factory, sq, cw = hub
        q = quota('L-0263D0A3', 'EIPs', '5%')
        sq.quotas['ec2'] = [q]
        cw.series[metric_key(q['UsageMetric'])] = hourly([1])
        assert run(action='add_eip')['impacts'][0]['limit'] == 5.0

    def test_account_label_is_the_account_actually_read(self, hub):
        setup(hub)
        assert run(action='add_eip')['account_id'] == '111111111111'


class RecordingServiceQuotas(FakeServiceQuotas):
    """Records every GetServiceQuota call as (ServiceCode, QuotaCode)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.get_calls = []

    def get_service_quota(self, ServiceCode, QuotaCode):
        self.get_calls.append((ServiceCode, QuotaCode))
        return super().get_service_quota(ServiceCode, QuotaCode)


class TestActionQuotaCodes:
    @pytest.mark.parametrize('action, service_code, quota_code, name', [
        ('add_eip', 'ec2', 'L-0263D0A3', 'EC2-VPC Elastic IPs'),
        ('add_nat_gateway', 'vpc', 'L-FE5A380F', 'NAT gateways per Availability Zone'),
        ('create_alb', 'elasticloadbalancing', 'L-53DA6B97', 'Application Load Balancers per Region'),
    ])
    def test_action_asks_service_quotas_for_the_right_codes(self, factory, action, service_code, quota_code, name):
        sq = RecordingServiceQuotas()
        sq.quotas[service_code] = [quota(quota_code, name, 50, service=service_code, metric=False)]
        factory.add_client('service-quotas', sq)
        factory.add_client('cloudwatch', FakeCloudWatch())
        result = run(action=action)
        assert sq.get_calls == [(service_code, quota_code)]
        (impact,) = result['impacts']
        assert (impact['service_code'], impact['quota_code'], impact['quota_name']) == (service_code, quota_code, name)
        assert impact['status'] == 'usage_unknown'
