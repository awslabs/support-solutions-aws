# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Hand-written AWS client fakes and a fake client factory for the tool tests."""

import threading
import time
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

from accounts import authz
from accounts.models import AccountAccessError, AccountNotFound, AccountView

HUB = '111111111111'
NOW = datetime.now(timezone.utc)


def client_error(code, operation='Op', message='denied'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, operation)


def usage_metric(service, resource, stat='Maximum'):
    return {'MetricNamespace': 'AWS/Usage', 'MetricName': 'ResourceCount',
            'MetricDimensions': {'Service': service, 'Resource': resource},
            'MetricStatisticRecommendation': stat}


def quota(code, name, value, service='ec2', metric=True, adjustable=True):
    out = {'ServiceCode': service, 'QuotaCode': code, 'QuotaName': name, 'Value': value, 'Adjustable': adjustable,
           'GlobalQuota': False, 'Unit': 'None'}
    if metric:
        out['UsageMetric'] = usage_metric(service.upper(), code)
    return out


def metric_key(um):
    return (um['MetricNamespace'], um['MetricName'], tuple(sorted(um['MetricDimensions'].items())))


def hourly(values, end=None):
    """Hourly (timestamp, value) pairs ending now, oldest first."""
    end = end or NOW
    return [(end - timedelta(hours=len(values) - 1 - i), float(v)) for i, v in enumerate(values)]


class FakeServiceQuotas:
    def __init__(self, quotas=None, page_size=2, delay=0.0, failing=None, pending=None):
        self.quotas = quotas or {}
        self.page_size, self.delay = page_size, delay
        self.failing = failing or {}
        self.pending = pending or []
        self.list_calls = []
        self._lock = threading.Lock()
        self.active = self.max_active = 0

    def list_service_quotas(self, ServiceCode, MaxResults=100, NextToken=None):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.list_calls.append(ServiceCode)
        try:
            if self.delay:
                time.sleep(self.delay)
            if ServiceCode in self.failing:
                raise self.failing[ServiceCode]
            items = self.quotas.get(ServiceCode, [])
            start = int(NextToken or 0)
            page = items[start:start + self.page_size]
            out = {'Quotas': [dict(q) for q in page]}
            if start + self.page_size < len(items):
                out['NextToken'] = str(start + self.page_size)
            return out
        finally:
            with self._lock:
                self.active -= 1

    def get_service_quota(self, ServiceCode, QuotaCode):
        for q in self.quotas.get(ServiceCode, []):
            if q['QuotaCode'] == QuotaCode:
                return {'Quota': dict(q)}
        raise client_error('NoSuchResourceException', 'GetServiceQuota', 'not found')

    def get_paginator(self, name):
        assert name == 'list_requested_service_quota_change_history'
        pending = self.pending

        class Paginator:
            def paginate(self, **kwargs):
                yield {'RequestedQuotas': pending}
        return Paginator()


class FakeCloudWatch:
    def __init__(self, series=None, fail=None):
        self.series = series or {}
        self.fail = fail
        self.calls = []

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, ScanBy='TimestampAscending', NextToken=None):
        self.calls.append(MetricDataQueries)
        if self.fail:
            raise self.fail
        results = []
        for query in MetricDataQueries:
            metric = query['MetricStat']['Metric']
            key = (metric['Namespace'], metric['MetricName'],
                   tuple(sorted((d['Name'], d['Value']) for d in metric['Dimensions'])))
            points = [p for p in self.series.get(key, []) if StartTime <= p[0] <= EndTime + timedelta(minutes=1)]
            results.append({'Id': query['Id'], 'Timestamps': [p[0] for p in reversed(points)],
                            'Values': [p[1] for p in reversed(points)], 'StatusCode': 'Complete'})
        return {'MetricDataResults': results}


class FakeFactory:
    default_region = 'us-east-1'

    def __init__(self, accounts=()):
        hub = AccountView(account_id=HUB, alias='this account', regions=('us-east-1',))
        self.views = {HUB: hub}
        for view in accounts:
            self.views[view.account_id] = view
        self.clients = {}
        self.denied = {}
        self.seen_actors = []
        self.calls = []

    def add_client(self, service, obj, account_id=HUB):
        self.clients[(account_id, service)] = obj

    def accounts_for_ctx(self, ctx):
        return list(self.views.values())

    def resolve(self, account_id='', region='', ctx=None):
        view = self.views.get(account_id or HUB)
        if view is None:
            raise AccountNotFound(account_id)
        region = region or view.regions[0]
        if not view.is_hub and region not in view.regions:
            raise AccountAccessError(view.account_id, f'Region {region} is not enabled for this account.')
        return view, region

    def client(self, service, *, account_id='', region=''):
        view, region = self.resolve(account_id, region)
        self.calls.append((service, view.account_id, region))
        self.seen_actors.append(getattr(getattr(authz.current_context(), 'actor', None), 'sub', None))
        if view.account_id in self.denied:
            raise self.denied[view.account_id]
        if service == 'dynamodb':
            return boto3.client('dynamodb', region_name='us-east-1')
        return self.clients[(view.account_id, service)]


def spoke(account_id, alias, regions=('us-east-1',)):
    return AccountView(account_id=account_id, alias=alias, role_arn=f'arn:aws:iam::{account_id}:role/R',
                       regions=tuple(regions))
