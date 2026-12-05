# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: what_if_simulation, project the effect of a proposed action on the quotas it consumes.

A curated action-to-quota map says which quotas an action draws on; current usage and limits are live.
"""

import logging
import re
from datetime import datetime, timezone
from typing import Dict, Optional

from botocore.exceptions import ClientError
from strands import tool

from ._common import account_guard, client, dumps, error_entry, error_json, target, to_float
from ._metrics import current_usage, slim_quota

logger = logging.getLogger(__name__)

_INSTANCE_TYPE_RE = re.compile(r'^[a-z0-9-]{1,12}\.[a-z0-9]{1,16}\Z')

# vCPU per instance (curated; not exhaustive but covers common families)
_INSTANCE_VCPUS = {
    't2.nano': 1, 't2.micro': 1, 't2.small': 1, 't2.medium': 2, 't2.large': 2, 't2.xlarge': 4, 't2.2xlarge': 8,
    't3.nano': 2, 't3.micro': 2, 't3.small': 2, 't3.medium': 2, 't3.large': 2, 't3.xlarge': 4, 't3.2xlarge': 8,
    't3a.medium': 2, 't3a.large': 2, 't3a.xlarge': 4,
    'm5.large': 2, 'm5.xlarge': 4, 'm5.2xlarge': 8, 'm5.4xlarge': 16, 'm5.8xlarge': 32, 'm5.12xlarge': 48,
    'm6i.large': 2, 'm6i.xlarge': 4, 'm6i.2xlarge': 8, 'm6i.4xlarge': 16, 'm6i.8xlarge': 32, 'm6i.12xlarge': 48, 'm6i.16xlarge': 64,
    'c5.large': 2, 'c5.xlarge': 4, 'c5.2xlarge': 8, 'c5.4xlarge': 16,
    'c6i.large': 2, 'c6i.xlarge': 4, 'c6i.2xlarge': 8, 'c6i.4xlarge': 16, 'c6i.8xlarge': 32,
    'r5.large': 2, 'r5.xlarge': 4, 'r5.2xlarge': 8, 'r5.4xlarge': 16,
    'r6i.large': 2, 'r6i.xlarge': 4, 'r6i.2xlarge': 8, 'r6i.4xlarge': 16,
    'g4dn.xlarge': 4, 'g4dn.2xlarge': 8, 'g5.xlarge': 4, 'g5.2xlarge': 8,
}

# Cross-quota dependency map: action → list of (service_code, quota_code, units_per_action)
_ACTIONS = {
    'launch_ec2_instance': [
        ('ec2', 'L-1216C47A', 'vcpu'),  # Standard On-Demand vCPUs
        # EBS volume implicit; LB independent
    ],
    'launch_g5_instance': [
        ('ec2', 'L-DB2E81BA', 'vcpu'),  # G/VT On-Demand vCPUs
    ],
    'add_eip': [
        ('ec2', 'L-0263D0A3', 1),  # 1 EIP (EC2-VPC Elastic IPs)
    ],
    'add_nat_gateway': [
        ('vpc', 'L-FE5A380F', 1),  # 1 NAT GW per AZ
    ],
    'create_lambda_function': [
        ('lambda', 'L-2ACBD22F', 0.05),  # avg ~50MB function code storage
    ],
    'create_rds_instance': [
        ('rds', 'L-7B6409FD', 1),  # 1 instance
    ],
    'create_dynamodb_table': [
        ('dynamodb', 'L-F98FE922', 1),  # 1 table
    ],
    'create_alb': [
        ('elasticloadbalancing', 'L-53DA6B97', 1),  # Application Load Balancers per Region
    ],
}


def _vcpus(get_ec2, instance_type: str) -> Optional[int]:
    """vCPUs of an instance type: the curated table first, then EC2 DescribeInstanceTypes."""
    if instance_type in _INSTANCE_VCPUS:
        return _INSTANCE_VCPUS[instance_type]
    try:
        types = get_ec2().describe_instance_types(InstanceTypes=[instance_type])['InstanceTypes']
        return int(types[0]['VCpuInfo']['DefaultVCpus']) if types else None
    except (ClientError, KeyError, IndexError, ValueError):
        return None


def _lookup(sq, cw, account_id: str, region: str, service_code: str, quota_code: str) -> Dict:
    """Limit and live usage for one quota. `lookup_failed` is explicit; it never defaults to zero usage."""
    try:
        raw = sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota']
    except Exception as exc:
        logger.info('what-if quota lookup failed: %s', type(exc).__name__)
        return {'ok': False, 'quota_name': '', 'reason': error_entry(exc)['message']}
    quota = slim_quota(service_code, raw)
    limit = quota['Value']
    if limit is None:
        return {'ok': False, 'quota_name': quota['QuotaName'], 'reason': 'The quota has no limit value.'}
    try:
        usage = current_usage(cw, service_code, quota, account_id=account_id, region=region)
    except Exception as exc:
        return {'ok': False, 'quota_name': quota['QuotaName'], 'reason': error_entry(exc)['message']}
    return {'ok': True, 'quota_name': quota['QuotaName'], 'limit': limit, 'usage': usage[0] if usage else None}


def _impact(service_code: str, quota_code: str, units_per_action: float, delta: float, found: Dict) -> Dict:
    base = {'service_code': service_code, 'quota_code': quota_code, 'quota_name': found['quota_name']}
    if not found['ok']:
        return {**base, 'status': 'lookup_failed', 'reason': found['reason']}
    limit, usage = found['limit'], found['usage']
    base.update({'units_per_action': units_per_action, 'delta_units': delta, 'limit': limit})
    if usage is None:
        # No usage source: only the added units can be checked against the limit.
        return {**base, 'status': 'BREACH' if delta > limit else 'usage_unknown', 'will_breach': delta > limit,
                'projected_usage': None, 'reason': 'No usage metric is available for this quota.'}
    projected = usage + delta
    projected_pct = projected / limit * 100 if limit > 0 else 0
    breach = projected > limit
    return {**base, 'current_usage': round(usage, 4), 'projected_usage': round(projected, 4),
            'current_utilization_pct': round(usage / limit * 100, 2) if limit > 0 else 0,
            'projected_utilization_pct': round(projected_pct, 2), 'will_breach': breach,
            'status': 'BREACH' if breach else ('WARNING' if projected_pct >= 80 else 'OK')}


def _overall(impacts) -> str:
    statuses = {i['status'] for i in impacts}
    for status in ('BREACH', 'lookup_failed', 'usage_unknown', 'WARNING'):
        if status in statuses:
            return status
    return 'OK'


def _recommendation(i: Dict) -> Optional[str]:
    name = i['quota_name'] or i['quota_code']
    if i['status'] == 'BREACH' and i.get('projected_usage') is not None:
        return (f"{name}: would exceed the limit by {i['projected_usage'] - i['limit']:.0f} units. "
                f"Request an increase to at least {int(i['projected_usage'] * 1.2)} before proceeding.")
    if i['status'] == 'BREACH':
        return f'{name}: the added units alone exceed the limit of {i["limit"]:g}.'
    if i['status'] == 'WARNING':
        return f"{name}: would land at {i['projected_utilization_pct']:.0f}%; schedule a proactive increase."
    if i['status'] == 'OK':
        return f"{name}: safe at {i['projected_utilization_pct']:.0f}%."
    if i['status'] == 'usage_unknown':
        return f'{name}: current usage is unknown, so the headroom cannot be confirmed.'
    return f'{name}: could not be checked ({i["reason"]}). Do not treat this action as safe.'


@tool
@account_guard
def what_if_simulation(
    action: str,
    quantity: int = 1,
    instance_type: str = '',
    account_id: str = '',
    region: str = '',
) -> str:
    """Simulate the effect of a planned action on the quotas it consumes.

    Args:
        action: launch_ec2_instance, launch_g5_instance, add_eip, add_nat_gateway,
                create_lambda_function, create_rds_instance, create_dynamodb_table or create_alb.
        quantity: How many of the action are planned. Default 1.
        instance_type: For EC2 actions, such as m6i.4xlarge; used to compute vCPUs.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region; empty means the account's default region.

    Returns:
        JSON with per-quota impact and overall_status: BREACH, lookup_failed, usage_unknown,
        WARNING or OK. lookup_failed means a quota could not be read and the action is not confirmed safe.
    """
    if action not in _ACTIONS:
        return error_json('unknown_action', f'action must be one of {sorted(_ACTIONS)}')
    qty = to_float(quantity)
    if qty is None or qty <= 0 or qty > 100000:
        return error_json('invalid_quantity', 'quantity must be a positive number up to 100000.')
    if instance_type and not _INSTANCE_TYPE_RE.match(instance_type):
        return error_json('invalid_instance_type', 'instance_type must look like m6i.4xlarge.')
    view, region = target(account_id, region)
    sq = client('service-quotas', view.account_id, region)
    cw = client('cloudwatch', view.account_id, region)

    impacts = []
    for service_code, quota_code, units_spec in _ACTIONS[action]:
        if units_spec == 'vcpu':
            if not instance_type:
                return error_json('instance_type_required', f'action {action} needs an instance_type such as m6i.4xlarge.')
            vcpus = _vcpus(lambda: client('ec2', view.account_id, region), instance_type)
            if vcpus is None:
                return error_json('unknown_instance_type', f'Could not determine the vCPU count of {instance_type}.')
            units_per_action = float(vcpus)
        else:
            units_per_action = float(units_spec)
        found = _lookup(sq, cw, view.account_id, region, service_code, quota_code)
        impacts.append(_impact(service_code, quota_code, units_per_action, units_per_action * qty, found))

    return dumps({
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'action': action, 'quantity': qty, 'instance_type': instance_type or None,
        'overall_status': _overall(impacts), 'impacts': impacts,
        'recommendations': [r for r in (_recommendation(i) for i in impacts) if r],
        'data_state': 'FRESH', 'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
