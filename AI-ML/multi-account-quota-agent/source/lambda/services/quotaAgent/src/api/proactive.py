# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""EventBridge path: analyze a quota alert once per cooldown, within a daily budget."""

import json
import logging
import os
import re
from typing import Any, Dict, Optional

from agent.model_capabilities import DEGRADED
from agent.model_config import ModelConfigError
from api import deps
from api.common import audit
from context import RequestContext
from dedupe import SEVERITY_RANK
from errors import AgentOperationError, ErrorCategory
from errors.bedrock import audit_error_for_reason, audit_error_value
from observability import emit_metric
from validation import ResponseSanitizer

logger = logging.getLogger(__name__)

_FIELD_MAX_LEN = 100


def handle_event(ctx: RequestContext, event: Dict[str, Any]) -> Dict[str, Any]:
    detail = event.get('detail') or {}
    status = detail.get('status')
    if status not in SEVERITY_RANK:
        return _ok('Event ignored')

    item = detail.get('check-item-detail') or {}
    quota = {
        'status': status,
        'service': _clean(item.get('Service')),
        'quota_name': _clean(item.get('Limit Name')),
        'quota_code': _clean(item.get('Limit Code') or item.get('Limit Name')),
        'account_id': _clean(event.get('account')),
        'region': _clean(item.get('Region')),
    }
    usage, limit = _number(item.get('Current Usage')), _number(item.get('Limit Amount'))
    quota['utilization_pct'] = round(usage / limit * 100, 1) if limit else None

    admission = deps.deduper().admit(quota['account_id'], quota['region'], quota['service'],
                                     quota['quota_code'], status)
    if not admission.allowed:
        audit(ctx, 'proactive.skipped_dedupe', 'refused', resource=_resource(quota),
              details={'reason': admission.reason, 'status': status})
        emit_metric('ProactiveSkipped', 1, 'Count', {'Reason': admission.reason})
        return _ok('Skipped', reason=admission.reason)

    try:
        model_id = deps.proactive_model_id()
    except ModelConfigError as exc:
        # The model id is missing or malformed: nothing was substituted and nothing was called.
        audit(ctx, 'proactive.analysis', 'error', resource=_resource(quota),
              details={'status': status, 'reason': exc.reason, 'bedrock_error_code': '', 'degraded': []},
              error=audit_error_for_reason(exc.reason))
        emit_metric('ModelConfigError', 1, 'Count')
        return {'statusCode': 500, 'body': json.dumps({'error': 'Failed to process event'})}

    try:
        turn = deps.error_handler().execute_with_retry_sync(
            operation=lambda: deps.agent(model_id, with_sessions=False).invoke(
                _analysis_prompt(quota, usage, limit), ctx.session_id),
            max_retries=2,
            operation_name='proactive_analysis',
        )
    except AgentOperationError as exc:
        agent_error = exc.agent_error
        failure_details: Dict[str, Any] = {'status': status}
        failure_model: Optional[Dict[str, Any]] = None
        reason = (agent_error.details or {}).get('reason')
        if reason:
            failure_details.update({'reason': reason, 'bedrock_error_code': agent_error.details.get('bedrock_error_code', ''),
                                    'degraded': sorted(DEGRADED.disabled(model_id))})
            failure_model = {'model_id': model_id}
        audit(ctx, 'proactive.analysis', 'error', resource=_resource(quota), details=failure_details,
              model=failure_model, error=audit_error_value(agent_error))
        if agent_error.category is ErrorCategory.MODEL_CONFIG:
            emit_metric('ModelConfigError', 1, 'Count')
        return {'statusCode': 500, 'body': json.dumps({'error': 'Failed to process event'})}

    summary = ResponseSanitizer.sanitize_text(turn.message, mask_account_ids=False)
    audit(ctx, 'proactive.analysis', 'success', resource=_resource(quota), details=quota,
          model={k: turn.usage[k] for k in ('model_id', 'input_tokens', 'output_tokens',
                                            'cache_read_tokens', 'cache_write_tokens')},
          tools=turn.tool_calls, response=summary)
    _post_to_slack(quota, status, summary)
    emit_metric('ProactiveAnalysis', 1, 'Count')
    emit_metric(f'ProactiveAnalysis_{status}', 1, 'Count')
    return _ok('Proactive analysis completed')


def _analysis_prompt(quota: Dict[str, Any], usage: float, limit: float) -> str:
    return (
        f"A quota alert was triggered with {quota['status']} status:\n"
        f"- Service: {quota['service']}\n- Quota: {quota['quota_name']}\n- Account: {quota['account_id']}\n"
        f"- Region: {quota['region']}\n- Current Usage: {usage}\n- Limit: {limit}\n\n"
        "Analyze this quota, predict when it might be exhausted, and recommend actions. "
        "Do NOT submit a quota increase request; only recommend."
    )


def _post_to_slack(quota: Dict[str, Any], status: str, summary: str) -> None:
    channel = os.environ.get('SLACK_ALERT_CHANNEL')
    if not channel:
        return
    try:
        from api.slack import slack_integration
        from data.models import QuotaAlert

        integration = slack_integration()
        if integration is None:
            return
        integration.post_proactive_alert(QuotaAlert(
            service_code=quota['service'], quota_code=quota['quota_code'], quota_name=quota['quota_name'],
            account_id=quota['account_id'], region=quota['region'],
            current_utilization_pct=quota['utilization_pct'] or 0.0, status=status, prediction=None,
            recommendation=summary[:500]))
    except Exception:  # noqa: BLE001 - the audited analysis is the product; Slack is best effort
        logger.exception('Slack alert failed')


def _resource(quota: Dict[str, Any]) -> Dict[str, Any]:
    return {key: quota[key] for key in ('account_id', 'region', 'service', 'quota_code')}


def _ok(message: str, **extra: Any) -> Dict[str, Any]:
    return {'statusCode': 200, 'body': json.dumps({'message': message, **extra})}


def _clean(value: Optional[Any]) -> str:
    """Event fields are untrusted text that ends up in a prompt: drop control characters and cap the length."""
    text = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(value if value is not None else 'unknown')).strip()
    return text[:_FIELD_MAX_LEN] or 'unknown'


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
