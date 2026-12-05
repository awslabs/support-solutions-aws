# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool for correlating quota usage activity with CloudTrail events.

Maps a quota to the API calls that usually consume it, then looks them up in CloudTrail
(LookupEvents) in the target account and region and summarizes who made them.
"""

import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from strands import tool

from ._common import account_guard, client, dumps, error_entry, error_json, target, valid_codes

logger = logging.getLogger(__name__)

# Curated mapping: quota_code → list of CloudTrail EventNames that drive consumption.
# Falls back to service-level mapping if quota_code unknown.
_QUOTA_EVENT_MAP = {
    # EC2
    'L-1216C47A': ['RunInstances', 'StartInstances'],          # Standard On-Demand vCPU
    'L-DB2E81BA': ['RunInstances', 'StartInstances'],          # G/VT On-Demand vCPU
    'L-0263D0A3': ['AllocateAddress'],                         # EIPs per region
    'L-FE5A380F': ['CreateNatGateway'],                        # NAT GW per AZ
    # Lambda
    'L-B99A9384': ['UpdateFunctionConfiguration', 'PutFunctionConcurrency'],  # Concurrent executions
    'L-2ACBD22F': ['CreateFunction', 'UpdateFunctionCode'],    # Storage
    # VPC
    'L-F678F1CE': ['CreateVpc'],
    'L-407747CB': ['CreateSubnet'],
    'L-E79EC296': ['CreateSecurityGroup'],
}

_SERVICE_EVENT_MAP = {
    'ec2': ['RunInstances', 'StartInstances', 'AllocateAddress', 'CreateNatGateway', 'CreateVolume'],
    'lambda': ['CreateFunction', 'UpdateFunctionConfiguration', 'PutFunctionConcurrency'],
    'dynamodb': ['CreateTable', 'UpdateTable'],
    'elasticloadbalancing': ['CreateLoadBalancer', 'CreateTargetGroup', 'CreateListener'],
    'vpc': ['CreateVpc', 'CreateSubnet', 'CreateSecurityGroup', 'CreateInternetGateway'],
    's3': ['CreateBucket'],
    'ebs': ['CreateVolume'],
    'rds': ['CreateDBInstance', 'CreateDBCluster'],
    'ecs': ['CreateCluster', 'RunTask'],
    'eks': ['CreateCluster', 'CreateNodegroup'],
    'sns': ['CreateTopic'],
    'sqs': ['CreateQueue'],
    'iam': ['CreateRole', 'CreateUser', 'CreatePolicy'],
    'cloudformation': ['CreateStack', 'CreateStackSet', 'UpdateStack'],
    'sagemaker': ['CreateEndpoint', 'CreateTrainingJob', 'CreateProcessingJob'],
    'apigateway': ['CreateRestApi', 'CreateApiKey', 'CreateDeployment'],
    'kinesis': ['CreateStream', 'UpdateShardCount'],
    'states': ['CreateStateMachine', 'StartExecution'],
    'es': ['CreateDomain', 'UpdateDomainConfig'],
    'elasticache': ['CreateCacheCluster', 'CreateReplicationGroup'],
    'route53': ['CreateHostedZone', 'CreateHealthCheck'],
    'logs': ['CreateLogGroup', 'PutRetentionPolicy'],
    'kms': ['CreateKey'],
    'secretsmanager': ['CreateSecret'],
}


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        parsed = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _is_automation(user_identity: dict) -> bool:
    t = user_identity.get('type', '')
    return t in ('AssumedRole', 'AWSService') and any(
        k in user_identity.get('arn', '').lower()
        for k in ('lambda', 'codepipeline', 'codedeploy', 'codebuild', 'autoscaling', 'cfn', 'stackset')
    )


@tool
@account_guard
def correlate_events(
    service_code: str,
    quota_code: str,
    account_id: str = '',
    start_time: str = '',
    end_time: str = '',
    region: str = '',
) -> str:
    """Find who or what drove usage of a quota, using CloudTrail events.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A; sharpens the event mapping.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        start_time: ISO start time. Default 24 hours ago. Window is at most 7 days.
        end_time: ISO end time. Default now.
        region: Region; empty means the account's default region.

    Returns:
        JSON with correlated events, top principals and how many calls were automated.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    view, region = target(account_id, region)
    end_dt = _parse_iso(end_time) or datetime.now(timezone.utc)
    start_dt = _parse_iso(start_time) or (end_dt - timedelta(hours=24))

    if start_dt >= end_dt:
        return error_json("invalid_window", "start_time must be before end_time")

    if (end_dt - start_dt).days > 7:
        return error_json("max_window_exceeded", "The CloudTrail LookupEvents window is limited to 7 days; use CloudTrail Lake for longer windows.")

    event_names = _QUOTA_EVENT_MAP.get(quota_code) or _SERVICE_EVENT_MAP.get(service_code, [])
    if not event_names:
        return dumps({
            "account_id": view.account_id, "service_code": service_code, "quota_code": quota_code,
            "analysis_period": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
            "correlated_events": [], "top_principals": [],
            "analysis_summary": f"No event mapping is available for {service_code}/{quota_code}.",
            "data_state": "EMPTY",
        })

    ct = client('cloudtrail', view.account_id, region)

    all_events = []
    principals = Counter()
    automation_count = 0
    errors = []

    for en in event_names:
        try:
            paginator = ct.get_paginator('lookup_events')
            for page in paginator.paginate(
                LookupAttributes=[{'AttributeKey': 'EventName', 'AttributeValue': en}],
                StartTime=start_dt,
                EndTime=end_dt,
                PaginationConfig={'MaxItems': 50},
            ):
                for ev in page.get('Events', []):
                    user = ev.get('Username', 'unknown')
                    principals[user] += 1
                    raw = ev.get('CloudTrailEvent', '{}')
                    is_auto = False
                    try:
                        parsed = json.loads(raw)
                        is_auto = _is_automation(parsed.get('userIdentity', {}))
                    except Exception:
                        pass
                    if is_auto:
                        automation_count += 1
                    et = ev.get('EventTime')
                    all_events.append({
                        'event_name': ev.get('EventName'),
                        'time': et.isoformat() if hasattr(et, 'isoformat') else str(et),
                        'user': user,
                        'is_automation': is_auto,
                        'aws_region': ev.get('AwsRegion', region),
                    })
        except Exception as e:
            errors.append(error_entry(e, event_name=en))

    # Sort events by time desc
    all_events.sort(key=lambda e: e['time'], reverse=True)

    top_principals = [{'principal': p, 'count': c} for p, c in principals.most_common(10)]

    confidence = 'high' if all_events else 'low'
    if all_events:
        if top_principals[0]['count'] >= len(all_events) * 0.6:
            summary = (f"Likely root cause: {top_principals[0]['principal']} drove "
                       f"{top_principals[0]['count']}/{len(all_events)} of related API calls. "
                       f"{automation_count} were automated.")
        else:
            summary = (f"Activity is distributed across {len(top_principals)} principals; "
                       f"top: {top_principals[0]['principal']} with {top_principals[0]['count']} calls. "
                       f"{automation_count}/{len(all_events)} were automated.")
    elif errors and len(errors) == len(event_names):
        return dumps({
            "account_id": view.account_id, "service_code": service_code, "quota_code": quota_code,
            "region": region, "error": "cloudtrail_lookup_failed", "errors": errors, "data_state": "ERROR",
        })
    else:
        summary = f"No CloudTrail events of types {event_names} found in the {region} region for the period."

    return dumps({
        "account_id": view.account_id,
        "account_alias": view.alias,
        "service_code": service_code,
        "quota_code": quota_code,
        "region": region,
        "analysis_period": {"start": start_dt.isoformat(), "end": end_dt.isoformat()},
        "events_inspected": event_names,
        "total_events": len(all_events),
        "automation_count": automation_count,
        "correlated_events": all_events[:20],
        "top_principals": top_principals,
        "confidence": confidence,
        "analysis_summary": summary,
        "errors": errors,
        "data_state": "FRESH" if all_events else "EMPTY",
    })
