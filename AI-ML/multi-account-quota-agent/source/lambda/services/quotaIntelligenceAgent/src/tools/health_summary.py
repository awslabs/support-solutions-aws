# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: quota_health_summary, the one-call answer to "what should I worry about today?"."""

import logging
from datetime import datetime, timezone
from typing import List, Optional

from strands import tool

from ._common import account_guard, client, dumps, error_entry, target, to_float
from .live_quota_scanner import default_services, scan_quotas

logger = logging.getLogger(__name__)

GROWTH_DAYS = 7
HIGH_GROWTH_PCT = 50.0
MAX_PENDING = 50


def _pending_requests(sq) -> List[dict]:
    pending = []
    paginator = sq.get_paginator('list_requested_service_quota_change_history')
    for page in paginator.paginate(Status='PENDING', PaginationConfig={'MaxItems': MAX_PENDING}):
        for r in page.get('RequestedQuotas', []):
            created = r.get('Created')
            pending.append({
                'service': r.get('ServiceCode'), 'quota_name': r.get('QuotaName', ''),
                'requested_value': to_float(r.get('DesiredValue')),
                'created': created.isoformat() if hasattr(created, 'isoformat') else str(created or ''),
                'status': r.get('Status'),
            })
    return pending


def _growth(series: dict, rows: List[dict]) -> List[dict]:
    by_key = {(r['service'], r['quota_code']): r for r in rows}
    out = []
    for key, points in series.items():
        if len(points) < 2 or key not in by_key or points[0][1] <= 0:
            continue
        first, last = points[0][1], points[-1][1]
        out.append({'service': key[0], 'quota_name': by_key[key]['quota_name'][:60],
                    'growth_abs': round(last - first, 4), 'growth_pct': round((last - first) / first * 100, 2),
                    'utilization_pct': by_key[key]['utilization_pct']})
    out.sort(key=lambda g: g['growth_pct'], reverse=True)
    return out


@tool
@account_guard
def quota_health_summary(
    services: Optional[List[str]] = None,
    threshold_pct: float = 50.0,
    account_id: str = '',
    region: str = '',
) -> str:
    """One-call quota health rollup for an account and region.

    Args:
        services: Service codes to include; empty means the default service set.
        threshold_pct: Quotas at or above this utilization count as at risk. Default 50.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region; empty means the account's default region.

    Returns:
        JSON with severity (HEALTHY, WARNING, CRITICAL), the top 10 at-risk quotas, pending
        increase requests, the fastest 7-day growth and plain-language insights.
    """
    threshold = to_float(threshold_pct)
    if threshold is None:
        threshold = 50.0
    view, region = target(account_id, region)
    scan = scan_quotas(account_id=view.account_id, region=region, services=services or default_services(),
                       threshold_pct=0, history_hours=GROWTH_DAYS * 24, period=86400, keep_series=True)
    at_risk = [r for r in scan['rows'] if r['utilization_pct'] >= threshold]
    errors = list(scan['errors'])
    pending: List[dict] = []
    try:
        pending = _pending_requests(client('service-quotas', view.account_id, region))
    except Exception as exc:
        errors.append(error_entry(exc, phase='pending_increases'))

    critical = sum(1 for q in at_risk if q['utilization_pct'] >= 90)
    warn = sum(1 for q in at_risk if 80 <= q['utilization_pct'] < 90)
    growth = _growth(scan['series'], scan['rows'])
    high_growth = [g for g in growth if g['growth_pct'] >= HIGH_GROWTH_PCT]
    insights = []
    if critical:
        insights.append(f'{critical} quota(s) at 90% or more: immediate action required.')
    if warn:
        insights.append(f'{warn} quota(s) at 80-89%: schedule increase requests.')
    if pending:
        insights.append(f'{len(pending)} increase request(s) pending.')
    if high_growth:
        insights.append(f'{len(high_growth[:3])} quota(s) grew more than {HIGH_GROWTH_PCT:.0f}% over {GROWTH_DAYS} days.')
    if not insights:
        insights.append('No quotas above the threshold.')
    if errors:
        insights.append(f'{len(errors)} lookup(s) failed or timed out; the summary may be incomplete.')
    return dumps({
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'severity': 'CRITICAL' if critical else ('WARNING' if warn else 'HEALTHY'),
        'top_at_risk_quotas': at_risk[:10], 'pending_increase_requests': pending,
        'recent_high_growth': growth[:5],
        'counts': {'critical': critical, 'warn': warn, 'pending_requests': len(pending)},
        'actionable_insights': insights, 'errors': errors[:10], 'complete': not errors,
        'data_state': 'FRESH', 'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
