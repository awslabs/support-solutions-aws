# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Botocore-Stubber-backed clients shared by the plug-in and fleet tests.

Stubbing real clients (instead of MagicMock) makes every request parameter validate
against the AWS API model, so a wrong parameter name fails the test.
"""

import boto3
from botocore.stub import Stubber

from src.plugins import Finding


class StubbedFactory:
    """Stands in for ClientFactory: client(service, account_id=, region=) returns a stubbed client."""

    def __init__(self):
        self.stubbers = {}
        self.clients = {}
        self.calls = []

    def add(self, service, region='us-east-1'):
        client = boto3.client(service, region_name=region)
        stubber = Stubber(client)
        stubber.activate()
        self.clients[service] = client
        self.stubbers[service] = stubber
        return stubber

    def client(self, service, *, account_id='', region=''):
        self.calls.append((service, account_id, region))
        return self.clients[service]

    def hub_client(self, service, region=''):
        self.calls.append((service, '', region))
        return self.clients[service]


def make_finding(**overrides):
    values = dict(severity='WARN', title='EC2 running On-Demand vCPUs', summary='summary',
                  account_id='111122223333', region='us-east-1', service_code='ec2',
                  quota_code='L-1216C47A', utilization=85.2, correlation_id='corr-0001-abcd')
    values.update(overrides)
    return Finding(**values)
