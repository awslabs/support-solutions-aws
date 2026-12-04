# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared fixtures for the audit tests: a moto audit table shaped like the CDK one and fake request contexts."""

from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

TABLE_NAME = 'qs-audit-test'


def make_ctx(sub='user-1', groups=(), correlation_id='corr-0001-aaaa', account_id='', region='us-east-1'):
    actor = SimpleNamespace(sub=sub, username=f'{sub}-name', email=f'{sub}@example.com', groups=tuple(groups),
                            source_ip='203.0.113.9', user_agent_hash='abcd1234abcd1234')
    return SimpleNamespace(correlation_id=correlation_id, request_id='req-1', actor=actor, method='POST',
                           path='/pipeline', session_id='sess-0001-aaaa', started_at=0.0,
                           account_id=account_id, region=region)


class Clock:
    """Deterministic clock; every call moves forward one second so event sort keys are distinct."""

    def __init__(self, start=1_790_000_000.0):
        self.now = start

    def __call__(self):
        self.now += 1.0
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def ddb():
    with mock_aws():
        resource = boto3.resource('dynamodb', region_name='us-east-1')
        resource.create_table(
            TableName=TABLE_NAME,
            BillingMode='PAY_PER_REQUEST',
            KeySchema=[{'AttributeName': 'pk', 'KeyType': 'HASH'}, {'AttributeName': 'sk', 'KeyType': 'RANGE'}],
            AttributeDefinitions=[{'AttributeName': name, 'AttributeType': 'S'}
                                  for name in ('pk', 'sk', 'gsi1pk', 'gsi1sk', 'gsi2pk', 'gsi2sk')],
            GlobalSecondaryIndexes=[
                {'IndexName': 'actor-time',
                 'KeySchema': [{'AttributeName': 'gsi1pk', 'KeyType': 'HASH'}, {'AttributeName': 'gsi1sk', 'KeyType': 'RANGE'}],
                 'Projection': {'ProjectionType': 'ALL'}},
                {'IndexName': 'corr',
                 'KeySchema': [{'AttributeName': 'gsi2pk', 'KeyType': 'HASH'}, {'AttributeName': 'gsi2sk', 'KeyType': 'RANGE'}],
                 'Projection': {'ProjectionType': 'ALL'}},
            ])
        yield resource


@pytest.fixture
def table(ddb):
    return ddb.Table(TABLE_NAME)


@pytest.fixture
def writer(ddb, clock):
    from src.audit.writer import AuditWriter
    return AuditWriter(table_name=TABLE_NAME, ddb_resource=ddb, clock=clock)


@pytest.fixture
def reader(ddb, clock):
    from src.audit.reader import AuditReader
    return AuditReader(table_name=TABLE_NAME, ddb_resource=ddb, clock=clock)
