# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Extract token usage and tool-call records from a finished Strands turn."""

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence

from pricing import cost_basis, estimate_cost_usd


def extract_usage(result: Any, model_id: str, degraded: Sequence[str] = ()) -> Dict[str, Any]:
    """Token counts and list-price estimate for the turn. A fresh Agent per request means the
    accumulated metrics belong to this request only.

    `cost_usd_estimate` is None and `cost_basis` is `price_not_set` for a model without a configured price. `degraded`
    lists the features switched off for the model (cache, temperature) and appears only when it is not empty."""
    summary = _usage_summary(result.metrics.accumulated_usage, model_id)
    if degraded:
        summary['degraded'] = list(degraded)
    return summary


def partial_usage(agent: Any, model_id: str) -> Optional[Dict[str, Any]]:
    """Tokens already spent by an Agent whose turn raised, or None when none were spent or none can be read."""
    try:
        summary = _usage_summary(agent.event_loop_metrics.accumulated_usage, model_id)
    except Exception:  # noqa: BLE001 - best effort: the original failure is what the caller must see
        return None
    spent = summary['input_tokens'] + summary['output_tokens'] + summary['cache_read_tokens'] + summary['cache_write_tokens']
    return summary if spent else None


def _usage_summary(usage: Any, model_id: str) -> Dict[str, Any]:
    counts = {
        'input_tokens': int(usage.get('inputTokens', 0)),
        'output_tokens': int(usage.get('outputTokens', 0)),
        'cache_read_tokens': int(usage.get('cacheReadInputTokens', 0)),
        'cache_write_tokens': int(usage.get('cacheWriteInputTokens', 0)),
    }
    return {
        **counts,
        'model_id': model_id,
        'cost_usd_estimate': estimate_cost_usd(
            model_id, counts['input_tokens'], counts['output_tokens'],
            cache_read=counts['cache_read_tokens'], cache_write=counts['cache_write_tokens']),
        'cost_basis': cost_basis(model_id),
    }


def extract_tool_calls(messages: List[Dict[str, Any]], previous: List[Dict[str, Any]], result: Any) -> List[Dict[str, Any]]:
    """One {name, args_sha256, duration_ms, status} per tool call made in this turn.

    `previous` is the history the turn started from; its calls are skipped. Arguments are hashed,
    never kept. Strands records timing per tool name, so duration_ms is the mean over this turn's
    calls to that tool.
    """
    earlier = {block['toolUse']['toolUseId'] for message in previous
               for block in message.get('content', []) if 'toolUse' in block}
    statuses = {
        block['toolResult']['toolUseId']: block['toolResult'].get('status', 'success')
        for message in messages for block in message.get('content', []) if 'toolResult' in block
    }
    tool_metrics = result.metrics.tool_metrics
    calls = []
    for message in messages:
        for block in message.get('content', []):
            tool_use = block.get('toolUse')
            if not tool_use or tool_use['toolUseId'] in earlier:
                continue
            metric = tool_metrics.get(tool_use['name'])
            mean_seconds = metric.total_time / metric.call_count if metric and metric.call_count else 0.0
            calls.append({
                'name': tool_use['name'],
                'args_sha256': hashlib.sha256(
                    json.dumps(tool_use.get('input', {}), sort_keys=True, default=str).encode('utf-8')).hexdigest(),
                'duration_ms': int(mean_seconds * 1000),
                'status': statuses.get(tool_use['toolUseId'], 'unknown'),
            })
    return calls
