# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Linear trend fit shared by analyze_usage_trend and predict_exhaustion."""

from dataclasses import dataclass
from typing import List, Tuple

import numpy as np

SECONDS_PER_DAY = 86400


@dataclass(frozen=True)
class TrendFit:
    slope_per_day: float
    r_squared: float
    residual_std: float
    confidence: str
    points: int
    first: float
    last: float
    minimum: float
    maximum: float
    variance: float


def fit_trend(series: List[Tuple[object, float]]) -> TrendFit:
    """Least squares against elapsed time (not point index), with an R-squared-gated confidence tier."""
    timestamps = np.array([p[0].timestamp() for p in series], dtype=float)
    values = np.array([p[1] for p in series], dtype=float)
    elapsed = timestamps - timestamps.min()
    slope, intercept = np.polyfit(elapsed, values, 1)
    residuals = values - (slope * elapsed + intercept)
    ss_res = float(np.sum(residuals ** 2))
    ss_tot = float(np.sum((values - values.mean()) ** 2))
    r_squared = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    n = len(values)
    if n >= 48 and r_squared >= 0.7:
        confidence = 'high'
    elif n >= 24 and r_squared >= 0.4:
        confidence = 'medium'
    else:
        confidence = 'low'
    return TrendFit(
        slope_per_day=float(slope) * SECONDS_PER_DAY, r_squared=r_squared, residual_std=float(np.std(residuals)),
        confidence=confidence, points=n, first=float(values[0]), last=float(values[-1]),
        minimum=float(values.min()), maximum=float(values.max()), variance=float(values.var()))


class HistoryUnavailable(Exception):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


def load_history(service_code: str, quota_code: str, days: int, account_id: str, region: str):
    """Hourly usage history of one quota as (account view, region, slim quota, series).

    Raises HistoryUnavailable (with a model-readable code) when no usable series exists.
    """
    from ._common import client, error_entry, target
    from usage_units import usage_scale
    from ._metrics import fetch_series, recent_window, slim_quota

    view, region = target(account_id, region)
    try:
        raw = client('service-quotas', view.account_id, region).get_service_quota(
            ServiceCode=service_code, QuotaCode=quota_code)['Quota']
    except Exception as exc:
        raise HistoryUnavailable('quota_lookup_failed', error_entry(exc)['message'])
    quota = slim_quota(service_code, raw)
    if not quota.get('UsageMetric'):
        raise HistoryUnavailable('no_usage_metric', 'This quota does not publish a usage metric.',
                                 service_code=service_code, quota_code=quota_code)
    start, end = recent_window(days * 24)
    scale = usage_scale(quota, 3600)
    series = [(stamp, value * scale) for stamp, value in fetch_series(
        client('cloudwatch', view.account_id, region), {'q': quota['UsageMetric']}, start=start, end=end, period=3600)['q']]
    if not series:
        raise HistoryUnavailable('no_data', 'No usage datapoints in this period.', data_points=0, data_state='EMPTY')
    if len(series) < 2:
        raise HistoryUnavailable('insufficient_data', 'Need at least 2 data points; got 1.', data_points=1)
    return view, region, quota, series
