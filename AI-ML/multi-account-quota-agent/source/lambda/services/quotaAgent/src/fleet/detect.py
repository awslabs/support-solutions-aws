# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Detect step of the fleet scan: find quotas at or above the warning threshold.

Utilization comes from the quota's own usage metric (batched GetMetricData) or, for
quotas without one, from the first usage-provider plug-in that supports it.

Besides the findings (`candidates`, WARN and ERROR only) a scan can report every measured quota at or above a lower level
(`observed`, for the workload dashboards) and how much of the service could be measured at all: a service whose quotas
publish no usage data is visible as such instead of looking healthy.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from plugins.base import UsageSample
from tools.live_quota_scanner import list_quotas
from usage_units import usage_scale

logger = logging.getLogger(__name__)

WARN_PCT = 80.0
ERROR_PCT = 90.0
METRIC_PERIOD_SECONDS = 300
METRIC_WINDOW = timedelta(hours=3)
METRIC_QUERIES_PER_CALL = 500
LIST_BUDGET_SECONDS = 600  # per service; the scanner Lambda runs for up to 15 minutes


def severity_for(utilization: float) -> Optional[str]:
    """The severity rules shared with the pipeline: ERROR from 90 percent, WARN from 80."""
    if utilization >= ERROR_PCT:
        return 'ERROR'
    if utilization >= WARN_PCT:
        return 'WARN'
    return None


@dataclass(frozen=True)
class Candidate:
    severity: str
    service_code: str
    quota_code: str
    quota_name: str
    usage: float
    limit: float
    utilization: float
    unit: str
    source: str
    usage_metric: Optional[dict] = None
    period: Optional[dict] = None  # the Period of a rate quota (PeriodValue, PeriodUnit), else None
    adjustable: bool = False


@dataclass
class ServiceScan:
    quotas_inspected: int = 0
    candidates: List[Candidate] = field(default_factory=list)
    # Every measured quota at or above `observe_pct` (severity WATCH below the warning level); empty without one.
    observed: List[Candidate] = field(default_factory=list)
    quotas_with_usage_source: int = 0   # quotas that have a usage metric or a plug-in that supports them ("trackable")
    quotas_measured: int = 0            # trackable quotas for which a usage value was actually read
    metric_queries: int = 0             # usage-metric series read from CloudWatch (one per quota with a usage metric)


def normalize_dimensions(usage_metric: dict) -> List[dict]:
    """Service Quotas returns MetricDimensions as a map; CloudWatch wants Name/Value pairs."""
    return [{'Name': k, 'Value': v} for k, v in usage_metric.get('MetricDimensions', {}).items()]


def metric_stat(usage_metric: dict, period: int) -> dict:
    return {
        'Metric': {'Namespace': usage_metric['MetricNamespace'], 'MetricName': usage_metric['MetricName'],
                   'Dimensions': normalize_dimensions(usage_metric)},
        'Period': period,
        'Stat': usage_metric.get('MetricStatisticRecommendation', 'Maximum'),
    }


