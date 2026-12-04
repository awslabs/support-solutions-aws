# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pipeline routes: run a pipeline, read one run, list the caller's runs, read audit events."""

import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from api import deps
from api.common import audit, is_approver, parse_selection, resolve_selection, start_request
from api.http import ApiError, json_body
from context import RequestContext
from observability import emit_metric
from pipeline.orchestrator import SAFETY_MARGIN_MS, run_pipeline

logger = logging.getLogger(__name__)

Result = Tuple[int, Optional[Dict[str, Any]]]

_PIPELINE_ID_RE = re.compile(r'^[a-zA-Z0-9-]{8,40}$')
_CORRELATION_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
DEFAULT_RUN_LIMIT = 20
MAX_RUN_LIMIT = 100
MAX_SERVICES = 30
_SERVICE_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
# API Gateway cuts a call at 29 s but does not stop the Lambda. The inline run therefore stops starting work
# after this much wall-clock time and returns a partial report (status 'timeout') inside the gateway window.
API_BUDGET_MS = 24_000


def api_budget_remaining_ms(lambda_context: Any, started: float, budget_ms: int = API_BUDGET_MS):
    """remaining_ms_fn for run_pipeline: the smaller of the Lambda's own clock and the API budget.

    run_pipeline stops when fewer than SAFETY_MARGIN_MS remain, so the margin is added back to make the
    budget the real amount of working time.
    """
    def remaining() -> float:
        spent_ms = (time.monotonic() - started) * 1000
        left = budget_ms + SAFETY_MARGIN_MS - spent_ms
        try:
            return min(left, lambda_context.get_remaining_time_in_millis())
        except Exception:  # noqa: BLE001 - no Lambda clock (tests, local runs): the API budget still applies
            return left
    return remaining


def start(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    started = time.monotonic()
    body = json_body(event)
    threshold = _threshold(body.get('threshold_pct', 60.0))
    services = _services(body.get('services'))
    selectors, regions = parse_selection(body)
    # Selectors become at most 25 account ids the caller may use: the orchestrator keeps its
    # 12-digit check and never sees a selector. A selection that matched more is reported in the answer.
    selection = resolve_selection(ctx, selectors)
    start_request(ctx)   # a pipeline run counts against the same per-user daily cap as a chat turn

    config = {
        'threshold_pct': threshold,
        'services': services,
        'accounts': list(selection.account_ids),
        'regions': regions,
        'auto_increase': bool(body.get('auto_increase', False)),
        'actor_arn': f'cognito:{ctx.actor.username or ctx.actor.email or ctx.actor.sub}',
    }
    try:
        result = run_pipeline(str(uuid.uuid4()), config, remaining_ms_fn=api_budget_remaining_ms(lambda_context, started))
    except Exception as exc:  # noqa: BLE001 - reported with the correlation id, details stay in the logs
        logger.exception('Pipeline execution failed')
        raise ApiError(500, 'pipeline_failed', 'Pipeline execution failed') from exc
    emit_metric('PipelineExecution', 1, 'Count', {'Status': str(result.get('status', 'unknown'))})
    if selection.truncated:
        result['selection'] = selection.summary()
    return 200, result


def status(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    pipeline_id = (event.get('queryStringParameters') or {}).get('pipeline_id', '')
    if not _PIPELINE_ID_RE.match(pipeline_id):
        raise ApiError(400, 'invalid_request', 'pipeline_id required (alphanumeric, 8-40 chars)')
    run = deps.audit_reader().get_pipeline(pipeline_id, ctx.actor.sub, is_approver(ctx))
    if run is None:
        # The same answer for "no such run" and "someone else's run" so ids cannot be probed.
        raise ApiError(404, 'not_found', 'Pipeline run not found')
    return 200, run


def runs(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    raw = (event.get('queryStringParameters') or {}).get('limit', str(DEFAULT_RUN_LIMIT))
    try:
        limit = int(raw)
    except ValueError as exc:
        raise ApiError(400, 'invalid_request', 'limit must be an integer') from exc
    if not 1 <= limit <= MAX_RUN_LIMIT:
        raise ApiError(400, 'invalid_request', f'limit must be between 1 and {MAX_RUN_LIMIT}')
    return 200, {'runs': deps.audit_reader().list_runs(ctx.actor.sub, limit)}


def audit_events(ctx: RequestContext, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    queried = (event.get('queryStringParameters') or {}).get('correlation_id', '')
    if not _CORRELATION_ID_RE.match(queried):
        raise ApiError(400, 'invalid_request', 'correlation_id required (8-64 letters, digits or hyphens)')
    events = deps.audit_reader().events_for_correlation(queried, ctx.actor.sub, is_approver(ctx))
    audit(ctx, 'audit.read', 'success', details={'queried_correlation_id': queried, 'returned': len(events)})
    return 200, {'queried_correlation_id': queried, 'events': events}


def _services(raw: Any) -> Optional[List[str]]:
    """The requested service codes, de-duplicated in order and bounded, or None for the deployment defaults."""
    if raw is None:
        return None
    if not isinstance(raw, list) or any(not isinstance(s, str) for s in raw):
        raise ApiError(400, 'invalid_request', 'services must be a list of strings')
    codes = list(dict.fromkeys(s.strip() for s in raw))
    if len(codes) > MAX_SERVICES:
        raise ApiError(400, 'invalid_request', f'services accepts at most {MAX_SERVICES} distinct service codes')
    if any(not _SERVICE_CODE_RE.match(c) for c in codes):
        raise ApiError(400, 'invalid_request', 'services must be Service Quotas service codes such as ec2')
    return codes


def _threshold(raw: Any) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, 'invalid_request', 'threshold_pct must be a number 0-100') from exc
    if not 0 <= value <= 100:
        raise ApiError(400, 'invalid_request', 'threshold_pct must be a number 0-100')
    return value
