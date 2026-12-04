# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Direct-invoke model probe: one tiny tool-using call that proves the configured model works.

The event is `{"service_quota_agent_action": "model_probe", "model": "chat" | "scan"}` and is routed here by lambda_handler
and by the fleet scanner handler. The probe builds the model exactly as the chat agent (or the scan summary) does,
asks it to call a one-tool agent once, and reports the outcome. Success needs the tool to have been called, which is what
Multi-Account Quota Agent needs from a model. When the guardrail of the stack answers instead of the model (stop reason
guardrail_intervened, no tool call) the outcome is `guardrail_blocked`: the model was not tested, and it is not blamed.
The response holds no prompt text, credentials or account ids, and each probe is audited as `model.probe`. One probe used
about 1,250 input and 70 output tokens with the default model (measured on 2026-10-13).
"""

import dataclasses
import functools
import logging
import os
import time
from typing import Any, Dict, List, Optional

from strands import Agent, tool
from strands.models import BedrockModel

from agent.core import MAX_DEGRADE_RETRIES_PER_TURN, MAX_OUTPUT_TOKENS
from agent.model_capabilities import (DEGRADED, SCAN_MAX_OUTPUT_TOKENS, degradable_feature, degrade_note, model_kwargs,
                                      profile_for)
from agent.model_config import (GuardrailConfigError, ModelConfigError, chat_model_id_from_env, guardrail_settings,
                                scan_model_id_from_env)
from context import Actor, RequestContext
from errors.bedrock import audit_error_for_reason, classify_model_error, describe_model_problem
from observability import emit_metric

logger = logging.getLogger(__name__)

PROBE_ACTOR_SUB = 'system:model-probe'
# Plain sentences on purpose. The stack's own guardrail blocked the first version of both texts (an imperative that
# commands the model, "Follow the instruction exactly", a role assignment) as a prompt attack of high confidence. This
# wording passed on a real deployment.
PROBE_PROMPT = 'Please check connectivity by calling the echo tool once with the word ok.'
PROBE_SYSTEM_PROMPT = 'This is a connectivity check of a quota monitoring service. Keep every answer short.'
GUARDRAIL_STOP_REASON = 'guardrail_intervened'
ROLES = ('chat', 'scan')


@tool
def echo(text: str) -> str:
    """Return the text unchanged."""
    return text


@functools.lru_cache(maxsize=1)
def _audit_writer() -> Any:
    from audit import AuditWriter
    return AuditWriter()


def handle(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Run the probe for event['model'] ('chat', or 'scan' by default) under the synthetic actor system:model-probe."""
    which = str((event or {}).get('model') or 'scan')
    base = RequestContext.from_eventbridge(event or {}, context)
    ctx = dataclasses.replace(base, actor=Actor(sub=PROBE_ACTOR_SUB, username='model-probe', email='', groups=(),
                                                source_ip='', user_agent_hash=''))
    return run_probe(which, ctx)


