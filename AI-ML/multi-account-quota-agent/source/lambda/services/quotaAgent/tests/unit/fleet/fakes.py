# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Hand-written fakes for the fleet scanner tests (thread-safe, unlike botocore Stubber queues)."""

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Dict, List

from src.plugins import NotifyResult, UsageSample

HUB = '111122223333'
SPOKE = '444455556666'


def quota(code, value=100.0, name=None, metric=None, adjustable=True):
    item = {'QuotaCode': code, 'QuotaName': name or f'Quota {code}', 'Value': value, 'Adjustable': adjustable}
    if metric:
        item['UsageMetric'] = {'MetricNamespace': 'AWS/Usage', 'MetricName': metric,
                               'MetricDimensions': {'Service': 'x', 'Type': 'Resource'},
                               'MetricStatisticRecommendation': 'Maximum'}
    return item


class FakePaginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **kwargs):
        return iter(self._pages(kwargs))


class FakeQuotasClient:
    def __init__(self, world, key):
        self._world, self._key = world, key

    def list_service_quotas(self, ServiceCode, MaxResults=100, NextToken=None):
        self._world.listed.append(self._key + (ServiceCode,))
        outcome = self._world.quotas.get(self._key + (ServiceCode,), [])
        if isinstance(outcome, Exception):
            raise outcome
        return {'Quotas': outcome}

    def get_paginator(self, name):
        assert name == 'list_service_quotas'

        def pages(kwargs):
            service = kwargs['ServiceCode']
            self._world.listed.append(self._key + (service,))
            outcome = self._world.quotas.get(self._key + (service,), [])
            if isinstance(outcome, Exception):
                raise outcome
            return [{'Quotas': outcome}]

        return FakePaginator(pages)


class FakeCloudWatchClient:
    def __init__(self, world):
        self._world = world

    def get_metric_data(self, **kwargs):
        history = kwargs.get('ScanBy') == 'TimestampAscending'
        results = []
        for query in kwargs['MetricDataQueries']:
            name = query['MetricStat']['Metric']['MetricName']
            values = self._world.history.get(name) if history else self._world.current.get(name)
            results.append({'Id': query['Id'], 'Values': list(values) if values else [], 'Timestamps': []})
        self._world.metric_calls.append(kwargs)
        return {'MetricDataResults': results}


class FakeDynamoDb:
    pass


class World:
    """The AWS data the fake factory serves: quotas per (account, region, service), usage per metric name."""

    def __init__(self):
        self.quotas: Dict[tuple, object] = {}
        self.current: Dict[str, List[float]] = {}
        self.history: Dict[str, List[float]] = {}
        self.listed: List[tuple] = []
        self.metric_calls: List[dict] = []
        self.accounts: List[SimpleNamespace] = [hub_view(), spoke_view()]


def hub_view(regions=('us-east-1',)):
    return SimpleNamespace(account_id=HUB, alias='this account', role_arn='', regions=list(regions),
                           status='active')


def spoke_view(account_id=SPOKE, status='active', regions=('us-east-1',), alias='prod', org='', ou_path=()):
    return SimpleNamespace(account_id=account_id, alias=alias,
                           role_arn=f'arn:aws:iam::{account_id}:role/MultiAccountQuotaAgentSpokeRole',
                           regions=list(regions), status=status, org_id=org, ou_path=tuple(ou_path))


def registry_for(world):
    """The account registry the workload scan resolves selectors against: the non-hub accounts of the world."""
    from accounts.models import SOURCE_ORG, AccountView
    from tests.unit.workloads.selection_fake import FakeRegistry
    views = [AccountView(account_id=v.account_id, alias=v.alias, role_arn=v.role_arn, regions=tuple(v.regions),
                         status=v.status, org_id=getattr(v, 'org_id', ''), ou_path=tuple(getattr(v, 'ou_path', ())),
                         ou_id=(getattr(v, 'ou_path', ()) or ('',))[-1], source=SOURCE_ORG if getattr(v, 'org_id', '') else '')
             for v in world.accounts if v.role_arn]
    return FakeRegistry(views)


