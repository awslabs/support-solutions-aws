# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: top quota risks across every account and region the caller can use."""

import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from strands import tool

from . import _cache
from ._common import account_guard, dumps, error_entry, error_json, run_parallel, to_float, valid_codes
from accounts.models import is_valid_region
from ._fanout import select, units_for, worker_split
from .live_quota_scanner import default_services, scan_budget_seconds, scan_quotas

RESULT_TTL_SECONDS = 300
MAX_TOP_N = 100


def _cache_pk(inputs: Dict, account_ids: List[str]) -> str:
    digest = hashlib.sha256(json.dumps([inputs, sorted(account_ids)], sort_keys=True).encode()).hexdigest()
    return f'FLEET#{digest}'


@tool
@account_guard
def fleet_overview(
    service_codes: Optional[List[str]] = None,
    account_ids: Optional[List[str]] = None,
    min_utilization: float = 60.0,
    top_n: int = 10,
    regions: Optional[List[str]] = None,
) -> str:
    """Rank the most utilized quotas across the accounts you can access.

    Scans the default services (or service_codes) in each account and region, up to 25 accounts; narrow with an OU path.
    Results are cached for 5 minutes per caller access set (a result that covers only part of the fleet too: it says so
    with truncated=true; one with an account that failed is not cached).

    Args:
        service_codes: Services to scan; empty means the default service set.
        account_ids: Accounts to include: account IDs, "self", an organization ID (o-...) or an OU path (o-.../ou-...), or the alias or label of an account as the deployment notes write it; empty means the accounts selected for this chat, or every account you can access when none was selected. At most 25 accounts are used; matched says how many were found.
        min_utilization: Only report quotas at or above this percent. Default 60.
        top_n: Number of quotas to return, 1 to 100. Default 10.
        regions: Regions to scan in every selected account; empty means each account's own Regions. A workload's Regions are in
            the deployment notes.

    Returns:
        JSON with the top quotas, a per-account summary, per-account errors, how many accounts matched and whether the
        scan completed.
    """
    for code in service_codes or []:
        bad = valid_codes(code)
        if bad:
            return bad
    threshold = to_float(min_utilization)
    if threshold is None or not 0 <= threshold <= 1000:
        return error_json('invalid_min_utilization', 'min_utilization must be a number between 0 and 1000.')
    if not isinstance(top_n, int) or not 1 <= top_n <= MAX_TOP_N:
        return error_json('invalid_top_n', f'top_n must be between 1 and {MAX_TOP_N}.')

    for region in regions or []:
        if not isinstance(region, str) or not is_valid_region(region):
            return error_json('invalid_region', 'regions must be AWS Region names such as us-east-1.')
    selected = select(account_ids)
    views, errors, accounts_truncated = selected.views, selected.errors, selected.truncated
    services = list(dict.fromkeys(service_codes or default_services()))
    pk = _cache_pk({'services': sorted(services), 'min': threshold, 'top_n': top_n,
                    'regions': sorted(dict.fromkeys(regions or []))}, [v.account_id for v in views])
    cached = _cache.get(pk, 'RESULT')
    if cached is not None:
        return dumps({**cached, 'cached': True})

    units, units_truncated = units_for(views, regions)
    outer, inner = worker_split(len(units))
    started = time.monotonic()
    budget = scan_budget_seconds()

    def scan(unit):
        view, region = unit
        remaining = max(1.0, budget - (time.monotonic() - started))
        return scan_quotas(account_id=view.account_id, region=region, services=services, threshold_pct=threshold,
                           budget_seconds=remaining, max_workers=inner)

    findings: List[Dict] = []
    summaries: Dict[str, Dict] = {v.account_id: {'account_id': v.account_id, 'alias': v.alias, 'regions_scanned': 0,
                                                 'max_utilization_pct': 0.0, 'findings': 0} for v in views}
    for (view, region), result, error in run_parallel(scan, units, max_workers=outer,
                                                      deadline=started + budget + 2):
        if error is not None:
            errors.append(error_entry(error, account_id=view.account_id, region=region))
            continue
        summary = summaries[view.account_id]
        summary['regions_scanned'] += 1
        summary['max_utilization_pct'] = max(summary['max_utilization_pct'], result['max_utilization_pct'])
        summary['findings'] += len(result['rows'])
        errors.extend({**e, 'account_id': view.account_id, 'region': region} for e in result['errors'])
        findings.extend({**row, 'account_alias': view.alias} for row in result['rows'])
    findings.sort(key=lambda r: r['utilization_pct'], reverse=True)
    complete = not errors and not accounts_truncated and not units_truncated
    payload = {
        'accounts_scanned': len([s for s in summaries.values() if s['regions_scanned']]),
        'services_scanned': services, 'min_utilization': threshold, 'total_findings': len(findings),
        'top': findings[:top_n], 'accounts': sorted(summaries.values(), key=lambda s: -s['max_utilization_pct']),
        'errors': errors[:25], 'complete': complete, 'truncated': accounts_truncated or units_truncated,
        'matched': selected.matched,
        'elapsed_seconds': round(time.monotonic() - started, 2),
        'fetched_at': datetime.now(timezone.utc).isoformat(), 'cached': False,
    }
    # Every metric read is billed, so the answer is kept for the question that comes again within minutes also when it covers
    # only part of the fleet (more than 25 accounts matched): the payload says so. Only an answer with an error in it is
    # recomputed, so that a failed account is tried again.
    if not errors:
        _cache.put(pk, 'RESULT', payload, RESULT_TTL_SECONDS)
    return dumps(payload)
