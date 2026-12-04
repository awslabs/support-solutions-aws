# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool test fixtures: a fake client factory in place of the process-wide one."""

import pytest
from moto import mock_aws

import tools._metrics as metrics
from accounts.factory import reset_client_factory
from .fakes import FakeCloudWatch, FakeFactory, FakeServiceQuotas


@pytest.fixture(autouse=True)
def tool_env(monkeypatch):
    for key in ('STATE_TABLE', 'SCAN_SERVICES', 'SCAN_BUDGET_SECONDS', 'QS_PLUGINS'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('AWS_DEFAULT_REGION', 'us-east-1')
    metrics.reset_usage_providers()
    metrics._providers = []
    yield
    metrics.reset_usage_providers()
    reset_client_factory()


@pytest.fixture
def factory():
    fake = FakeFactory()
    reset_client_factory(fake)
    return fake


@pytest.fixture
def hub(factory):
    """Fake factory with a Service Quotas and CloudWatch client on the hub account."""
    sq, cw = FakeServiceQuotas(), FakeCloudWatch()
    factory.add_client('service-quotas', sq)
    factory.add_client('cloudwatch', cw)
    return factory, sq, cw


@pytest.fixture
def state_table(monkeypatch):
    import boto3
    with mock_aws():
        boto3.resource('dynamodb', region_name='us-east-1').create_table(
            TableName='qs-state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                  {'AttributeName': 'sk', 'AttributeType': 'S'}])
        monkeypatch.setenv('STATE_TABLE', 'qs-state')
        yield boto3.resource('dynamodb', region_name='us-east-1').Table('qs-state')
