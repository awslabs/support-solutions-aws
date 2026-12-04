# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Autonomous pipeline orchestrator for Multi-Account Quota Agent.

Runs a 5-step pipeline: Detect -> Predict -> Diagnose -> Act -> Report, for one or more accounts and regions.
Each step feeds the next and produces structured JSON that the frontend visualizes.

Every AWS client comes from the client factory, which authorizes the caller for the account, validates the
region and assumes the spoke role. A failure in one account or region is isolated and reported in the step
payload; the run only fails when no account could be scanned at all. Each step writes an immutable START
record when it begins and one STEP record when it ends (PutItem only), so a crashed step is visible as
failed instead of stuck on "running".
"""

import contextvars
import logging
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional

from accounts.factory import get_client_factory
from accounts.models import HUB_ACCOUNT_ID, HUB_ADDRESSES, is_valid_region
from audit import AuditWriter, events
from audit.redact import redact
from catalog import default_regions
from tools._metrics import provider_usage, usage_providers
from usage_units import usage_scale
from tools.live_quota_scanner import list_quotas as cached_list_quotas
from tools.request_increase import is_increase_approver, submit_quota_increase

logger = logging.getLogger(__name__)

MAX_WORKERS = 4
DETECT_WORKERS = 6  # services scanned at once within one account and region
MAX_ACCOUNTS = 25
MAX_REGIONS = 5
# Caps on what a step returns and stores, so a large fleet cannot exceed response or item size limits.
MAX_DETECT_QUOTAS = 200
MAX_DETECT_ERRORS = 30
PREDICT_PER_TARGET = 5
PREDICT_TOTAL = 20
DIAGNOSE_PER_TARGET = 5
DIAGNOSE_TOTAL = 20
MAX_ACTIONS = 100
MAX_AUTO_INCREASES_PER_RUN = 5
SAFETY_MARGIN_MS = 5000
PROVIDER_CLOCK_EVERY = 10  # quotas between clock checks while plug-in providers read usage

DEFAULT_SERVICES = ['ec2', 'lambda', 'vpc', 'elasticloadbalancing', 'ebs']
_ACCOUNT_ID = re.compile(r'^\d{12}$')
_METRIC_QUERIES_PER_CALL = 500

_SVC_EVENT_MAP = {
    'ec2': ['RunInstances', 'StartInstances', 'AllocateAddress', 'CreateNatGateway'],
    'lambda': ['CreateFunction', 'UpdateFunctionConfiguration', 'PutFunctionConcurrency'],
    'dynamodb': ['CreateTable', 'UpdateTable'],
    'elasticloadbalancing': ['CreateLoadBalancer', 'CreateTargetGroup'],
    'vpc': ['CreateVpc', 'CreateSubnet', 'CreateSecurityGroup', 'CreateInternetGateway'],
    's3': ['CreateBucket'],
    'ebs': ['CreateVolume'],
    'rds': ['CreateDBInstance', 'CreateDBCluster'],
    'ecs': ['CreateCluster', 'RunTask'],
    'eks': ['CreateCluster', 'CreateNodegroup'],
    'sns': ['CreateTopic'],
    'sqs': ['CreateQueue'],
}


class Target(NamedTuple):
    """One account and region to scan. account_id is '' for the hub (the account the agent runs in).

    A registered account is always scanned through its role, even when its id equals the hub's.
    """
    account_id: str
    region: str

    @property
    def label(self) -> str:
        return self.account_id or HUB_ACCOUNT_ID


class NoAccountScanned(RuntimeError):
    """Every requested account and region failed, so there is nothing to report."""


_audit: Optional[AuditWriter] = None


def _get_audit() -> AuditWriter:
    global _audit
    if _audit is None:
        _audit = AuditWriter()
    return _audit


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _normalize_dimensions(usage_metric: dict) -> list:
    """MetricDimensions can be dict or list-of-dict; normalize."""
    dims = usage_metric.get('MetricDimensions', {})
    if isinstance(dims, dict):
        return [{'Name': k, 'Value': v} for k, v in dims.items()]
    if isinstance(dims, list):
        return [{'Name': d['Name'], 'Value': d['Value']}
                for d in dims if isinstance(d, dict) and 'Name' in d and 'Value' in d]
    return []


def _stat_keys(usage_metric: dict):
    rec = usage_metric.get('MetricStatisticRecommendation', 'Maximum')
    if rec.startswith('p') and rec[1:].replace('.', '').isdigit():
        return ([], [rec], rec)
    return ([rec], [], rec)


def _status_for(pct: float) -> str:
    return 'ERROR' if pct >= 90 else ('WARN' if pct >= 80 else 'WATCH')


def _problem(exc: BaseException) -> str:
    """A short, redacted description that is safe to return to the caller."""
    return redact(str(getattr(exc, 'reason', '') or exc))[:200]


def _failure(target: Target, exc: BaseException) -> Dict[str, Any]:
    return {'account_id': target.label, 'region': target.region,
            'error_type': type(exc).__name__, 'message': _problem(exc)}


def _fan_out(fn: Callable[[Target], Any], targets: List[Target]) -> List[tuple]:
    """Run fn for each target on at most MAX_WORKERS threads; returns (target, result, error) in input order.

    Each task runs in a copy of the caller's context so the factory still sees the request context
    (and therefore the actor) on worker threads.
    """
    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(targets))) as pool:
        futures = [(t, pool.submit(contextvars.copy_context().run, fn, t)) for t in targets]
    outcomes = []
    for target, future in futures:
        error = future.exception()
        outcomes.append((target, None if error else future.result(), error))
    return outcomes


def _resolve_targets(config: dict):
    """Turn the requested accounts and regions into scan targets, collecting what had to be skipped."""
    skipped: List[Dict[str, Any]] = []
    # Requested regions, else the legacy single `region` key, else SCAN_REGIONS (or the deployment Region).
    default_regions_ = [config['region']] if config.get('region') else default_regions()

    accounts: List[str] = []
    for raw in config.get('accounts') or ['']:
        account = str(raw or '').strip()
        account = '' if account in HUB_ADDRESSES else account
        if account and not _ACCOUNT_ID.match(account):
            skipped.append({'account_id': account[:20], 'region': '', 'error_type': 'InvalidAccountId',
                            'message': 'account ids are 12 digits'})
        elif account not in accounts:
            accounts.append(account)
    if len(accounts) > MAX_ACCOUNTS:
        skipped.append({'account_id': '', 'region': '', 'error_type': 'TooManyAccounts',
                        'message': f'only the first {MAX_ACCOUNTS} accounts were scanned'})
        accounts = accounts[:MAX_ACCOUNTS]

    regions: List[str] = []
    for raw in config.get('regions') or default_regions_:
        region = str(raw or '').strip()
        if not is_valid_region(region):
            skipped.append({'account_id': '', 'region': region[:20], 'error_type': 'InvalidRegion',
                            'message': 'not a region name such as us-east-1'})
        elif region not in regions:
            regions.append(region)
    if len(regions) > MAX_REGIONS:
        skipped.append({'account_id': '', 'region': '', 'error_type': 'TooManyRegions',
                        'message': f'only the first {MAX_REGIONS} regions were scanned'})
        regions = regions[:MAX_REGIONS]

    return [Target(a, r) for a in accounts for r in regions], skipped, regions


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
def run_pipeline(pipeline_id: str, config: dict, remaining_ms_fn=None, *, ctx: Any = None,
                 factory: Any = None, audit: Optional[AuditWriter] = None) -> Dict[str, Any]:
    """Execute the full autonomous pipeline with timeout headroom and an append-only audit trail.

    Args:
        pipeline_id: Unique ID for this pipeline run.
        config: threshold_pct, services (optional list), accounts (optional list of 12-digit ids; default is the
                account the agent runs in), regions (optional list; default is the default region),
                auto_increase (bool).
        remaining_ms_fn: Optional callable returning Lambda remaining time ms;
                if it returns less than 5000 the pipeline stops with status=timeout.
        ctx, factory, audit: Request context, client factory and audit writer; resolved from the
                environment when omitted.

    Returns:
        Complete pipeline result with all 5 steps.
    """
    ctx = ctx or events.current_context()
    audit = audit or _get_audit()
    factory = factory or get_client_factory()

    threshold = float(config.get('threshold_pct', 60.0))
    if not 0 <= threshold <= 100:
        threshold = 60.0
    services = config.get('services') or [s for s in os.environ.get('SCAN_SERVICES', '').split(',') if s] or DEFAULT_SERVICES
    targets, skipped, regions = _resolve_targets(config)
    accounts = list(dict.fromkeys(t.label for t in targets))
    auto_increase, auto_note = _effective_auto_increase(bool(config.get('auto_increase', False)), ctx)

    started = datetime.now(timezone.utc).isoformat()
    run_config = {
        'threshold_pct': threshold, 'services': services, 'auto_increase': auto_increase,
        'accounts': accounts, 'regions': regions, 'region': regions[0] if regions else '',
    }
    if auto_note:
        run_config['auto_increase_note'] = auto_note
    result: Dict[str, Any] = {
        'pipeline_id': pipeline_id, 'correlation_id': ctx.correlation_id, 'started_at': started,
        'config': run_config, 'steps': {}, 'status': 'running',
    }
    audit.pipeline_start(ctx, pipeline_id, run_config)

    def scan_deadline() -> float:
        """Monotonic time after which a scan must stop listing quotas (the run's remaining time minus the margin)."""
        try:
            remaining_s = (remaining_ms_fn() - SAFETY_MARGIN_MS) / 1000 if remaining_ms_fn else 3600.0
        except Exception:
            remaining_s = 3600.0
        return time.monotonic() + max(remaining_s, 1.0)

    deadline = scan_deadline()

    def out_of_time() -> bool:
        if remaining_ms_fn is None:
            return False
        try:
            return remaining_ms_fn() < SAFETY_MARGIN_MS
        except Exception:
            return False

    def step(name: str, fn: Callable[[], Dict[str, Any]], stored: Callable[[Dict[str, Any]], Dict[str, Any]] = lambda p: p):
        audit.pipeline_step(ctx, pipeline_id, name, 'start')
        try:
            payload = fn()
        except Exception as exc:
            audit.pipeline_step(ctx, pipeline_id, name, 'end', {'error': type(exc).__name__, 'message': _problem(exc)},
                                status='failed')
            raise
        summary = stored(payload)
        audit.pipeline_step(ctx, pipeline_id, name, 'end', summary, status='complete')
        result['steps'][name] = summary
        return payload

    def skip(name: str, reason: str) -> None:
        result['steps'][name] = {'skipped': True, 'reason': reason}
        audit.pipeline_step(ctx, pipeline_id, name, 'end', result['steps'][name], status='skipped')

    def finish(status: str, extra: Dict[str, Any]) -> Dict[str, Any]:
        result['status'] = status
        result['completed_at'] = datetime.now(timezone.utc).isoformat()
        report = result['steps'].get('report') or {}
        detect = result['steps'].get('detect') or {}
        audit.pipeline_step(ctx, pipeline_id, 'META', 'end', {
            'final_status': status, 'severity': report.get('severity', ''), 'services': services,
            'quotas_found': detect.get('quotas_found', 0), 'accounts': accounts, 'regions': regions,
            'completed_at': result['completed_at'], **extra,
        }, status={'complete': 'complete', 'timeout': 'timeout'}.get(status, 'failed'))
        return result

    try:
        detect = step('detect', lambda: _step_detect(factory, targets, skipped, threshold, services, out_of_time, deadline),
                      stored=_summarize_detect)
        result['account_errors'] = detect['account_errors']

        if not detect['quotas']:
            skip('predict', 'No quotas above threshold')
            skip('diagnose', 'No quotas to diagnose')
            skip('act', 'No actions needed')
            step('report', lambda: _step_report(detect, {}, {}))
            return finish('complete', {})

        if out_of_time():
            return finish('timeout', {})
        predict = step('predict', lambda: _step_predict(factory, detect['quotas']))

        if out_of_time():
            return finish('timeout', {})
        step('diagnose', lambda: _step_diagnose(factory, detect['quotas']))

        step('act', lambda: _step_act(detect['quotas'], auto_increase, ctx, pipeline_id, factory, audit))
        step('report', lambda: _step_report(detect, predict, result['steps']['act']))
        return finish('complete', {})
    except Exception as exc:
        logger.error('Pipeline %s failed: %s', pipeline_id, type(exc).__name__, exc_info=True)
        result['error'] = type(exc).__name__
        result['message'] = _problem(exc)
        return finish('failed', {'error': type(exc).__name__, 'message': _problem(exc)})


def _effective_auto_increase(requested: bool, ctx: Any):
    """Automatic increases need the deployment flag and an approver; otherwise the run only recommends."""
    if not requested:
        return False, ''
    if os.environ.get('ALLOW_QUOTA_INCREASE', 'false').lower() != 'true':
        return False, 'auto_increase was downgraded to recommend-only: ALLOW_QUOTA_INCREASE is not enabled'
    if not is_increase_approver(ctx):
        return False, 'auto_increase was downgraded to recommend-only: the caller is not in the approver group'
    return True, ''


# ---------------------------------------------------------------------------
# Step 1: detect
# ---------------------------------------------------------------------------
def _list_quotas(sq, target: 'Target', service: str, deadline: float) -> List[dict]:
    """Every quota of a service that has a limit, from the shared cache when it is fresh.

    The chat tools and the fleet scan read and fill the same cache entries, so a scheduled scan keeps the lists of
    big services (Bedrock lists over a thousand quotas, about twenty seconds) warm for interactive use.
    """
    quotas, _state = cached_list_quotas(sq, target.label, target.region, service, deadline)
    return [q for q in quotas if (q.get('Value') or 0) > 0]


def _provider_usages(factory, target: 'Target', service: str, quotas: List[dict],
                     out_of_time: Callable[[], bool]) -> Dict[str, tuple]:
    """Usage that plug-in providers report for quotas Service Quotas has no usage metric for (Bedrock tokens per minute).

    Asked before CloudWatch, like the chat scan tool does, so the pipeline and the chat see the same quotas.
    """
    found: Dict[str, tuple] = {}
    if not usage_providers():
        return found
    for index, quota in enumerate(quotas):
        if index % PROVIDER_CLOCK_EVERY == PROVIDER_CLOCK_EVERY - 1 and out_of_time():
            raise TimeoutError('time budget exceeded while reading plug-in usage')
        sample = provider_usage(service, quota, account_id=target.account_id, region=target.region, factory=factory)
        if sample:
            found[quota['QuotaCode']] = sample
    return found


def _latest_usage(cw, quotas: List[dict]) -> Dict[int, Optional[float]]:
    """Latest hourly datapoint per quota from the last 6 hours, fetched in batches with GetMetricData."""
    now = datetime.now(timezone.utc)
    queries = []
    for index, quota in enumerate(quotas):
        um = quota['UsageMetric']
        queries.append({
            'Id': f'q{index}',
            'MetricStat': {
                'Metric': {'Namespace': um['MetricNamespace'], 'MetricName': um['MetricName'],
                           'Dimensions': _normalize_dimensions(um)},
                'Period': 3600,
                'Stat': um.get('MetricStatisticRecommendation', 'Maximum'),
            },
            'ReturnData': True,
        })

    points: Dict[str, List[tuple]] = {}
    for start in range(0, len(queries), _METRIC_QUERIES_PER_CALL):
        kwargs = {'MetricDataQueries': queries[start:start + _METRIC_QUERIES_PER_CALL],
                  'StartTime': now - timedelta(hours=6), 'EndTime': now, 'ScanBy': 'TimestampDescending'}
        while True:
            page = cw.get_metric_data(**kwargs)
            for series in page.get('MetricDataResults', []):
                points.setdefault(series['Id'], []).extend(zip(series.get('Timestamps', []), series.get('Values', [])))
            if not page.get('NextToken'):
                break
            kwargs['NextToken'] = page['NextToken']

    return {i: (max(points[f'q{i}'], key=lambda p: p[0])[1] * usage_scale(quotas[i], 3600) if points.get(f'q{i}') else None)
            for i in range(len(quotas))}


def _detect_service(factory, target: Target, sq, cw, service: str, threshold: float,
                    out_of_time: Callable[[], bool], deadline: float) -> Dict[str, Any]:
    """Scan one service of one target: its rows, or why it could not be scanned. Never raises."""
    if out_of_time():
        return {'service': service, 'status': 'time'}
    try:
        listed = _list_quotas(sq, target, service, deadline)
        provided = _provider_usages(factory, target, service, listed, out_of_time)
        candidates = [q for q in listed if q.get('UsageMetric') and q['QuotaCode'] not in provided]
        usage = _latest_usage(cw, candidates)
    except TimeoutError:
        return {'service': service, 'status': 'time'}
    except Exception as exc:
        return {'service': service, 'status': 'error',
                'error': {'service': service, 'error_type': type(exc).__name__, 'message': _problem(exc)}}
    measured = [(quota, usage.get(index), 'cloudwatch') for index, quota in enumerate(candidates)]
    measured += [(q, *provided[q['QuotaCode']]) for q in listed if q['QuotaCode'] in provided]
    rows: List[dict] = []
    for quota, current, source in measured:
        if current is None:
            continue
        limit_val = float(quota['Value'])
        pct = (current / limit_val) * 100
        if pct >= threshold:
            row = {
                'account_id': target.label, 'region': target.region, 'service': service,
                'quota_name': quota.get('QuotaName', ''), 'quota_code': quota.get('QuotaCode', ''),
                'current_usage': round(current, 4), 'limit': limit_val, 'utilization_pct': round(pct, 2),
                'status': _status_for(pct), 'adjustable': quota.get('Adjustable', False),
            }
            if source != 'cloudwatch':
                row['usage_source'] = source
            rows.append(row)
    return {'service': service, 'status': 'ok', 'rows': rows}


def _detect_target(factory, target: Target, threshold: float, services: List[str],
                   out_of_time: Callable[[], bool], deadline: Optional[float] = None) -> Dict[str, Any]:
    """Scan the services of one target on DETECT_WORKERS threads; results keep the order of `services`."""
    deadline = time.monotonic() + 3600 if deadline is None else deadline
    sq = factory.client('service-quotas', account_id=target.account_id, region=target.region)
    cw = factory.client('cloudwatch', account_id=target.account_id, region=target.region)
    if services:
        with ThreadPoolExecutor(max_workers=min(DETECT_WORKERS, len(services))) as pool:
            futures = [pool.submit(contextvars.copy_context().run, _detect_service, factory, target, sq, cw, service,
                                   threshold, out_of_time, deadline) for service in services]
        results = [future.result() for future in futures]
    else:
        results = []

    quotas: List[dict] = []
    errors: List[dict] = []
    scanned: List[str] = []
    incomplete = False
    for result in results:
        if result['status'] == 'ok':
            scanned.append(result['service'])
            quotas.extend(result['rows'])
        elif result['status'] == 'error':
            errors.append(result['error'])
        elif not incomplete:  # one entry says the scan stopped early; the services after it were not attempted
            errors.append({'service': result['service'], 'error_type': 'TimeBudget',
                           'message': 'scan stopped early to stay within the time limit'})
            incomplete = True
        else:
            incomplete = True
    return {'quotas': quotas, 'errors': errors, 'services_scanned': scanned, 'incomplete': incomplete}


def _step_detect(factory, targets: List[Target], skipped: List[dict], threshold: float, services: List[str],
                 out_of_time: Callable[[], bool], deadline: Optional[float] = None) -> Dict[str, Any]:
    """Scan live quotas for every target; a failed target is reported, not raised."""
    if not targets:
        raise NoAccountScanned('no valid account and region to scan')
    outcomes = _fan_out(lambda t: _detect_target(factory, t, threshold, services, out_of_time, deadline), targets)

    quotas: List[dict] = []
    errors: List[dict] = []
    account_errors = list(skipped)
    by_account: List[dict] = []
    scanned_services = set()
    incomplete = False
    for target, outcome, error in outcomes:
        if error is not None:
            account_errors.append(_failure(target, error))
            by_account.append({'account_id': target.label, 'region': target.region, 'status': 'error', 'quotas_found': 0})
            continue
        quotas.extend(outcome['quotas'])
        errors.extend({**e, 'account_id': target.label, 'region': target.region} for e in outcome['errors'])
        scanned_services.update(outcome['services_scanned'])
        incomplete = incomplete or outcome['incomplete']
        by_account.append({'account_id': target.label, 'region': target.region, 'status': 'ok',
                           'quotas_found': len(outcome['quotas']), 'services_scanned': len(outcome['services_scanned'])})

    if len(account_errors) - len(skipped) == len(targets):
        raise NoAccountScanned(f'none of the {len(targets)} account and region combinations could be scanned')

    quotas.sort(key=lambda q: q['utilization_pct'], reverse=True)
    return {
        'services_scanned': len(scanned_services),
        'quotas_found': len(quotas),
        'quotas': quotas,
        'errors': errors[:MAX_DETECT_ERRORS],
        'errors_total': len(errors),
        'by_account': by_account,
        'account_errors': account_errors,
        'incomplete': incomplete,
        'region': targets[0].region,
        'regions': list(dict.fromkeys(t.region for t in targets)),
    }


def _summarize_detect(detect: Dict[str, Any]) -> Dict[str, Any]:
    """What is returned and stored for the detect step: the most utilized quotas, with the true total kept."""
    kept = detect['quotas'][:MAX_DETECT_QUOTAS]
    return {**detect, 'quotas': kept, 'quotas_returned': len(kept), 'quotas_truncated': len(kept) < len(detect['quotas'])}


# ---------------------------------------------------------------------------
# Step 2: predict
# ---------------------------------------------------------------------------
def _targets_of(quotas: List[dict], per_target: int) -> Dict[Target, List[dict]]:
    """Group quotas by the target they came from, keeping the most utilized few for each."""
    grouped: Dict[Target, List[dict]] = {}
    for quota in quotas:
        account = '' if quota['account_id'] == HUB_ACCOUNT_ID else quota['account_id']
        bucket = grouped.setdefault(Target(account, quota['region']), [])
        if len(bucket) < per_target:
            bucket.append(quota)
    return grouped


def _predict_quota(sq, cw, q: dict) -> dict:
    """Linear regression on 14 days of hourly usage with an R-squared confidence label."""
    import numpy as np

    quota_info = sq.get_service_quota(ServiceCode=q['service'], QuotaCode=q['quota_code'])['Quota']
    um = quota_info.get('UsageMetric')
    if not um:
        return {**q, 'prediction': 'no_usage_metric', 'days_to_exhaustion': None, 'confidence': 'none'}

    stats, ext_stats, stat_key = _stat_keys(um)
    kwargs = {
        'Namespace': um['MetricNamespace'],
        'MetricName': um['MetricName'],
        'Dimensions': _normalize_dimensions(um),
        'StartTime': datetime.now(timezone.utc) - timedelta(days=14),
        'EndTime': datetime.now(timezone.utc),
        'Period': 3600,
    }
    if stats:
        kwargs['Statistics'] = stats
    if ext_stats:
        kwargs['ExtendedStatistics'] = ext_stats
    resp = cw.get_metric_statistics(**kwargs)
    points = sorted(resp.get('Datapoints', []), key=lambda d: d['Timestamp'])
    if len(points) < 3:
        return {**q, 'prediction': 'insufficient_data', 'days_to_exhaustion': None,
                'data_points': len(points), 'confidence': 'low'}

    values = np.array([p.get(stat_key, 0) for p in points], dtype=float) * usage_scale(quota_info, 3600)
    x = np.arange(len(values), dtype=float)
    coeffs = np.polyfit(x, values, 1)
    slope_per_day = float(coeffs[0]) * 24

    yhat = np.polyval(coeffs, x)
    ss_res = float(np.sum((values - yhat) ** 2))
    ss_tot = float(np.sum((values - values.mean()) ** 2))
    r_squared = 1 - (ss_res / ss_tot) if ss_tot > 0 else 0.0

    if len(points) >= 48 and r_squared >= 0.7:
        confidence = 'high'
    elif len(points) >= 24 and r_squared >= 0.4:
        confidence = 'medium'
    else:
        confidence = 'low'

    base = {**q, 'data_points': len(points), 'growth_rate_per_day': round(slope_per_day, 4),
            'r_squared': round(r_squared, 3), 'confidence': confidence}
    # A flat series still fits a slope of floating point noise; ignore anything under a millionth of the limit per day.
    if slope_per_day <= max(1e-9, q['limit'] * 1e-6):
        return {**base, 'trend': 'stable_or_decreasing', 'days_to_exhaustion': None}

    remaining = q['limit'] - q['current_usage']
    days = remaining / slope_per_day
    residual_std = float(np.std(values - yhat)) if len(values) > 1 else 0.0
    lower_slope = max(slope_per_day * 0.7, slope_per_day - residual_std * 24 / max(len(values), 1))
    upper_slope = slope_per_day * 1.3 + residual_std * 24 / max(len(values), 1)
    return {
        **base,
        'trend': 'increasing',
        'days_to_exhaustion': round(days, 1) if days > 0 else None,
        'days_to_exhaustion_p10': round(remaining / upper_slope, 1) if upper_slope > 0 else None,
        'days_to_exhaustion_p90': round(remaining / lower_slope, 1) if lower_slope > 0 else None,
    }


def _predict_target(factory, target: Target, quotas: List[dict]) -> List[dict]:
    sq = factory.client('service-quotas', account_id=target.account_id, region=target.region)
    cw = factory.client('cloudwatch', account_id=target.account_id, region=target.region)
    predictions = []
    for q in quotas:
        try:
            predictions.append(_predict_quota(sq, cw, q))
        except Exception as exc:
            predictions.append({**q, 'prediction': 'error', 'error_type': type(exc).__name__,
                                'message': _problem(exc), 'days_to_exhaustion': None, 'confidence': 'none'})
    return predictions


def _step_predict(factory, quotas: List[dict]) -> Dict[str, Any]:
    """Predict exhaustion for the most utilized quotas of each account and region."""
    grouped = _targets_of(quotas, PREDICT_PER_TARGET)
    predictions: List[dict] = []
    account_errors: List[dict] = []
    for target, found, error in _fan_out(lambda t: _predict_target(factory, t, grouped[t]), list(grouped)):
        if error is not None:
            account_errors.append(_failure(target, error))
        else:
            predictions.extend(found)

    predictions.sort(key=lambda p: p['utilization_pct'], reverse=True)
    urgent = [p for p in predictions if p.get('days_to_exhaustion') and p['days_to_exhaustion'] < 14]
    kept = predictions[:PREDICT_TOTAL]
    return {'predictions': kept, 'urgent_count': len(urgent), 'predictions_truncated': len(kept) < len(predictions),
            'account_errors': account_errors}


# ---------------------------------------------------------------------------
# Step 3: diagnose
# ---------------------------------------------------------------------------
def _diagnose_target(factory, target: Target, quotas: List[dict]) -> List[dict]:
    """Correlate quota usage with CloudTrail events from the last 24 hours."""
    ct = factory.client('cloudtrail', account_id=target.account_id, region=target.region)
    lookups: Dict[str, List[dict]] = {}
    diagnoses = []
    for q in quotas:
        events_found: List[dict] = []
        principals: Counter = Counter()
        errors: List[dict] = []
        for event_name in _SVC_EVENT_MAP.get(q['service'], []):
            if event_name not in lookups:
                try:
                    now = datetime.now(timezone.utc)
                    resp = ct.lookup_events(
                        LookupAttributes=[{'AttributeKey': 'EventName', 'AttributeValue': event_name}],
                        StartTime=now - timedelta(hours=24), EndTime=now, MaxResults=10)
                    lookups[event_name] = resp.get('Events', [])
                except Exception as exc:
                    errors.append({'event_name': event_name, 'error_type': type(exc).__name__, 'message': _problem(exc)[:120]})
                    continue
            for ev in lookups[event_name]:
                user = ev.get('Username', 'unknown')
                principals[user] += 1
                when = ev.get('EventTime')
                events_found.append({'event_name': ev.get('EventName'), 'user': user,
                                     'time': when.isoformat() if hasattr(when, 'isoformat') else str(when)})

        top_principals = [{'principal': p, 'count': c} for p, c in principals.most_common(5)]
        if events_found:
            root_cause = (f"Found {len(events_found)} related API calls in last 24h; "
                          f"top caller: {top_principals[0]['principal']} ({top_principals[0]['count']} calls)")
        else:
            root_cause = 'No recent API activity detected - usage may be steady-state or driven by long-lived resources'
        diagnoses.append({
            'account_id': q['account_id'], 'region': q['region'], 'service': q['service'],
            'quota_name': q['quota_name'], 'utilization_pct': q['utilization_pct'],
            'related_events': events_found[:8], 'top_principals': top_principals,
            'root_cause': root_cause, 'errors': errors,
        })
    return diagnoses


def _step_diagnose(factory, quotas: List[dict]) -> Dict[str, Any]:
    grouped = _targets_of(quotas, DIAGNOSE_PER_TARGET)
    diagnoses: List[dict] = []
    account_errors: List[dict] = []
    for target, found, error in _fan_out(lambda t: _diagnose_target(factory, t, grouped[t]), list(grouped)):
        if error is not None:
            account_errors.append(_failure(target, error))
        else:
            diagnoses.extend(found)

    diagnoses.sort(key=lambda d: d['utilization_pct'], reverse=True)
    kept = diagnoses[:DIAGNOSE_TOTAL]
    return {'diagnoses': kept, 'diagnoses_truncated': len(kept) < len(diagnoses), 'account_errors': account_errors}


# ---------------------------------------------------------------------------
# Step 4: act
# ---------------------------------------------------------------------------
def _action_for(q: dict, result: Dict[str, Any]) -> Dict[str, Any]:
    base = {'account_id': q['account_id'], 'region': q['region'], 'service': q['service'],
            'quota_name': q['quota_name'], 'quota_code': q['quota_code']}
    status = result.get('status')
    if status == 'ALREADY_PENDING':
        return {**base, 'action': 'already_pending',
                'reason': 'A pending or in-progress request already exists for this quota'}
    if status == 'ERROR':
        return {**base, 'action': 'increase_failed', 'error_code': result.get('error_code'), 'error': result.get('message')}
    if result.get('request_id'):
        return {**base, 'action': 'increase_requested', 'request_id': result['request_id'],
                'current_limit': q['limit'], 'requested_limit': result['desired_value'], 'status': status}
    return {**base, 'action': 'increase_refused', 'status': status, 'reason': result.get('reason')}


def _step_act(quotas: List[dict], auto_increase: bool, ctx: Any, pipeline_id: str, factory, audit) -> Dict[str, Any]:
    """Recommend increases for critical adjustable quotas; submit them only when auto_increase is in force.

    Submissions go through the same checks as the request_quota_increase tool (approver, confirmation,
    cap, duplicate check, audit before call). At most MAX_AUTO_INCREASES_PER_RUN are sent per run.
    """
    actions: List[dict] = []
    submitted = 0
    for q in quotas:
        if q['utilization_pct'] < 80:
            continue
        base = {'account_id': q['account_id'], 'region': q['region'], 'service': q['service'],
                'quota_name': q['quota_name']}
        if not q.get('adjustable'):
            actions.append({**base, 'action': 'manual_review_needed', 'reason': 'Quota is not adjustable'})
            continue

        recommended = round(q['limit'] * 1.5, 2)
        if not auto_increase or submitted >= MAX_AUTO_INCREASES_PER_RUN:
            actions.append({**base, 'quota_code': q['quota_code'], 'action': 'increase_recommended',
                            'current_limit': q['limit'], 'recommended_limit': recommended,
                            'utilization_pct': q['utilization_pct']})
            continue

        submitted += 1
        result = submit_quota_increase(
            ctx, q['service'], q['quota_code'], recommended, confirm='yes',
            account_id='' if q['account_id'] == HUB_ACCOUNT_ID else q['account_id'], region=q['region'],
            reason=f"Automatic increase from pipeline {pipeline_id}: usage at {q['utilization_pct']}% of {q['limit']}",
            audit=audit, factory=factory)
        actions.append(_action_for(q, result))

    kept = actions[:MAX_ACTIONS]
    counts = Counter(a['action'] for a in actions)
    return {
        'actions_taken': counts['increase_requested'],
        'actions_recommended': counts['increase_recommended'],
        'actions_skipped_pending': counts['already_pending'],
        'actions_failed': counts['increase_failed'],
        'actions_refused': counts['increase_refused'],
        'actions': kept,
        'actions_truncated': len(kept) < len(actions),
    }


# ---------------------------------------------------------------------------
# Step 5: report
# ---------------------------------------------------------------------------
def _severity_of(quotas: List[dict]) -> str:
    statuses = {q['status'] for q in quotas}
    return 'CRITICAL' if 'ERROR' in statuses else ('WARNING' if 'WARN' in statuses else 'HEALTHY')


def _step_report(detect: Dict[str, Any], predict: Dict[str, Any], act: Dict[str, Any]) -> Dict[str, Any]:
    """Executive summary; overall severity is the worst severity across all accounts and regions."""
    quotas = detect.get('quotas', [])
    error_count = len([q for q in quotas if q['status'] == 'ERROR'])
    warn_count = len([q for q in quotas if q['status'] == 'WARN'])
    urgent = predict.get('urgent_count', 0)
    severity = _severity_of(quotas)

    by_account = []
    for entry in detect.get('by_account', []):
        mine = [q for q in quotas if q['account_id'] == entry['account_id'] and q['region'] == entry['region']]
        by_account.append({
            'account_id': entry['account_id'], 'region': entry['region'],
            'severity': _severity_of(mine) if entry['status'] == 'ok' else 'UNKNOWN',
            'critical': len([q for q in mine if q['status'] == 'ERROR']),
            'warning': len([q for q in mine if q['status'] == 'WARN']),
            'quotas_found': len(mine),
        })

    unscanned = len(detect.get('account_errors', []))
    # errors is capped for size; errors_total is the true number of services that could not be read.
    scan_errors = int(detect.get('errors_total', len(detect.get('errors', []))))
    scope = f"{len(by_account)} account/region combination(s)" if len(by_account) > 1 else detect.get('region', 'unknown')
    summary_lines = [
        f"Multi-Account Quota Agent Pipeline Report - {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"Scanned {detect.get('services_scanned', 0)} services in {scope}, found {detect.get('quotas_found', 0)} quotas above threshold",
        f"Status: {error_count} CRITICAL, {warn_count} WARNING, {urgent} predicted to exhaust within 14 days",
    ]
    if unscanned:
        summary_lines.append(f"Coverage is partial: {unscanned} account or region request(s) could not be scanned (see detect.account_errors)")
    if act.get('actions_taken', 0) > 0:
        summary_lines.append(f"Actions: {act['actions_taken']} quota increase requests submitted automatically")
    elif act.get('actions_recommended', 0) > 0:
        summary_lines.append(f"Recommendations: {act['actions_recommended']} quota increases recommended (auto-increase disabled)")
    if act.get('actions_skipped_pending', 0) > 0:
        summary_lines.append(f"Skipped: {act['actions_skipped_pending']} actions already pending")
    if scan_errors:
        summary_lines.append(f"Coverage is partial: {scan_errors} service scan(s) failed or were cut short (see detect.errors)")

    return {
        'severity': severity,
        'summary': '\n'.join(summary_lines),
        'error_count': error_count,
        'warn_count': warn_count,
        'urgent_exhaustions': urgent,
        'by_account': by_account,
        'coverage': 'partial' if unscanned or scan_errors or detect.get('incomplete') else 'complete',
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
