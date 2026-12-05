# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Units of quota usage.

Most usage metrics are levels (a number of resources, statistic Maximum), so a CloudWatch datapoint is already in
the unit of the quota. Rate quotas such as "PutLogEvents throttle limit in transactions per second" are different:
they carry a Period (1 SECOND) and publish CallCount with statistic Sum, so a datapoint is the number of calls in the
CloudWatch period (300 or 3600 seconds). It has to be turned into calls per quota period before it is compared with
the limit; otherwise an account that makes 7,200 calls an hour looks 720 times over a limit of 10 calls per second.
"""

from typing import Any, Dict, Optional

_UNIT_SECONDS = {
    'MICROSECOND': 1e-6, 'MILLISECOND': 1e-3, 'SECOND': 1.0, 'MINUTE': 60.0, 'HOUR': 3600.0, 'DAY': 86400.0,
    'WEEK': 604800.0,
}


def quota_period_seconds(period: Optional[Dict[str, Any]]) -> Optional[float]:
    """Length in seconds of the period a rate quota is expressed in, or None for quotas that are plain levels."""
    if not isinstance(period, dict):
        return None
    unit = _UNIT_SECONDS.get(str(period.get('PeriodUnit', '')).upper())
    try:
        value = float(period.get('PeriodValue') or 1)
    except (TypeError, ValueError):
        return None
    return unit * value if unit and value > 0 else None


def usage_scale(quota: Dict[str, Any], datapoint_period_seconds: float) -> float:
    """Multiplier that turns one datapoint of the quota's usage metric into the unit of its limit."""
    metric = quota.get('UsageMetric') or {}
    if (metric.get('MetricStatisticRecommendation') or 'Maximum') != 'Sum':
        return 1.0
    seconds = quota_period_seconds(quota.get('Period'))
    if not seconds or datapoint_period_seconds <= 0:
        return 1.0
    return seconds / float(datapoint_period_seconds)
