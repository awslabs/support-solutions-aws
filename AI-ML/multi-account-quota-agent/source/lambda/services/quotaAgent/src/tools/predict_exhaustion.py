# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tool: forecast when a quota will be exhausted, with a p10/p90 interval."""

from datetime import datetime, timedelta, timezone

from strands import tool

from ._common import account_guard, dumps, error_json, valid_codes
from ._trend import HistoryUnavailable, fit_trend, load_history

SUGGESTED_HEADROOM = 1.25


def _recommendation(days_median: int, p10, p90, confidence: str, suggested_limit: int) -> str:
    if days_median <= 7:
        window = f'{round(p10, 1) if p10 else "?"}-{round(p90, 1) if p90 else "?"}'
        return (f'CRITICAL: exhausted in about {days_median} days (p10-p90: {window}). '
                f'Request an increase to {suggested_limit} now. Confidence: {confidence}.')
    if days_median <= 14:
        return (f'WARNING: exhausted in about {days_median} days. Plan an increase to {suggested_limit} soon. '
                f'Confidence: {confidence}.')
    if days_median <= 30:
        return (f'NOTICE: exhausted in about {days_median} days. Consider an increase to {suggested_limit}. '
                f'Confidence: {confidence}.')
    return f'OK: about {days_median} days remain at the current growth rate. Confidence: {confidence}.'


@tool
@account_guard
def predict_exhaustion(
    service_code: str,
    quota_code: str,
    account_id: str = '',
    days: int = 14,
    region: str = '',
) -> str:
    """Predict when a quota will run out if the current trend continues.

    Fits a line to real usage history and reports a median and p10/p90 days to exhaustion.

    Args:
        service_code: Service code such as ec2.
        quota_code: Quota code such as L-1216C47A.
        account_id: The account to read: its 12-digit ID, "self" for this (hub) account, or its alias or label as the deployment notes write it, for example "prod (…1234)". Empty means this (hub) account.
        days: Days of history to fit, 2 to 90. Default 14.
        region: Region; empty means the account's default region.

    Returns:
        JSON with days_until_exhaustion (null if flat or falling), p10/p90, predicted date,
        current utilization, R-squared, confidence and a recommendation.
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
    limit = quota['Value']
    if not limit or limit <= 0:
        return error_json('no_quota_limit', 'Could not determine the current quota limit.')
    fit = fit_trend(series)
    base = {
        'account_id': view.account_id, 'account_alias': view.alias, 'region': region,
        'service_code': service_code, 'quota_code': quota_code, 'quota_name': quota['QuotaName'],
        'data_points': fit.points, 'r_squared': round(fit.r_squared, 3), 'confidence': fit.confidence,
        'current_utilization_pct': round(fit.last / limit * 100, 2),
        'growth_rate_pct_per_day': round(fit.slope_per_day / limit * 100, 2), 'current_limit': limit,
    }
    remaining = limit - fit.last
    if fit.slope_per_day <= 0 or remaining <= 0:
        message = ('The quota is already at or above its limit.' if remaining <= 0
                   else 'Quota usage is stable or decreasing. No action needed.')
        return dumps({**base, 'days_until_exhaustion': None, 'days_until_exhaustion_p10': None,
                      'days_until_exhaustion_p90': None, 'predicted_exhaustion_date': None, 'recommendation': message})
    slope = fit.slope_per_day
    noise = fit.residual_std * 24 / max(fit.points, 1)
    upper_slope = slope * 1.3 + noise
    lower_slope = max(slope * 0.7, slope - noise)
    days_median = max(1, int(remaining / slope))
    p10 = remaining / upper_slope if upper_slope > 0 else None  # faster exhaustion
    p90 = remaining / lower_slope if lower_slope > 0 else None  # slower exhaustion
    suggested = int(limit * SUGGESTED_HEADROOM)
    return dumps({
        **base, 'days_until_exhaustion': days_median,
        'days_until_exhaustion_p10': round(p10, 1) if p10 else None,
        'days_until_exhaustion_p90': round(p90, 1) if p90 else None,
        'predicted_exhaustion_date': (datetime.now(timezone.utc) + timedelta(days=days_median)).isoformat(),
        'recommendation': _recommendation(days_median, p10, p90, fit.confidence, suggested),
    })
