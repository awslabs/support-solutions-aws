# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Predict step of the fleet scan: linear time-to-limit from a week of usage history."""

from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

import numpy as np

from usage_units import usage_scale

from .detect import Candidate, metric_stat

HISTORY = timedelta(days=7)
PERIOD_SECONDS = 3600
MIN_POINTS = 24
MIN_R_SQUARED = 0.4


def days_to_limit(values: List[float], limit: float, period_seconds: int = PERIOD_SECONDS) -> Optional[float]:
    """Days until a straight-line fit of `values` (oldest first) reaches `limit`.

    None when there is too little data, the fit is poor, or usage is flat or falling.
    """
    if len(values) < MIN_POINTS:
        return None
    y = np.asarray(values, dtype=float)
    x = np.arange(len(y), dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    if slope <= 0:
        return None
    fitted = slope * x + intercept
    total = float(np.sum((y - y.mean()) ** 2))
    r_squared = 1.0 - float(np.sum((y - fitted) ** 2)) / total if total > 0 else 0.0
    if r_squared < MIN_R_SQUARED:
        return None
    remaining = limit - float(y[-1])
    if remaining <= 0:
        return 0.0
    return round(remaining / (slope * 86400 / period_seconds), 1)


def predict_days(cloudwatch: Any, candidate: Candidate, end: Optional[datetime] = None) -> Optional[float]:
    """Days to the limit for a candidate backed by a usage metric; None when it cannot be predicted."""
    if not candidate.usage_metric:
        return None
    end = end or datetime.now(timezone.utc)
    response = cloudwatch.get_metric_data(
        MetricDataQueries=[{'Id': 'q0', 'MetricStat': metric_stat(candidate.usage_metric, PERIOD_SECONDS),
                            'ReturnData': True}],
        StartTime=end - HISTORY, EndTime=end, ScanBy='TimestampAscending')
    results = response.get('MetricDataResults', [])
    if not results:
        return None
    scale = usage_scale({'UsageMetric': candidate.usage_metric, 'Period': candidate.period}, PERIOD_SECONDS)
    return days_to_limit([float(v) * scale for v in (results[0].get('Values') or [])], candidate.limit)
