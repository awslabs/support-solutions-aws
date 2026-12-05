# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: estimate_cost_impact, a rough FinOps bridge from a quota change to dollars.

Pure heuristic from a small unit-cost table; it makes no AWS calls.
"""

from datetime import datetime, timezone

from strands import tool

from ._common import account_guard, dumps, error_json, target, to_float, valid_codes

# Curated rough cost-per-unit estimates per quota family (USD per unit per month).
# These are intentionally conservative; for precision use AWS Cost Explorer.
_COST_HEURISTICS = {
    'ec2_vcpu':      {'unit_cost_usd': 30, 'unit_label': 'per vCPU/month at avg t3.medium pricing'},
    'lambda_concurrency': {'unit_cost_usd': 0, 'unit_label': 'concurrency itself is free; ~$5/M invokes'},
    'eip':           {'unit_cost_usd': 3.6, 'unit_label': 'per EIP if unused'},
    'natgw':         {'unit_cost_usd': 32, 'unit_label': 'per NAT gateway/month + data transfer'},
    'rds_instance':  {'unit_cost_usd': 60, 'unit_label': 'per db.t3.medium-equivalent/month'},
    'ddb_table':     {'unit_cost_usd': 0, 'unit_label': 'depends on read/write capacity + storage'},
    's3_bucket':     {'unit_cost_usd': 0, 'unit_label': 'per bucket free; pricing on storage/req'},
    'vpc':           {'unit_cost_usd': 0, 'unit_label': 'free'},
    'elb':           {'unit_cost_usd': 18, 'unit_label': 'per ALB/month + LCU'},
}

# Map quota code prefixes to heuristic categories
_QUOTA_TO_CATEGORY = {
    'L-1216C47A': 'ec2_vcpu',          # Standard On-Demand vCPUs
    'L-DB2E81BA': 'ec2_vcpu',          # G/VT On-Demand vCPUs
    'L-0263D0A3': 'eip',               # EC2-VPC Elastic IPs
    'L-FE5A380F': 'natgw',
    'L-B99A9384': 'lambda_concurrency',
    'L-7B6409FD': 'rds_instance',
    'L-F678F1CE': 'vpc',
    'L-407747CB': 'vpc',
    'L-53DA6B97': 'elb',               # Application Load Balancers per Region
}


@tool
@account_guard
def estimate_cost_impact(
    service_code: str,
    quota_code: str,
    proposed_increase_units: float,
    current_usage: float = 0.0,
    account_id: str = '',
    region: str = '',
) -> str:
    """Roughly estimate the monthly dollar impact of raising a quota or of being blocked by it.

    Uses a small built-in table of unit costs; it is a heuristic, not a price quote.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        proposed_increase_units: Units you plan to add.
        current_usage: Current usage of the quota (informational).
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region the estimate is for; empty means the account's default region.

    Returns:
        JSON with monthly and annual increase cost, a blocking-cost proxy and a low confidence label.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    units = to_float(proposed_increase_units)
    if units is None or units < 0:
        return error_json('invalid_units', 'proposed_increase_units must be a non-negative number.')
    view, region = target(account_id, region)
    category = _QUOTA_TO_CATEGORY.get(quota_code)
    if not category:
        return dumps({
            'account_id': view.account_id, 'service_code': service_code, 'quota_code': quota_code,
            'estimate_status': 'no_heuristic',
            'message': f'No cost heuristic is configured for quota {quota_code}.',
            'data_state': 'EMPTY',
        })

    h = _COST_HEURISTICS[category]
    monthly_per_unit = h['unit_cost_usd']
    monthly_increase_cost = round(monthly_per_unit * units, 2)
    # Hitting the quota is assumed to cost 1.5x the unit cost in lost work; a proxy, not a measurement.
    monthly_blocking_cost = round(monthly_per_unit * units * 1.5, 2)
    return dumps({
        'account_id': view.account_id, 'region': region, 'service_code': service_code, 'quota_code': quota_code,
        'category': category,
        'unit_label': h['unit_label'],
        'monthly_increase_cost_usd': monthly_increase_cost,
        'annual_increase_cost_usd': round(monthly_increase_cost * 12, 2),
        'monthly_blocking_cost_usd_estimate': monthly_blocking_cost,
        'cost_per_unit_usd': monthly_per_unit,
        'recommendation': (
            f'Adding {units:g} units costs about ${monthly_increase_cost:,}/month. '
            f'Being blocked could cost about ${monthly_blocking_cost:,}/month (1.5x unit cost as a proxy). '
            'This is a rough heuristic; verify against AWS Cost Explorer for production decisions.'
        ),
        'confidence': 'low_heuristic',
        'data_state': 'FRESH',
        'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
