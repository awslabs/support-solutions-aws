# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""GET /model: the models this deployment calls and what the configuration means.

Reads the environment and the per-container degrade registry only. It never calls Amazon Bedrock, is not audited, and
answers HTTP 200 also for an invalid configuration, so the console can show the problem next to the settings.
"""

import os
from typing import Any, Dict, Optional, Tuple

from agent.core import MAX_OUTPUT_TOKENS
from agent.model_capabilities import (DEGRADED, SCAN_MAX_OUTPUT_TOKENS, ModelProfile, cache_in_use, model_kwargs,
                                      profile_for)
from agent.model_config import ModelConfigError, normalize_model_id, scan_model_id_from_env
from errors.bedrock import describe_model_problem
from pricing import rates_for

Result = Tuple[int, Optional[Dict[str, Any]]]


def _role(model_id: str, purpose: str, base_max_tokens: int, cache_enabled: bool, region: str) -> Dict[str, Any]:
    profile: ModelProfile = profile_for(model_id)
    disabled = DEGRADED.disabled(model_id)
    kwargs = model_kwargs(profile, purpose=purpose, base_max_tokens=base_max_tokens, cache_enabled=cache_enabled,
                          disabled=disabled)
    rates = rates_for(model_id)
    return {
        'status': 'ok',
        'model_id': model_id,
        'kind': profile.kind,
        'routing': profile.routing,
        'family': profile.family,
        'region': region,
        'prompt_caching': cache_in_use(profile, cache_enabled=cache_enabled, disabled=disabled),
        'temperature': 'temperature' in kwargs,
        'thinking_by_default': profile.thinking_by_default,
        'max_output_tokens': kwargs['max_tokens'],
        'degraded': sorted(disabled),
        'price': ({'input_usd_per_million': rates.input, 'output_usd_per_million': rates.output}
                  if rates is not None else None),
        'price_status': 'set' if rates is not None else 'not_set',
    }


def _invalid(exc: ModelConfigError, region: str) -> Dict[str, Any]:
    return {'status': 'invalid', 'reason': exc.reason, 'message': describe_model_problem(exc.reason, '', region)}


def get_model(ctx: Any, event: Dict[str, Any], params: Dict[str, str], lambda_context: Any) -> Result:
    region = os.environ.get('AWS_REGION', '')
    cache_enabled = os.environ.get('ENABLE_PROMPT_CACHE', 'true').lower() == 'true'
    try:
        chat_id: Optional[str] = normalize_model_id(os.environ.get('MODEL_ID'))
        chat = _role(chat_id, 'chat', MAX_OUTPUT_TOKENS, cache_enabled, region)
    except ModelConfigError as exc:
        chat_id, chat = None, _invalid(exc, region)
    try:
        scan_id: Optional[str] = scan_model_id_from_env()
        scan = _role(scan_id, 'scan', SCAN_MAX_OUTPUT_TOKENS, False, region)
    except ModelConfigError as exc:
        scan_id, scan = None, _invalid(exc, region)
    scan['same_as_chat'] = (not os.environ.get('PROACTIVE_MODEL_ID', '').strip()) or (
        scan_id is not None and scan_id == chat_id)
    return 200, {'chat': chat, 'scan': scan}