def run_probe(which: str, ctx: Optional[RequestContext]) -> Dict[str, Any]:
    """Build the model and a one-tool agent for `which` ('chat' or 'scan'), call it once and report the outcome."""
    ctx = ctx or RequestContext.system()
    region = os.environ.get('AWS_REGION', '')
    if which not in ROLES:
        return _failure(ctx, which, '', region, 'invalid_role', '', 'The model to probe must be chat or scan.')
    try:
        model_id = chat_model_id_from_env() if which == 'chat' else scan_model_id_from_env()
    except ModelConfigError as exc:
        return _failure(ctx, which, '', region, exc.reason, '', describe_model_problem(exc.reason, '', region))

    started = time.monotonic()
    degraded_this_probe: List[str] = []
    attempts = 0
    while True:
        try:
            agent = Agent(model=_build_model(which, model_id, region), tools=[echo], system_prompt=PROBE_SYSTEM_PROMPT,
                          callback_handler=None)
        except GuardrailConfigError:
            return _failure(ctx, which, model_id, region, 'guardrail_not_configured', '',
                            'The guardrail settings are incomplete: a published BEDROCK_GUARDRAIL_VERSION is required.')
        try:
            result = agent(PROBE_PROMPT)
            break
        except Exception as exc:  # noqa: BLE001 - every failure is reported as data
            feature = degradable_feature(exc)
            if (feature is not None and attempts < MAX_DEGRADE_RETRIES_PER_TURN
                    and not agent.event_loop_metrics.tool_metrics and DEGRADED.add(model_id, feature)):
                attempts += 1
                degraded_this_probe.append(feature)
                logger.warning(degrade_note(feature, model_id, exc))
                emit_metric('ModelFeatureDegraded', 1, 'Count')
                continue
            problem = classify_model_error(exc)
            reason = problem.reason if problem else 'unrecognized_error'
            return _failure(ctx, which, model_id, region, reason, problem.error_code if problem else '',
                            describe_model_problem(reason, model_id, region), latency_ms=_elapsed_ms(started))

    latency_ms = _elapsed_ms(started)
    tool_call = _tool_was_called(agent)
    if not tool_call and getattr(result, 'stop_reason', '') == GUARDRAIL_STOP_REASON:
        # The guardrail of the stack answered instead of the model: nothing was learned about the model, and blaming it for
        # a missing tool call would send the operator to the wrong place.
        return _failure(ctx, which, model_id, region, 'guardrail_blocked', '',
                        describe_model_problem('guardrail_blocked', model_id, region), latency_ms=latency_ms)
    if not tool_call:
        # The model answered without calling the tool: it is reachable, but it is not usable for Multi-Account Quota Agent.
        return _failure(ctx, which, model_id, region, 'tool_use_unsupported', '',
                        describe_model_problem('tool_use_unsupported', model_id, region), latency_ms=latency_ms)
    usage = dict(getattr(getattr(result, 'metrics', None), 'accumulated_usage', None) or {})
    tokens = {
        'input_tokens': int(usage.get('inputTokens', 0)),
        'output_tokens': int(usage.get('outputTokens', 0)),
        'cache_read_tokens': int(usage.get('cacheReadInputTokens', 0)),
        'cache_write_tokens': int(usage.get('cacheWriteInputTokens', 0)),
    }
    degraded = sorted(DEGRADED.disabled(model_id))
    _audit(ctx, which, 'success', model={'model_id': model_id, **tokens}, latency_ms=latency_ms,
           details={'tool_call': True, 'degraded': degraded, 'reason': ''})
    return {'ok': True, 'model_id': model_id, 'role': which, 'region': region, 'tool_call': True,
            'input_tokens': tokens['input_tokens'], 'output_tokens': tokens['output_tokens'],
            'latency_ms': latency_ms, 'degraded': degraded}


def _build_model(which: str, model_id: str, region: str) -> BedrockModel:
    profile = profile_for(model_id)
    disabled = DEGRADED.disabled(model_id)
    cache_enabled = which == 'chat' and os.environ.get('ENABLE_PROMPT_CACHE', 'true').lower() == 'true'
    base = MAX_OUTPUT_TOKENS if which == 'chat' else SCAN_MAX_OUTPUT_TOKENS
    kwargs = model_kwargs(profile, purpose=which, base_max_tokens=base, cache_enabled=cache_enabled, disabled=disabled)
    kwargs['region_name'] = region or os.environ.get('DEFAULT_REGION') or 'us-east-1'
    kwargs.update(guardrail_settings())
    return BedrockModel(**kwargs)


def _tool_was_called(agent: Any) -> bool:
    metric = agent.event_loop_metrics.tool_metrics.get('echo')
    return bool(metric and metric.call_count >= 1)


def _failure(ctx: RequestContext, which: str, model_id: str, region: str, reason: str, error_code: str, message: str,
             latency_ms: Optional[int] = None) -> Dict[str, Any]:
    _audit(ctx, which, 'error', model={'model_id': model_id} if model_id else None, latency_ms=latency_ms,
           details={'tool_call': False, 'degraded': sorted(DEGRADED.disabled(model_id)) if model_id else [],
                    'reason': reason},
           error=audit_error_for_reason(reason))
    return {'ok': False, 'reason': reason, 'bedrock_error_code': error_code, 'message': message, 'model_id': model_id}


def _audit(ctx: RequestContext, which: str, outcome: str, *, details: Dict[str, Any], model: Optional[Dict[str, Any]] = None,
           latency_ms: Optional[int] = None, error: Optional[str] = None) -> None:
    from audit import events
    try:
        _audit_writer().record(ctx, events.MODEL_PROBE, outcome=outcome, resource={'role': which}, details=details,
                               model=model, error=error, latency_ms=latency_ms)
    except Exception:  # noqa: BLE001 - the probe's answer matters more than its audit record
        logger.exception('Audit write raised for the model probe')


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
