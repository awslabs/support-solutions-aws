# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: compare quota utilization across accounts with a live fan-out."""

import logging
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from strands import tool

from ._common import account_guard, client, dumps, error_entry, run_parallel, severity, valid_codes
from ._fanout import select, units_for, worker_split
from ._metrics import current_usage, slim_quota
from .live_quota_scanner import scan_budget_seconds, scan_quotas

logger = logging.getLogger(__name__)


def _one_quota(view, region: str, service_code: str, quota_code: str) -> Dict:
    sq = client('service-quotas', view.account_id, region)
    quota = slim_quota(service_code, sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota'])
    row = {'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
           'quota_name': quota['QuotaName'], 'limit': quota['Value'], 'utilization_pct': None}
    usage = current_usage(client('cloudwatch', view.account_id, region), service_code, quota,
                          account_id=view.account_id, region=region)
    if usage is None or not quota['Value']:
        return {**row, 'note': 'no_usage_data'}
    pct = usage[0] / quota['Value'] * 100
    return {**row, 'current_usage': round(usage[0], 4), 'utilization_pct': round(pct, 2), 'status': severity(pct)}


def _one_service(view, region: str, service_code: str, remaining: float, workers: int) -> Dict:
    scan = scan_quotas(account_id=view.account_id, region=region, services=[service_code], threshold_pct=0,
                       budget_seconds=remaining, max_workers=workers)
    if scan['errors'] and not scan['services_scanned']:
        raise RuntimeError(scan['errors'][0]['message'])
    rows = scan['rows']
    top = rows[0] if rows else None
    return {'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
            'utilization_pct': top['utilization_pct'] if top else None,
            'top_quota': {k: top[k] for k in ('quota_name', 'quota_code', 'current_usage', 'limit', 'status')}
            if top else None,
            'quotas_at_or_above_80_pct': sum(1 for r in rows if r['utilization_pct'] >= 80),
            'quotas_with_usage': len(rows), **({} if top else {'note': 'no_usage_data'})}


@tool
@account_guard
def compare_accounts(
    service_code: str,
    quota_code: str = '',
    account_ids: Optional[List[str]] = None,
    regions: Optional[List[str]] = None,
) -> str:
    """Compare live quota utilization across accounts you can access, highest first.

    Reads each account in parallel; accounts that fail are listed with the reason and do not block the rest.
    Up to 25 accounts per call; narrow with an OU path.

    Args:
        service_code: Service code such as ec2. Required.
        quota_code: One quota such as L-1216C47A; empty compares the most utilized quota of the service.
        account_ids: Accounts to compare: account IDs, "self", an organization ID (o-...) or an OU path (o-.../ou-...), or the alias or label of an account as the deployment notes write it; empty means the accounts selected for this chat, or every account you can access when none was selected. At most 25 accounts are used; matched says how many were found.
        regions: Regions to read in each account; empty means each account's own regions.

    Returns:
        JSON with accounts sorted by utilization, outliers, per-account errors, how many accounts matched and whether
        the result is complete.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    selected = select(account_ids)
    views, errors, accounts_truncated = selected.views, selected.errors, selected.truncated
    units, units_truncated = units_for(views, regions)
    outer, inner = worker_split(len(units))
    started = time.monotonic()
    budget = scan_budget_seconds()

    def read(unit):
        view, region = unit
        if quota_code:
            return _one_quota(view, region, service_code, quota_code)
        return _one_service(view, region, service_code, max(1.0, budget - (time.monotonic() - started)), inner)

    rows: List[Dict] = []
    no_data: List[Dict] = []
    for (view, region), result, error in run_parallel(read, units, max_workers=outer, deadline=started + budget):
        if error is not None:
            errors.append(error_entry(error, account_id=view.account_id, region=region))
        elif result['utilization_pct'] is None:
            no_data.append(result)
        else:
            rows.append(result)
    rows.sort(key=lambda r: r['utilization_pct'], reverse=True)

    outliers: List[Dict] = []
    if len(rows) > 2:
        median = sorted(r['utilization_pct'] for r in rows)[len(rows) // 2]
        outliers = [r for r in rows if median > 0 and r['utilization_pct'] > median * 1.5]
    return dumps({
        'service_code': service_code, 'quota_code': quota_code or None,
        'units_compared': len(rows), 'accounts': rows, 'outliers': outliers, 'no_usage_data': no_data,
        'errors': errors, 'complete': not errors and not accounts_truncated and not units_truncated,
        'truncated': accounts_truncated or units_truncated, 'matched': selected.matched,
        'elapsed_seconds': round(time.monotonic() - started, 2),
        'data_state': 'FRESH' if rows else 'EMPTY', 'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
