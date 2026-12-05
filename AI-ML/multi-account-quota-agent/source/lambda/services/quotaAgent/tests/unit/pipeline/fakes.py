# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fakes for the client factory and the AWS clients the pipeline uses."""

import threading
import time
from datetime import datetime, timedelta, timezone

HUB = '111122223333'
SPOKE_A = '444455556666'
SPOKE_B = '777788889999'


def quota(code, name, value, metric, adjustable=True):
    return {'QuotaCode': code, 'QuotaName': name, 'Value': value, 'Adjustable': adjustable,
            'UsageMetric': {'MetricNamespace': 'AWS/Usage', 'MetricName': metric,
                            'MetricDimensions': {'Service': 'x', 'Class': 'None'},
                            'MetricStatisticRecommendation': 'Maximum'}}


class Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        return iter(self.pages(kwargs))


class FakeSQ:
    """Service Quotas for one account and region. quotas maps service code to quota dicts."""

    def __init__(self, quotas, failing_services=()):
        self.quotas = quotas
        self.failing_services = set(failing_services)
        self.get_calls = []

    def get_paginator(self, name):
        assert name == 'list_service_quotas'

        def pages(kwargs):
            service = kwargs['ServiceCode']
            if service in self.failing_services:
                raise RuntimeError(f'cannot list {service}')
            return [{'Quotas': self.quotas.get(service, [])}]
        return Paginator(pages)

    def list_service_quotas(self, ServiceCode, MaxResults=100, NextToken=None):
        if ServiceCode in self.failing_services:
            raise RuntimeError(f'cannot list {ServiceCode}')
        return {'Quotas': self.quotas.get(ServiceCode, [])}

    def get_service_quota(self, ServiceCode, QuotaCode):
        self.get_calls.append((ServiceCode, QuotaCode))
        for item in self.quotas.get(ServiceCode, []):
            if item['QuotaCode'] == QuotaCode:
                return {'Quota': item}
        raise KeyError(QuotaCode)


class FakeCW:
    """CloudWatch: usage maps metric name to its latest value; history maps metric name to hourly values."""

    def __init__(self, usage, history=None, fail_history=()):
        self.usage = usage
        self.history = history or {}
        self.fail_history = set(fail_history)
        self.metric_data_calls = []

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, ScanBy, NextToken=None):
        self.metric_data_calls.append(len(MetricDataQueries))
        now = datetime.now(timezone.utc)
        results = []
        for query in MetricDataQueries:
            value = self.usage.get(query['MetricStat']['Metric']['MetricName'])
            if value is not None:
                results.append({'Id': query['Id'], 'Timestamps': [now - timedelta(hours=2), now - timedelta(hours=1)],
                                'Values': [value / 2, value]})
        return {'MetricDataResults': results}

    def get_metric_statistics(self, MetricName, **kwargs):
        if MetricName in self.fail_history:
            raise RuntimeError('history unavailable')
        start = datetime.now(timezone.utc) - timedelta(days=14)
        return {'Datapoints': [{'Timestamp': start + timedelta(hours=i), 'Maximum': v}
                               for i, v in enumerate(self.history.get(MetricName, []))]}


class FakeCT:
    def __init__(self, events=None, failing=()):
        self.events = events or {}
        self.failing = set(failing)
        self.calls = []

    def lookup_events(self, LookupAttributes, **kwargs):
        name = LookupAttributes[0]['AttributeValue']
        self.calls.append(name)
        if name in self.failing:
            raise RuntimeError('throttled')
        return {'Events': self.events.get(name, [])}


class AccountDenied(Exception):
    """An account-layer style error: a safe `reason` the pipeline may show to the caller."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class FakeFactory:
    """clients maps (account_id, region) to {'service-quotas': ..., 'cloudwatch': ..., 'cloudtrail': ...},
    or to an exception instance that client() raises."""

    def __init__(self, clients, context_probe=None, delay=0.0):
        self.clients = clients
        self.calls = []
        self.context_probe = context_probe
        self.seen_contexts = []
        self.delay = delay
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def client(self, service, *, account_id='', region=''):
        with self._lock:
            self.calls.append((service, account_id, region))
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.context_probe is not None:
                self.seen_contexts.append(self.context_probe.get())
            if self.delay:
                time.sleep(self.delay)
            entry = self.clients[(account_id, region)]
            if isinstance(entry, Exception):
                raise entry
            return entry[service]
        finally:
            with self._lock:
                self.active -= 1

    def accounts_called(self):
        return {(a, r) for _, a, r in self.calls}


class FakeAudit:
    def __init__(self):
        self.log = []

    def pipeline_start(self, ctx, pipeline_id, config):
        self.log.append(('start', 'META', config))

    def pipeline_step(self, ctx, pipeline_id, step, phase, payload=None, status=None):
        self.log.append((phase, step, status, payload))

    def record(self, *args, **kwargs):
        self.log.append(('record', args, kwargs))
        return 'event-id'

    def ends(self):
        return {step: (status, payload) for phase, step, status, payload in
                (e for e in self.log if e[0] == 'end')}

    def order(self):
        return [(e[0], e[1]) for e in self.log if e[0] in ('start', 'end')]