def scan_service(factory: Any, providers: Sequence[Any], *, client_account: str, account_id: str,
                 region: str, service_code: str, now: Optional[datetime] = None,
                 observe_pct: Optional[float] = None, deadline: Optional[float] = None) -> ServiceScan:
    """Scan one service in one account and Region.

    `client_account` is what the factory expects ('' for the hub); `account_id` is the real id
    handed to usage providers and reports. With `observe_pct` the scan also keeps every measured quota at or above that
    level in `observed`; `candidates` is unchanged (WARN and ERROR only).

    `deadline` is a time.monotonic() value that comes from the clock of the caller (what the Lambda has left, minus the steps
    that follow the detection). The listing, the CloudWatch reads and the plug-in reads check it between their calls and
    give up with a TimeoutError, so a unit that started shortly before the end of the time cannot outlive the function.
    """
    scan = ServiceScan()
    quotas_client = factory.client('service-quotas', account_id=client_account, region=region)
    # The scheduled scan has no 29 s gateway window, so it can list the services that are too big for an interactive
    # call (Bedrock lists over a thousand quotas). The lists go to the shared cache that chat and pipeline runs read.
    list_deadline = time.monotonic() + LIST_BUDGET_SECONDS
    if deadline is not None:
        list_deadline = min(list_deadline, deadline)
    listed, _state = list_quotas(quotas_client, client_account or 'self', region, service_code, list_deadline, refresh=True)
    quotas = [q for q in listed if (q.get('Value') or 0) > 0]
    scan.quotas_inspected = len(quotas)

    with_metric = [q for q in quotas if q.get('UsageMetric')]
    without_metric = [q for q in quotas if not q.get('UsageMetric')]
    scan.metric_queries = len(with_metric)
    scan.quotas_with_usage_source = len(with_metric)
    if with_metric:
        cloudwatch = factory.client('cloudwatch', account_id=client_account, region=region)
        latest = _latest_values(cloudwatch, with_metric, now or datetime.now(timezone.utc), deadline)
        for quota in with_metric:
            value = latest.get(quota['QuotaCode'])
            if value is not None:
                scan.quotas_measured += 1
                _add_candidate(scan, service_code, quota, value * usage_scale(quota, METRIC_PERIOD_SECONDS), 'count',
                               'service_quotas_usage_metric', observe_pct)

    for quota in without_metric:
        provider = _supporting_provider(providers, service_code, quota)
        if provider is None:
            continue
        _check_deadline(deadline)
        scan.quotas_with_usage_source += 1
        sample = provider.get_usage(factory, account_id=client_account, region=region, service_code=service_code,
                                    quota=quota)
        if sample is not None:
            scan.quotas_measured += 1
            _add_candidate(scan, service_code, quota, sample.value, sample.unit, sample.source, observe_pct)
    return scan


def _add_candidate(scan: ServiceScan, service_code: str, quota: dict, usage: float, unit: str,
                   source: str, observe_pct: Optional[float] = None) -> None:
    limit = float(quota['Value'])
    utilization = round(usage / limit * 100, 2)
    severity = severity_for(utilization)
    watched = observe_pct is not None and utilization >= observe_pct
    if severity is None and not watched:
        return
    candidate = Candidate(
        severity=severity or 'WATCH', service_code=service_code, quota_code=quota['QuotaCode'],
        quota_name=quota.get('QuotaName', quota['QuotaCode']), usage=float(usage), limit=limit,
        utilization=utilization, unit=unit, source=source, usage_metric=quota.get('UsageMetric'),
        period=quota.get('Period'), adjustable=bool(quota.get('Adjustable', False)))
    if watched:
        scan.observed.append(candidate)
    if severity is not None:
        scan.candidates.append(candidate)


def _supporting_provider(providers: Sequence[Any], service_code: str, quota: dict) -> Optional[Any]:
    """The first usage provider that supports the quota (the one whose answer counts), or None."""
    for provider in providers:
        if provider.supports(service_code, quota):
            return provider
    return None


def _provider_usage(providers: Sequence[Any], factory: Any, *, account_id: str, region: str,
                    service_code: str, quota: dict) -> Optional[UsageSample]:
    provider = _supporting_provider(providers, service_code, quota)
    if provider is None:
        return None
    return provider.get_usage(factory, account_id=account_id, region=region, service_code=service_code, quota=quota)


def _check_deadline(deadline: Optional[float]) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError('time budget exceeded while scanning a service')


def _latest_values(cloudwatch: Any, quotas: List[dict], end: datetime, deadline: Optional[float] = None) -> Dict[str, float]:
    """Most recent datapoint of each quota's usage metric, batched into GetMetricData calls."""
    latest: Dict[str, float] = {}
    for start in range(0, len(quotas), METRIC_QUERIES_PER_CALL):
        batch = quotas[start:start + METRIC_QUERIES_PER_CALL]
        queries = [{'Id': f'q{i}', 'MetricStat': metric_stat(q['UsageMetric'], METRIC_PERIOD_SECONDS),
                    'ReturnData': True} for i, q in enumerate(batch)]
        token: Optional[str] = None
        while True:
            kwargs = {'MetricDataQueries': queries, 'StartTime': end - METRIC_WINDOW, 'EndTime': end,
                      'ScanBy': 'TimestampDescending'}
            if token:
                kwargs['NextToken'] = token
            _check_deadline(deadline)
            response = cloudwatch.get_metric_data(**kwargs)
            for result in response.get('MetricDataResults', []):
                values = result.get('Values') or []
                if values:
                    code = batch[int(result['Id'][1:])]['QuotaCode']
                    latest.setdefault(code, float(values[0]))
            token = response.get('NextToken')
            if not token:
                break
    return latest
