# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: usage trend of one quota from real time-series data."""

from strands import tool

from ._common import account_guard, dumps, error_json, valid_codes
from ._trend import HistoryUnavailable, fit_trend, load_history

# Slopes below this many units per day are regression noise on a flat series.
FLAT_SLOPE_PER_DAY = 0.5


@tool
@account_guard
def analyze_usage_trend(
    service_code: str,
    quota_code: str,
    account_id: str = '',
    days: int = 14,
    region: str = '',
) -> str:
    """Analyze the usage trend of one quota over recent days.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        days: Days of history, 2 to 90. Default 14.
        region: Region; empty means the account's default region.

    Returns:
        JSON with direction, growth per day, R-squared, confidence and min/max/current values.
    """
    bad = valid_codes(service_code, quota_code)
    if bad:
        return bad
    if not isinstance(days, int) or days < 2 or days > 90:
        return error_json('invalid_days', 'days must be between 2 and 90')
    try:
        view, region, quota, series = load_history(service_code, quota_code, days, account_id, region)
    except HistoryUnavailable as exc:
        return error_json(exc.code, str(exc), **exc.extra)
    fit = fit_trend(series)
    if abs(fit.slope_per_day) < FLAT_SLOPE_PER_DAY:
        direction = 'stable'
    else:
        direction = 'increasing' if fit.slope_per_day > 0 else 'decreasing'
    return dumps({
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'service_code': service_code, 'quota_code': quota_code, 'quota_name': quota['QuotaName'],
        'analysis_period_days': days, 'data_points': fit.points, 'trend_direction': direction,
        'growth_rate_per_day': round(fit.slope_per_day, 4), 'r_squared': round(fit.r_squared, 3),
        'current_value': round(fit.last, 4), 'min_value': round(fit.minimum, 4), 'max_value': round(fit.maximum, 4),
        'variance': round(fit.variance, 4), 'limit': quota['Value'], 'confidence': fit.confidence,
        'data_state': 'FRESH',
    })
