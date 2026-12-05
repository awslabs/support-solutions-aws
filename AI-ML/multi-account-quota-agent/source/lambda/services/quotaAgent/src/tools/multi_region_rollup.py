# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: multi_region_rollup, one quota across the regions of an account."""

import logging
from datetime import datetime, timezone
from typing import List, Optional

from strands import tool

from catalog import default_regions
from ._common import account_guard, client, dumps, error_entry, run_parallel, target, valid_codes
from ._metrics import current_usage, slim_quota

logger = logging.getLogger(__name__)

ROLLUP_WORKERS = 8
# Used for the hub only when the service catalog cannot be loaded.
FALLBACK_REGIONS = [
    'us-east-1', 'us-east-2', 'us-west-1', 'us-west-2', 'eu-west-1', 'eu-west-2', 'eu-west-3',
    'eu-central-1', 'eu-north-1', 'ap-south-1', 'ap-southeast-1', 'ap-southeast-2', 'ap-northeast-1',
    'ca-central-1', 'sa-east-1',
]


def _default_regions(view) -> List[str]:
    if not view.is_hub:
        return list(view.regions)
    return list(default_regions()) or FALLBACK_REGIONS


def _scan_one_region(account_id: str, service_code: str, quota_code: str, region: str) -> dict:
    sq = client('service-quotas', account_id, region)
    quota = slim_quota(service_code, sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota'])
    limit = quota['Value'] or 0
    if not quota.get('UsageMetric'):
        return {'region': region, 'limit': limit, 'utilization_pct': None, 'note': 'no_usage_metric'}
    usage = current_usage(client('cloudwatch', account_id, region), service_code, quota,
                          account_id=account_id, region=region)
    if usage is None:
        return {'region': region, 'limit': limit, 'current_usage': 0, 'utilization_pct': 0, 'note': 'no_datapoints'}
    value, _ = usage
    return {'region': region, 'limit': limit, 'current_usage': round(value, 4),
            'utilization_pct': round(value / limit * 100, 2) if limit > 0 else 0,
            'adjustable': quota['Adjustable']}


@tool
@account_guard
def multi_region_rollup(
    service_code: str,
    quota_code: str,
    regions: Optional[List[str]] = None,
    account_id: str = '',
) -> str:
    """Compare one quota across the regions of an account and suggest rebalancing.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        regions: Regions to include; empty means the account's regions (hub: the catalog default regions).
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.

    Returns:
        JSON with per-region utilization, hottest and coldest region, totals, per-region errors
        and a rebalance recommendation when one region is hot and another idle.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    view, _ = target(account_id)
    regions = list(dict.fromkeys(regions or _default_regions(view)))

    outcomes = run_parallel(lambda r: _scan_one_region(view.account_id, service_code, quota_code, r), regions,
                            max_workers=ROLLUP_WORKERS)
    valid, errors = [], []
    for region, result, error in outcomes:
        if error is not None:
            errors.append(error_entry(error, region=region))
        elif result.get('utilization_pct') is None:
            errors.append({'region': region, 'error_type': result['note'], 'limit': result['limit']})
        else:
            valid.append(result)
    valid.sort(key=lambda r: r['utilization_pct'], reverse=True)

    hottest = valid[0] if valid else None
    coldest = valid[-1] if valid else None
    rebalance = None
    if hottest and coldest and hottest['utilization_pct'] >= 80 and coldest['utilization_pct'] < 30 \
            and hottest['region'] != coldest['region']:
        rebalance = (f"Consider shifting workload from {hottest['region']} ({hottest['utilization_pct']:.1f}%) "
                     f"to {coldest['region']} ({coldest['utilization_pct']:.1f}%) to relieve pressure "
                     'without an increase request.')
    return dumps({
        'account_id': view.account_id, 'account_alias': view.alias,
        'service_code': service_code, 'quota_code': quota_code,
        'regions_scanned': len(regions), 'regions_with_data': len(valid),
        'total_usage_across_regions': round(sum(r.get('current_usage', 0) for r in valid), 4),
        'avg_utilization_pct': round(sum(r['utilization_pct'] for r in valid) / len(valid), 2) if valid else 0,
        'hottest_region': hottest, 'coldest_region': coldest, 'per_region': valid, 'errors': errors,
        'rebalance_recommendation': rebalance,
        'data_state': 'FRESH' if valid else 'EMPTY', 'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
