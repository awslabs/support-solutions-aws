# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Live quota scanning through the account/client factory.

scan_quotas() is the engine used by the scan tool, compare_accounts, fleet_overview and
quota_health_summary; the @tool functions below are thin wrappers.
"""

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from strands import tool

from catalog import default_service_codes

from . import _cache
from ._common import (
    account_guard, client, dumps, error_entry, error_json, run_parallel, severity, target, to_float, valid_codes,
)
from usage_units import usage_scale
from ._metrics import fetch_series, provider_usage, recent_window, slim_quota, usage_providers

logger = logging.getLogger(__name__)

# Longer than the fleet scan interval (every 3 hours by default), so the scheduled scan refreshes a list before it expires.
CACHE_SK = 'LIST2'  # LIST2: slim quotas carry the Period of rate quotas
QUOTA_LIST_TTL_SECONDS = int(os.environ.get('QUOTA_LIST_TTL_SECONDS', '14400') or 14400)
SCAN_WORKERS = 8
RESULT_LIMIT = 100
# Used only when neither SCAN_SERVICES nor the service catalog is available.
FALLBACK_SERVICES = (
    'ec2', 'vpc', 'ebs', 'elasticloadbalancing', 'rds', 'lambda', 'dynamodb', 'cloudformation', 'ecs', 'eks',
    'sagemaker', 'bedrock', 'apigateway', 'kinesis', 'sqs', 'sns', 'states', 'es', 'elasticache', 'route53',
    'logs', 'kms', 'secretsmanager',
)


def default_services() -> List[str]:
    configured = [s.strip() for s in os.environ.get('SCAN_SERVICES', '').split(',') if s.strip()]
    if configured:
        return configured
    return list(default_service_codes()) or list(FALLBACK_SERVICES)


# An interactive scan must leave room for two model calls inside the 29 s gateway window. A service whose list is not
# cached yet and takes longer than this (Bedrock lists over a thousand quotas) is reported as incomplete; the scheduled fleet
# scan has no such limit and fills the cache.
DEFAULT_SCAN_BUDGET_SECONDS = 12.0


def scan_budget_seconds() -> float:
    try:
        return float(os.environ.get('SCAN_BUDGET_SECONDS', DEFAULT_SCAN_BUDGET_SECONDS))
    except ValueError:
        return DEFAULT_SCAN_BUDGET_SECONDS


def _cache_key(account_id: str, region: str, service: str) -> str:
    return f'QUOTAS#{account_id}#{region}#{service}'


def list_quotas(sq, account_id: str, region: str, service: str,
                deadline: float, refresh: bool = False) -> Tuple[List[dict], str]:
    """All quotas of a service as (slim quotas, 'hit'|'miss'). Pages ListServiceQuotas within the budget.

    `refresh` skips the cached copy and replaces it: the scheduled scan uses it so that the lists interactive calls read
    are always younger than the schedule interval.
    """
    cached = None if refresh else _cache.get(_cache_key(account_id, region, service), CACHE_SK)
    if cached is not None:
        return cached, 'hit'
    quotas: List[dict] = []
    token = None
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError('time budget exceeded while listing quotas')
        kwargs: Dict[str, Any] = {'ServiceCode': service, 'MaxResults': 100}
        if token:
            kwargs['NextToken'] = token
        page = sq.list_service_quotas(**kwargs)
        quotas.extend(slim_quota(service, q) for q in page.get('Quotas', []))
        token = page.get('NextToken')
        if not token:
            break
    _cache.put(_cache_key(account_id, region, service), CACHE_SK, quotas, QUOTA_LIST_TTL_SECONDS)
    return quotas, 'miss'


def _row(account_id: str, region: str, service: str, quota: dict, usage: float, source: str) -> Optional[dict]:
    limit = quota.get('Value')
    if not limit or limit <= 0:
        return None
    pct = usage / limit * 100
    return {
        'account_id': account_id, 'region': region, 'service': service,
        'quota_name': quota['QuotaName'], 'quota_code': quota['QuotaCode'],
        'current_usage': round(usage, 4), 'limit': limit, 'utilization_pct': round(pct, 2),
        'status': severity(pct), 'adjustable': quota['Adjustable'], 'global_quota': quota['GlobalQuota'],
        'usage_source': source,
    }


def _scan_service(sq, cw, account_id: str, region: str, service: str, deadline: float,
                  history_hours: int = 6, period: int = 3600) -> dict:
    quotas, cache_state = list_quotas(sq, account_id, region, service, deadline)
    usage: Dict[str, Tuple[float, str]] = {}
    for quota in quotas:
        if time.monotonic() > deadline:
            break
        if usage_providers():
            found = provider_usage(service, quota, account_id=account_id, region=region)
            if found:
                usage[quota['QuotaCode']] = found
    pending = {q['QuotaCode']: q['UsageMetric'] for q in quotas
               if q.get('UsageMetric') and q['QuotaCode'] not in usage}
    series = {}
    if pending:
        start, end = recent_window(history_hours)
        series = fetch_series(cw, pending, start=start, end=end, period=period, deadline=deadline)
    rows, trends = [], {}
    by_code = {q['QuotaCode']: q for q in quotas}
    for code, (value, source) in usage.items():
        row = _row(account_id, region, service, by_code[code], value, source)
        if row:
            rows.append(row)
    for code, points in series.items():
        if not points:
            continue
        scale = usage_scale(by_code[code], period)
        points = [(stamp, value * scale) for stamp, value in points]
        row = _row(account_id, region, service, by_code[code], points[-1][1], 'cloudwatch')
        if row:
            rows.append(row)
            trends[code] = points
    return {'service': service, 'inspected': len(quotas), 'rows': rows, 'series': trends, 'cache': cache_state}


def scan_quotas(*, account_id: str = '', region: str = '', services: Optional[List[str]] = None,
                threshold_pct: float = 60.0, budget_seconds: Optional[float] = None,
                max_workers: int = SCAN_WORKERS, history_hours: int = 6, period: int = 3600,
                keep_series: bool = False) -> Dict[str, Any]:
    """Scan services in one account and region. Raises AccountAccessError for a bad target.

    Per-service failures and timeouts are reported in `errors` and `complete` is false; the rest still returns.
    """
    view, region = target(account_id, region)
    services = list(dict.fromkeys(services or default_services()))
    started = time.monotonic()
    deadline = started + (budget_seconds if budget_seconds is not None else scan_budget_seconds())
    sq = client('service-quotas', view.account_id, region)
    cw = client('cloudwatch', view.account_id, region)

    def one(service: str) -> dict:
        return _scan_service(sq, cw, view.account_id, region, service, deadline, history_hours, period)

    rows: List[dict] = []
    series: Dict[Tuple[str, str], list] = {}
    errors: List[dict] = []
    inspected = scanned = 0
    cache_hits = 0
    for service, result, error in run_parallel(one, services, max_workers=max_workers, deadline=deadline):
        if error is not None:
            errors.append(error_entry(error, service=service))
            continue
        scanned += 1
        inspected += result['inspected']
        cache_hits += result['cache'] == 'hit'
        rows.extend(result['rows'])
        if keep_series:
            series.update({(service, code): pts for code, pts in result['series'].items()})
    rows.sort(key=lambda r: r['utilization_pct'], reverse=True)
    out: Dict[str, Any] = {
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'services_requested': len(services), 'services_scanned': scanned, 'quotas_inspected': inspected,
        'max_utilization_pct': rows[0]['utilization_pct'] if rows else 0.0,
        'rows': [r for r in rows if r['utilization_pct'] >= threshold_pct],
        'errors': errors, 'complete': not errors,
        'quota_list_cache_hits': cache_hits, 'elapsed_seconds': round(time.monotonic() - started, 2),
    }
    if keep_series:
        out['series'] = series
    return out


@tool
@account_guard
def scan_live_quotas(
    service_code: str = '',
    threshold_pct: float = 60.0,
    account_id: str = '',
    region: str = '',
) -> str:
    """Scan live quota utilization and list quotas at or above a threshold.

    Reads Service Quotas and usage metrics when called. With no service_code it scans the default
    service set. Limits come from a list cached up to 4 hours by default; usage is read when the tool runs.

    Args:
        service_code: One service code such as ec2 or lambda; empty scans the default set.
        threshold_pct: Only return quotas at or above this utilization percent. Default 60.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region to scan; empty means the account's default region.

    Returns:
        JSON with quotas sorted by utilization, per-service errors, and complete=false if the
        time budget ran out before every service finished.
    """
    bad = valid_codes(service_code)
    if bad:
        return bad
    threshold = to_float(threshold_pct)
    if threshold is None or not 0 <= threshold <= 1000:
        return error_json('invalid_threshold', 'threshold_pct must be a number between 0 and 1000.')
    result = scan_quotas(account_id=account_id, region=region, services=[service_code] if service_code else None,
                         threshold_pct=threshold)
    rows = result.pop('rows')
    result.update({
        'threshold_pct': threshold, 'count': len(rows), 'quotas': rows[:RESULT_LIMIT],
        'truncated': len(rows) > RESULT_LIMIT, 'data_state': 'FRESH',
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
    return dumps(result)


@tool
@account_guard
def get_quota_history(
    service_code: str,
    quota_code: str,
    days: int = 7,
    account_id: str = '',
    region: str = '',
) -> str:
    """Get hourly usage history for one quota (for charts and trend analysis).

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        days: Days of history, 1 to 90. Default 7.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region; empty means the account's default region.

    Returns:
        JSON with ascending data_points, or an error if the quota has no usage metric.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    if not isinstance(days, int) or days < 1 or days > 90:
        return error_json('invalid_days', 'days must be between 1 and 90', data_points=[])
    view, region = target(account_id, region)
    sq = client('service-quotas', view.account_id, region)
    try:
        quota = slim_quota(service_code, sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota'])
    except Exception as exc:
        return dumps({**error_entry(exc), 'error': 'quota_lookup_failed', 'data_points': []})
    if not quota.get('UsageMetric'):
        return error_json('no_usage_metric', 'This quota does not publish a usage metric, so history is unavailable.',
                          limit=quota['Value'], data_points=[])
    cw = client('cloudwatch', view.account_id, region)
    start, end = recent_window(days * 24)
    scale = usage_scale(quota, 3600)
    points = [(stamp, value * scale) for stamp, value in fetch_series(cw, {'q': quota['UsageMetric']}, start=start, end=end, period=3600)['q']]
    return dumps({
        'account_id': view.account_id, 'region': region, 'service_code': service_code, 'quota_code': quota_code,
        'quota_name': quota['QuotaName'], 'limit': quota['Value'],
        'data_points': [{'timestamp': ts.isoformat(), 'value': v} for ts, v in points], 'count': len(points),
        'data_state': 'FRESH' if points else 'EMPTY',
    })
