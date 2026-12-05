# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fixtures for the fleet tests."""

import boto3
import pytest
from moto import mock_aws

import workloads
from tests.unit.plugins.stubs import StubbedFactory, make_finding


@pytest.fixture(autouse=True)
def _fresh_workload_caches():
    workloads.clear_caches()
    yield
    workloads.clear_caches()


@pytest.fixture
def ddb():
    with mock_aws():
        resource = boto3.resource('dynamodb', region_name='us-east-1')
        resource.create_table(
            TableName='qs-state', BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': 'pk', 'AttributeType': 'S'},
                                  {'AttributeName': 'sk', 'AttributeType': 'S'}])
        yield resource


@pytest.fixture
def factory():
    return StubbedFactory()


@pytest.fixture
def finding_factory():
    return make_finding
