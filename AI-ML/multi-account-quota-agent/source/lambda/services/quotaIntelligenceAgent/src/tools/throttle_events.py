# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: find throttle and limit-exceeded errors in CloudWatch Logs and map them to quota families.

Needs logs:DescribeLogGroups, logs:StartQuery, logs:GetQueryResults and logs:StopQuery in the target
account. Without them the tool says so instead of failing.
"""

import logging
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from botocore.exceptions import ClientError
from strands import tool

from ._common import account_guard, client, dumps, error_entry, error_json, target

logger = logging.getLogger(__name__)

_ERROR_TO_QUOTA = {
    'ThrottlingException': 'API rate limit (service-specific)',
    'TooManyRequestsException': 'concurrency or burst quota',
    'RequestLimitExceeded': 'EC2/VPC API rate limit',
    'LimitExceededException': 'service-specific quota exhausted',
    'ProvisionedThroughputExceededException': 'DynamoDB read/write capacity',
    'ServiceQuotaExceededException': 'service quota at hard cap',
    'TooManyConcurrentRequests': 'concurrent execution quota',
}
_DENIED_CODES = {'AccessDenied', 'AccessDeniedException'}
_LOG_GROUP_RE = re.compile(r'^[\w./#-]{1,512}\Z')
MAX_LOG_GROUPS = 50
LOG_GROUP_PREFIX = '/aws/lambda/'
QUERY_WAIT_SECONDS = 20
_TERMINAL = ('Complete', 'Failed', 'Cancelled', 'Timeout')


def own_log_groups() -> frozenset:
    """Log groups of the agent itself (this function, plus OWN_LOG_GROUPS as a comma list).

    They hold other users' request metadata, so the tool never searches them.
    """
    names = {os.environ.get('AWS_LAMBDA_LOG_GROUP_NAME', '')}
    if os.environ.get('AWS_LAMBDA_FUNCTION_NAME'):
        names.add(LOG_GROUP_PREFIX + os.environ['AWS_LAMBDA_FUNCTION_NAME'])
    names.update(n.strip() for n in os.environ.get('OWN_LOG_GROUPS', '').split(',') if n.strip())
    return frozenset(n for n in names if n)


def _unavailable(view, region: str, exc: ClientError) -> str:
    return dumps({
        'status': 'UNAVAILABLE', 'account_id': view.account_id, 'region': region,
        'reason': 'The Multi-Account Quota Agent role in this account is not allowed to query CloudWatch Logs '
                  f'({exc.response["Error"]["Code"]}). Throttle analysis needs logs:DescribeLogGroups, '
                  'logs:StartQuery, logs:GetQueryResults and logs:StopQuery.',
        'data_state': 'UNAVAILABLE',
    })


def _discover(logs) -> List[str]:
    paginator = logs.get_paginator('describe_log_groups')
    names: List[str] = []
    own = own_log_groups()
    for page in paginator.paginate(logGroupNamePrefix=LOG_GROUP_PREFIX, PaginationConfig={'MaxItems': MAX_LOG_GROUPS}):
        names.extend(g['logGroupName'] for g in page.get('logGroups', []) if g['logGroupName'] not in own)
    return names[:MAX_LOG_GROUPS]


def _run_query(logs, groups: List[str], start: int, end: int, query: str) -> tuple:
    """Returns (rows, finished). Stops the query when it does not finish in time."""
    query_id = logs.start_query(logGroupNames=groups, startTime=start, endTime=end, queryString=query)['queryId']
    deadline = time.monotonic() + QUERY_WAIT_SECONDS
    while time.monotonic() < deadline:
        status = logs.get_query_results(queryId=query_id)
        if status.get('status') in _TERMINAL:
            return status.get('results', []), status['status'] == 'Complete'
        time.sleep(1)
    logs.stop_query(queryId=query_id)
    return [], False


@tool
@account_guard
def analyze_throttle_events(
    log_group_names: Optional[List[str]] = None,
    hours: int = 24,
    account_id: str = '',
    region: str = '',
    limit: int = 100,
) -> str:
    """Search CloudWatch Logs for throttle and limit-exceeded errors and map them to quota families.

    Needs CloudWatch Logs query permission in the target account; reports UNAVAILABLE without it.

    Args:
        log_group_names: /aws/lambda/ log groups to search; empty means up to 50 of them.
        hours: Lookback window, 1 to 168. Default 24.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        region: Region; empty means the account's default region.
        limit: Maximum matching events to inspect per query, 1 to 1000. Default 100.

    Returns:
        JSON with error counts by type, a sample message for each and the likely quota family.
    """
    if not isinstance(hours, int) or not 1 <= hours <= 168:
        return error_json('invalid_hours', 'hours must be between 1 and 168')
    if not isinstance(limit, int) or not 1 <= limit <= 1000:
        return error_json('invalid_limit', 'limit must be between 1 and 1000')
    if log_group_names and not all(_LOG_GROUP_RE.match(n) for n in log_group_names):
        return error_json('invalid_log_group', 'Log group names contain unsupported characters.')
    if log_group_names and not all(n.startswith(LOG_GROUP_PREFIX) for n in log_group_names):
        return error_json('invalid_log_group', f'Only {LOG_GROUP_PREFIX} log groups can be searched.')
    if log_group_names and any(n in own_log_groups() for n in log_group_names):
        return error_json('log_group_not_allowed', 'The agent\'s own log groups cannot be searched.')
    view, region = target(account_id, region)
    logs = client('logs', view.account_id, region)
    try:
        groups = list(log_group_names or _discover(logs))
        if not groups:
            return dumps({'error': 'no_log_groups', 'data_state': 'EMPTY',
                          'message': 'No /aws/lambda/ log groups found. Pass log_group_names to search others.'})
        query = (f"fields @timestamp, @log, @message | filter @message like /{'|'.join(_ERROR_TO_QUOTA)}/ "
                 f'| sort @timestamp desc | limit {limit}')
        end = int(datetime.now(timezone.utc).timestamp())
        start = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
        rows, unfinished = [], 0
        for offset in range(0, len(groups), MAX_LOG_GROUPS):
            chunk_rows, finished = _run_query(logs, groups[offset:offset + MAX_LOG_GROUPS], start, end, query)
            rows.extend(chunk_rows)
            unfinished += not finished
    except ClientError as exc:
        if exc.response.get('Error', {}).get('Code') in _DENIED_CODES:
            return _unavailable(view, region, exc)
        return dumps({**error_entry(exc), 'error': 'log_query_failed', 'account_id': view.account_id})

    counts, samples = Counter(), {}
    for row in rows:
        fields = {f['field']: f['value'] for f in row}
        message = fields.get('@message', '')
        for name in _ERROR_TO_QUOTA:
            if name in message:
                counts[name] += 1
                samples.setdefault(name, {'log': fields.get('@log', '')[:80],
                                          'timestamp': fields.get('@timestamp', ''), 'snippet': message[:240]})
                break
    groups_out = [{'error_type': name, 'count': count, 'likely_quota': _ERROR_TO_QUOTA[name],
                   'sample': samples[name]} for name, count in counts.most_common()]
    return dumps({
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region, 'window_hours': hours,
        'log_groups_scanned': len(groups), 'total_throttle_events': sum(counts.values()),
        'error_groups': groups_out, 'incomplete_queries': unfinished,
        'data_state': 'FRESH' if groups_out else 'EMPTY', 'fetched_at': datetime.now(timezone.utc).isoformat(),
    })
