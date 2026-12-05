# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudWatch usage lookups for quotas, plus the plug-in usage providers that take precedence."""

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from accounts.factory import get_client_factory
from plugins.registry import PluginRegistry
from usage_units import usage_scale
from ._common import to_float

logger = logging.getLogger(__name__)

Series = List[Tuple[datetime, float]]
MAX_QUERIES_PER_CALL = 500


def normalize_dimensions(usage_metric: dict) -> list:
    """Service Quotas returns MetricDimensions as a dict; accept the list form too."""
    dims = usage_metric.get('MetricDimensions') or {}
    if isinstance(dims, dict):
        return [{'Name': k, 'Value': v} for k, v in dims.items()]
    if isinstance(dims, list):
        return [{'Name': d['Name'], 'Value': d['Value']} for d in dims
                if isinstance(d, dict) and 'Name' in d and 'Value' in d]
    return []


def _query(query_id: str, usage_metric: dict, period: int) -> dict:
    return {
        'Id': query_id,
        'MetricStat': {
            'Metric': {'Namespace': usage_metric['MetricNamespace'], 'MetricName': usage_metric['MetricName'],
                       'Dimensions': normalize_dimensions(usage_metric)},
            'Period': period,
            'Stat': usage_metric.get('MetricStatisticRecommendation') or 'Maximum',
        },
        'ReturnData': True,
    }


def fetch_series(cw, usage_metrics: Dict[str, dict], *, start: datetime, end: datetime, period: int,
                 deadline: Optional[float] = None) -> Dict[str, Series]:
    """Batched GetMetricData: one call per 500 metrics instead of one per quota.

    Keys of the result are the keys of `usage_metrics`; a key with no datapoints maps to [].
    Stops early (returning what it has) when the monotonic `deadline` passes.
    """
    keys = list(usage_metrics)
    series: Dict[str, Series] = {k: [] for k in keys}
    for offset in range(0, len(keys), MAX_QUERIES_PER_CALL):
        chunk = keys[offset:offset + MAX_QUERIES_PER_CALL]
        ids = {f'q{i}': k for i, k in enumerate(chunk)}
        queries = [_query(qid, usage_metrics[k], period) for qid, k in ids.items()]
        token = None
        while True:
            if deadline is not None and time.monotonic() > deadline:
                return series
            kwargs: Dict[str, Any] = {'MetricDataQueries': queries, 'StartTime': start, 'EndTime': end,
                                      'ScanBy': 'TimestampAscending'}
            if token:
                kwargs['NextToken'] = token
            page = cw.get_metric_data(**kwargs)
            for result in page.get('MetricDataResults', []):
                key = ids.get(result.get('Id'))
                if key is not None:
                    series[key].extend(zip(result.get('Timestamps', []), (float(v) for v in result.get('Values', [])), strict=False))
            token = page.get('NextToken')
            if not token:
                break
    for points in series.values():
        points.sort(key=lambda p: p[0])
    return series


def recent_window(hours: int) -> Tuple[datetime, datetime]:
    end = datetime.now(timezone.utc)
    return end - timedelta(hours=hours), end


# -- plug-in usage providers -------------------------------------------------

_providers: Optional[list] = None


def usage_providers() -> list:
    """Usage providers from the plug-in registry; empty when plug-ins are absent or broken."""
    global _providers
    if _providers is None:
        try:
            _providers = list(PluginRegistry.shared().usage_providers())
        except Exception as exc:  # a broken plug-in layer must never break a scan
            logger.warning('Usage providers unavailable: %s', type(exc).__name__)
            _providers = []
    return _providers


def reset_usage_providers() -> None:
    global _providers
    _providers = None


def provider_usage(service_code: str, quota: dict, *, account_id: str, region: str,
                   factory: Any = None) -> Optional[Tuple[float, str]]:
    """First usable sample from a plug-in provider as (value, source), else None.

    `factory` defaults to the process-wide client factory; the pipeline passes the one it was given.
    """
    for provider in usage_providers():
        try:
            if not provider.supports(service_code, quota):
                continue
            sample = provider.get_usage(factory or get_client_factory(), account_id=account_id, region=region,
                                        service_code=service_code, quota=quota)
        except Exception as exc:
            logger.warning('Usage provider %s failed: %s', getattr(provider, 'name', '?'), type(exc).__name__)
            continue
        value = to_float(getattr(sample, 'value', None)) if sample is not None else None
        if value is not None:
            return value, f'plugin:{getattr(sample, "source", "") or getattr(provider, "name", "")}'
    return None


def current_usage(cw, service_code: str, quota: dict, *, account_id: str, region: str,
                  hours: int = 6) -> Optional[Tuple[float, str]]:
    """Latest usage for one quota as (value, source), or None when no source has data."""
    found = provider_usage(service_code, quota, account_id=account_id, region=region)
    if found:
        return found
    usage_metric = quota.get('UsageMetric')
    if not usage_metric:
        return None
    start, end = recent_window(hours)
    points = fetch_series(cw, {'q': usage_metric}, start=start, end=end, period=3600)['q']
    return (points[-1][1] * usage_scale(quota, 3600), 'cloudwatch') if points else None


def slim_quota(service_code: str, quota: dict) -> dict:
    """Only the fields the tools use, so cached lists stay small."""
    out = {
        'ServiceCode': service_code,
        'QuotaCode': quota.get('QuotaCode', ''),
        'QuotaName': quota.get('QuotaName', ''),
        'Value': to_float(quota.get('Value')),
        'Adjustable': bool(quota.get('Adjustable', False)),
        'GlobalQuota': bool(quota.get('GlobalQuota', False)),
        'Unit': quota.get('Unit', ''),
    }
    if quota.get('Period'):
        out['Period'] = {k: quota['Period'][k] for k in ('PeriodValue', 'PeriodUnit') if k in quota['Period']}
    if quota.get('UsageMetric'):
        out['UsageMetric'] = {k: quota['UsageMetric'][k] for k in
                              ('MetricNamespace', 'MetricName', 'MetricDimensions', 'MetricStatisticRecommendation')
                              if k in quota['UsageMetric']}
    return out
