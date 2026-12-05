# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Trusted Advisor service-limit tool.

Reads the Trusted Advisor service-limit checks through the AWS Support API (only
served from us-east-1) and returns the flagged limits. The Support API needs a
support plan that allows the Support API (AWS Business Support+, AWS Enterprise
Support or AWS Unified Operations); on any other plan the tool says so instead of
failing.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import BotoCoreError, ClientError
from strands import tool

from ..base import KIND_TOOL

SUPPORT_REGION = 'us-east-1'
CATEGORY = 'service_limits'
FLAGGED_STATUSES = ('Yellow', 'Red')
MAX_CHECKS = 60
MAX_FLAGGED = 25
WORKERS = 6
UNAVAILABLE_REASON = ('Trusted Advisor service-limit checks are unavailable on this support plan; '
                      'a support plan that allows the AWS Support API is required.')

# Column order of the service-limit check metadata documented for the Support API.
_REGION, _SERVICE, _LIMIT_NAME, _LIMIT_AMOUNT, _CURRENT_USAGE, _STATUS = range(6)


def _number(raw: Any) -> Optional[float]:
    try:
        return float(str(raw).replace(',', ''))
    except ValueError:
        return None


def _flagged_rows(result: dict, region: str) -> List[dict]:
    rows = []
    for resource in result.get('flaggedResources', []):
        metadata = resource.get('metadata') or []
        if resource.get('isSuppressed') or len(metadata) <= _STATUS:
            continue
        if metadata[_STATUS] not in FLAGGED_STATUSES:
            continue
        if region and metadata[_REGION] != region:
            continue
        limit, usage = _number(metadata[_LIMIT_AMOUNT]), _number(metadata[_CURRENT_USAGE])
        utilization = round(usage / limit * 100, 1) if limit and usage is not None else None
        rows.append({
            'service': metadata[_SERVICE], 'region': metadata[_REGION],
            'limit_name': metadata[_LIMIT_NAME], 'limit': limit, 'usage': usage,
            'utilization_pct': utilization, 'status': metadata[_STATUS],
        })
    return rows


def _error(status: str, **fields: Any) -> str:
    return json.dumps({'status': status, **fields}, separators=(',', ':'))


class TrustedAdvisorPlugin:
    id = 'trusted_advisor'
    name = 'trusted_advisor'
    version = '1.0.0'
    kind = KIND_TOOL

    def __init__(self, settings: Optional[Dict[str, Any]] = None, factory: Any = None):
        self._factory = factory
        self.required_iam = [{
            'Sid': 'TrustedAdvisorServiceLimits',
            'Effect': 'Allow',
            'Action': ['support:DescribeTrustedAdvisorChecks', 'support:DescribeTrustedAdvisorCheckResult'],
            'Resource': '*',
        }]

    def healthcheck(self) -> None:
        """Nothing to verify locally: plan availability is reported per call."""

    def tools(self) -> List[Callable]:
        @tool
        def trusted_advisor_service_limits(account_id: str = '', region: str = '') -> str:
            """Report AWS Trusted Advisor service-limit checks that are close to or over their limit.

            Use this to cross-check quota utilization against Trusted Advisor, or when Service
            Quotas has no usage metric for a limit. Requires a support plan that
            allows the AWS Support API; otherwise the result says it is unavailable.

            Args:
                account_id: 12-digit account to read; empty means this account.
                region: Only report limits in this Region (for example us-west-2); empty means all.

            Returns:
                JSON with status OK and the flagged limits (service, region, limit_name, limit,
                usage, utilization_pct, status Yellow or Red), or status UNAVAILABLE with the reason.
            """
            return self.service_limits(account_id, region)

        return [trusted_advisor_service_limits]

    def service_limits(self, account_id: str = '', region: str = '') -> str:
        try:
            support = self._support_client(account_id)
            checks = [c for c in support.describe_trusted_advisor_checks(language='en')['checks']
                      if c.get('category') == CATEGORY][:MAX_CHECKS]
            flagged, failed = self._read_checks(support, checks, region)
        except ClientError as exc:
            code = exc.response.get('Error', {}).get('Code', '')
            if code == 'SubscriptionRequiredException':
                return _error('UNAVAILABLE', reason=UNAVAILABLE_REASON)
            return _error('ERROR', error_code=code or 'ClientError')
        except BotoCoreError as exc:
            return _error('ERROR', error_type=type(exc).__name__)
        except Exception as exc:  # noqa: BLE001 - the factory raises its own account-access error
            if hasattr(exc, 'account_id') and hasattr(exc, 'reason'):
                return _error('ACCOUNT_ACCESS_ERROR', account_id=exc.account_id, reason=str(exc.reason))
            raise

        flagged.sort(key=lambda r: (r['status'] != 'Red', -(r['utilization_pct'] or 0)))
        return json.dumps({
            'status': 'OK', 'source': 'trusted_advisor', 'checks_examined': len(checks),
            'checks_failed': failed, 'flagged_count': len(flagged), 'flagged': flagged[:MAX_FLAGGED],
        }, separators=(',', ':'))

    def _support_client(self, account_id: str) -> Any:
        factory = self._factory
        if factory is None:
            from accounts.factory import get_client_factory
            factory = get_client_factory()
        return factory.client('support', account_id=account_id, region=SUPPORT_REGION)

    @staticmethod
    def _read_checks(support: Any, checks: List[dict], region: str) -> Tuple[List[dict], int]:
        def read(check: dict) -> List[dict]:
            result = support.describe_trusted_advisor_check_result(checkId=check['id'], language='en')
            return _flagged_rows(result['result'], region)

        flagged: List[dict] = []
        failed = 0
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [pool.submit(read, check) for check in checks]
            for future in futures:
                try:
                    flagged.extend(future.result())
                except ClientError as exc:
                    if exc.response.get('Error', {}).get('Code') == 'SubscriptionRequiredException':
                        raise
                    failed += 1
        return flagged, failed


PLUGIN = TrustedAdvisorPlugin