class FakeFactory:
    def __init__(self, world):
        self.world = world
        self.contexts_seen = []

    def accounts_for_ctx(self, ctx):
        self.contexts_seen.append(ctx)
        return list(self.world.accounts)

    @property
    def registry(self):
        return registry_for(self.world)

    def client(self, service, *, account_id='', region=''):
        if service == 'service-quotas':
            return FakeQuotasClient(self.world, (account_id, region))
        if service == 'cloudwatch':
            return FakeCloudWatchClient(self.world)
        raise AssertionError(f'unexpected client {service}')


@dataclass
class FakeAdmission:
    allowed: bool
    reason: str = 'admitted'


class FakeDeduper:
    def __init__(self, decisions=None, raises=None, held=(), last_admitted=None, look_raises=None, slots=None):
        self.decisions = decisions or {}
        self.raises = raises
        self.calls = []
        self.held = set(held)                         # quota codes whose cooldown is running
        self.last_admitted = last_admitted or {}      # quota code -> epoch seconds of its last announcement
        self.look_raises = look_raises
        self.looks = []
        if slots is not None:
            self.slots = slots                        # what the day's counter still allows (omitted: the fake cannot say)
            self.daily_slots_left = lambda: self.slots

    def cooldown_states(self, findings):
        from src.dedupe import CooldownState
        findings = list(findings)
        self.looks.append(len(findings))
        if self.look_raises:
            raise self.look_raises
        return {f[:4]: CooldownState(held=f[3] in self.held, last_admitted=self.last_admitted.get(f[3], 0))
                for f in findings}

    def admit(self, account_id, region, service_code, quota_code, severity):
        self.calls.append((account_id, region, service_code, quota_code, severity))
        if self.raises:
            raise self.raises
        return self.decisions.get(quota_code, FakeAdmission(True))

    def release(self, account_id, region, service_code, quota_code):
        self.released = getattr(self, 'released', [])
        self.released.append((account_id, region, service_code, quota_code))


class FakeAudit:
    def __init__(self):
        self.events = []

    def record(self, ctx, action, **kwargs):
        self.events.append((action, kwargs))
        return 'event-id'

    def of(self, action):
        return [kwargs for name, kwargs in self.events if name == action]


class FakeBudget:
    def __init__(self, grants):
        self.grants = list(grants)
        self.calls = 0
        self.refunds = 0

    def try_consume(self):
        self.calls += 1
        return self.grants.pop(0) if self.grants else False

    def refund(self):
        self.refunds += 1


class RecordingSummarizer:
    def __init__(self, text='Model summary.', raises=None):
        self.text, self.raises, self.calls = text, raises, []

    def summarize(self, findings):
        from src.fleet.summary import SummaryResult
        self.calls.append(list(findings))
        if self.raises:
            raise self.raises
        return SummaryResult(text=self.text, model_id='test-model', input_tokens=120, output_tokens=40)


class RecordingNotifier:
    """Third-party notifier loaded through module:path:Class; deliveries land in DELIVERIES."""
    DELIVERIES: List[tuple] = []
    id = 'recording'
    name = 'recording'
    version = '1.0.0'
    kind = 'notifier'
    required_iam: list = []

    def __init__(self, settings):
        pass

    def healthcheck(self):
        return None

    def notify(self, findings, summary):
        RecordingNotifier.DELIVERIES.append((list(findings), summary))
        return NotifyResult('recording', True, 'ok')


class ExplodingNotifier(RecordingNotifier):
    id = 'exploding'
    name = 'exploding'

    def notify(self, findings, summary):
        raise ConnectionError('webhook down')


class FakeBedrockProvider:
    id = 'fake_bedrock'
    name = 'fake_bedrock'
    version = '1.0.0'
    kind = 'usage_provider'
    required_iam: list = []

    def __init__(self, settings):
        pass

    def healthcheck(self):
        return None

    def supports(self, service_code, quota):
        return service_code == 'bedrock'

    def get_usage(self, factory, *, account_id, region, service_code, quota):
        return UsageSample(value=quota['Value'] * 0.95, unit='tokens/minute', period_seconds=60,
                           source='bedrock_cloudwatch')
