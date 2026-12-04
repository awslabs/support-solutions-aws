# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Bedrock usage provider.

Service Quotas has no usage metric for the Bedrock tokens-per-minute and
requests-per-minute quotas, so utilization is derived from the AWS/Bedrock
CloudWatch metrics (InputTokenCount, OutputTokenCount, Invocations) of the
model the quota names. The value reported is the busiest single minute of the
last hour, because these quotas throttle on the peak minute, not the average.

Limitations: the model in the quota name is matched to the metric ModelId by
name tokens; a quota whose model cannot be matched returns no sample. Tokens are
counted as input plus output, without the output-token burndown multiplier that
some models apply when Bedrock enforces the quota.
"""

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set

from ..base import KIND_USAGE_PROVIDER, UsageSample

SOURCE = 'bedrock_cloudwatch'
NAMESPACE = 'AWS/Bedrock'
PERIOD_SECONDS = 60
WINDOW = timedelta(hours=1)
MAX_MODELS_PER_QUOTA = 10
MODEL_LIST_TTL_SECONDS = 300.0

_QUOTA_RE = re.compile(r'\b(tokens|requests) per minute for (.+)$', re.IGNORECASE)
_TOKEN_RE = re.compile(r'[a-z0-9]+')


def _quota_name(quota: dict) -> str:
    return str(quota.get('QuotaName') or quota.get('quota_name') or '')


def _tokens(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


def _scope(quota_name: str) -> str:
    lowered = quota_name.lower()
    if 'global' in lowered:
        return 'global'
    if 'cross-region' in lowered or 'cross region' in lowered:
        return 'geo'
    return 'regional'


def _model_scope(model_id: str) -> str:
    """The quota scope a CloudWatch ModelId belongs to: global, geo (any geography prefix) or regional."""
    from agent.model_capabilities import routing_of   # imported here: the agent package imports the plug-in registry
    return {'global': 'global', 'geographic': 'geo'}.get(routing_of(model_id), 'regional')


def model_matches(model_name_tokens: List[str], model_id: str) -> bool:
    """True when the quota's model name denotes this CloudWatch ModelId.

    The name tokens must appear contiguously in the id (dates dropped), must not be a
    prefix of a longer version ("Sonnet 4" is not "Sonnet 4.5"), and an unversioned
    name does not claim a later "-v2" model.
    """
    from agent.model_capabilities import GEO_RE
    ids = [t for t in _tokens(GEO_RE.sub('', model_id, count=1)) if not (len(t) == 8 and t.isdigit())]
    size = len(model_name_tokens)
    if not size:
        return False
    for start in range(len(ids) - size + 1):
        if ids[start:start + size] != model_name_tokens:
            continue
        following = ids[start + size] if start + size < len(ids) else ''
        last = model_name_tokens[-1]
        if last.isdigit() and following.isdigit():
            continue
        if not re.fullmatch(r'v\d+', last) and re.fullmatch(r'v([2-9]|\d{2,})', following):
            continue
        return True
    return False


class BedrockUsagePlugin:
    id = 'bedrock_usage'
    name = 'bedrock_usage'
    version = '1.0.0'
    kind = KIND_USAGE_PROVIDER

    def __init__(self, settings: Optional[Dict[str, Any]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._clock = clock
        self._now = now
        self._model_cache: Dict[tuple, tuple] = {}
        self.required_iam = [{
            'Sid': 'BedrockUsageMetrics',
            'Effect': 'Allow',
            'Action': ['cloudwatch:GetMetricData', 'cloudwatch:ListMetrics'],
            'Resource': '*',
        }]

    def healthcheck(self) -> None:
        """Nothing to verify locally: the provider only reads CloudWatch per request."""

    def supports(self, service_code: str, quota: dict) -> bool:
        return service_code == 'bedrock' and _QUOTA_RE.search(_quota_name(quota)) is not None

    def get_usage(self, factory: Any, *, account_id: str, region: str, service_code: str,
                  quota: dict) -> Optional[UsageSample]:
        match = _QUOTA_RE.search(_quota_name(quota))
        if service_code != 'bedrock' or match is None:
            return None
        measure = match.group(1).lower()
        name_tokens = _tokens(match.group(2))
        scope = _scope(_quota_name(quota))

        cloudwatch = factory.client('cloudwatch', account_id=account_id, region=region)
        model_ids = [m for m in self._model_ids(cloudwatch, account_id, region)
                     if _model_scope(m) == scope and model_matches(name_tokens, m)]
        if not model_ids:
            return None

        series = self._fetch_series(cloudwatch, model_ids[:MAX_MODELS_PER_QUOTA], measure)
        peak = max(series.values(), default=0.0)
        unit = 'tokens/minute' if measure == 'tokens' else 'requests/minute'
        return UsageSample(value=float(peak), unit=unit, period_seconds=PERIOD_SECONDS, source=SOURCE)

    def _model_ids(self, cloudwatch: Any, account_id: str, region: str) -> List[str]:
        key = (account_id, region)
        cached = self._model_cache.get(key)
        if cached and self._clock() - cached[0] < MODEL_LIST_TTL_SECONDS:
            return cached[1]
        found: Set[str] = set()
        paginator = cloudwatch.get_paginator('list_metrics')
        for page in paginator.paginate(Namespace=NAMESPACE, MetricName='Invocations'):
            for metric in page.get('Metrics', []):
                dimensions = metric.get('Dimensions', [])
                if len(dimensions) == 1 and dimensions[0]['Name'] == 'ModelId':
                    found.add(dimensions[0]['Value'])
        model_ids = sorted(found)
        self._model_cache[key] = (self._clock(), model_ids)
        return model_ids

    def _fetch_series(self, cloudwatch: Any, model_ids: List[str], measure: str) -> Dict[datetime, float]:
        """Per-minute totals summed over the models, keyed by minute."""
        end = self._now()
        queries: List[dict] = []
        for index, model_id in enumerate(model_ids):
            dimensions = [{'Name': 'ModelId', 'Value': model_id}]
            if measure == 'requests':
                queries.append(self._metric_query(f'q{index}', 'Invocations', dimensions, True))
            else:
                queries.append(self._metric_query(f'i{index}', 'InputTokenCount', dimensions, False))
                queries.append(self._metric_query(f'o{index}', 'OutputTokenCount', dimensions, False))
                queries.append({'Id': f'q{index}', 'Expression': f'FILL(i{index}, 0) + FILL(o{index}, 0)',
                                'Period': PERIOD_SECONDS, 'ReturnData': True})

        totals: Dict[datetime, float] = {}
        token: Optional[str] = None
        while True:
            kwargs = {'MetricDataQueries': queries, 'StartTime': end - WINDOW, 'EndTime': end}
            if token:
                kwargs['NextToken'] = token
            response = cloudwatch.get_metric_data(**kwargs)
            for result in response.get('MetricDataResults', []):
                if not result['Id'].startswith('q'):
                    continue
                for timestamp, value in zip(result.get('Timestamps', []), result.get('Values', []), strict=False):
                    totals[timestamp] = totals.get(timestamp, 0.0) + float(value)
            token = response.get('NextToken')
            if not token:
                return totals

    @staticmethod
    def _metric_query(query_id: str, metric: str, dimensions: List[dict], return_data: bool) -> dict:
        return {
            'Id': query_id,
            'MetricStat': {
                'Metric': {'Namespace': NAMESPACE, 'MetricName': metric, 'Dimensions': dimensions},
                'Period': PERIOD_SECONDS,
                'Stat': 'Sum',
            },
            'ReturnData': return_data,
        }


PLUGIN = BedrockUsagePlugin
