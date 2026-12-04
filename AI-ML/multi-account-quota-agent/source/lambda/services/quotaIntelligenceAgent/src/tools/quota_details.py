# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: details and live usage for one quota."""

import logging

from strands import tool

from ._common import account_guard, client, dumps, error_entry, severity, target, valid_codes
from ._metrics import current_usage, slim_quota

logger = logging.getLogger(__name__)


@tool
@account_guard
def get_quota_details(service_code: str, quota_code: str, account_id: str = '', region: str = '') -> str:
    """Get the limit, adjustability and live usage of one quota.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region; empty means the account's default region.

    Returns:
        JSON with limit, default value, adjustable flag, and latest usage with utilization when available.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    view, region = target(account_id, region)
    sq = client('service-quotas', view.account_id, region)
    try:
        live = sq.get_service_quota(ServiceCode=service_code, QuotaCode=quota_code)['Quota']
    except Exception as exc:
        return dumps({**error_entry(exc), 'error': 'lookup_failed', 'service_code': service_code,
                      'quota_code': quota_code, 'account_id': view.account_id, 'region': region})
    quota = slim_quota(service_code, live)
    out = {
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'service_code': service_code, 'quota_code': quota_code, 'quota_name': quota['QuotaName'],
        'limit': quota['Value'], 'default_value': live.get('DefaultValue'), 'adjustable': quota['Adjustable'],
        'global_quota': quota['GlobalQuota'], 'unit': quota['Unit'], 'has_usage_metric': 'UsageMetric' in quota,
        'data_state': 'FRESH',
    }
    try:
        usage = current_usage(client('cloudwatch', view.account_id, region), service_code, quota,
                              account_id=view.account_id, region=region)
    except Exception as exc:
        out['usage_lookup_error'] = error_entry(exc)
        return dumps(out)
    if usage and quota['Value']:
        value, source = usage
        pct = value / quota['Value'] * 100
        out['latest_usage'] = {'current_usage': round(value, 4), 'utilization_pct': round(pct, 2),
                               'status': severity(pct), 'source': source}
    return dumps(out)
