# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A scripted Strands model: replays canned stream events instead of calling Bedrock."""

import json
from typing import Any, AsyncIterator, Dict, List, Optional

from strands.models import Model


def text_turn(text: str, input_tokens: int = 10, output_tokens: int = 5, cache_read: int = 0, cache_write: int = 0):
    usage: Dict[str, Any] = {'inputTokens': input_tokens, 'outputTokens': output_tokens,
                             'totalTokens': input_tokens + output_tokens}
    if cache_read:
        usage['cacheReadInputTokens'] = cache_read
    if cache_write:
        usage['cacheWriteInputTokens'] = cache_write
    return [
        {'messageStart': {'role': 'assistant'}},
        {'contentBlockStart': {'start': {}}},
        {'contentBlockDelta': {'delta': {'text': text}}},
        {'contentBlockStop': {}},
        {'messageStop': {'stopReason': 'end_turn'}},
        {'metadata': {'usage': usage, 'metrics': {'latencyMs': 1}}},
    ]


def guardrail_turn(text: str = 'Sorry, the model cannot answer this question.', input_tokens: int = 12):
    """What Converse streams when a guardrail blocks the request: the configured blocked message, stop reason
    guardrail_intervened and no model output."""
    return [
        {'messageStart': {'role': 'assistant'}},
        {'contentBlockStart': {'start': {}}},
        {'contentBlockDelta': {'delta': {'text': text}}},
        {'contentBlockStop': {}},
        {'messageStop': {'stopReason': 'guardrail_intervened'}},
        {'metadata': {'usage': {'inputTokens': input_tokens, 'outputTokens': 0, 'totalTokens': input_tokens},
                      'metrics': {'latencyMs': 1}}},
    ]


def tool_turn(name: str, tool_input: Dict[str, Any], tool_use_id: str = 'tooluse-1', input_tokens: int = 20):
    return [
        {'messageStart': {'role': 'assistant'}},
        {'contentBlockStart': {'start': {'toolUse': {'toolUseId': tool_use_id, 'name': name}}}},
        {'contentBlockDelta': {'delta': {'toolUse': {'input': json.dumps(tool_input)}}}},
        {'contentBlockStop': {}},
        {'messageStop': {'stopReason': 'tool_use'}},
        {'metadata': {'usage': {'inputTokens': input_tokens, 'outputTokens': 7, 'totalTokens': input_tokens + 7},
                      'metrics': {'latencyMs': 1}}},
    ]


class ScriptedModel(Model):
    """Pops one scripted turn per model call; records what it was sent."""

    def __init__(self, turns: Optional[List[list]] = None, failure: Optional[Exception] = None, **config: Any):
        self.turns = list(turns or [])
        self.failure = failure
        self.config = dict(config)
        self.calls: List[Dict[str, Any]] = []

    def update_config(self, **model_config: Any) -> None:
        self.config.update(model_config)

    def get_config(self) -> Any:
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):  # pragma: no cover
        raise NotImplementedError
        yield {}

    async def stream(self, messages, tool_specs=None, system_prompt=None, *, tool_choice=None,
                     system_prompt_content=None, **kwargs) -> AsyncIterator[Dict[str, Any]]:
        self.calls.append({'messages': json.loads(json.dumps(messages, default=str)),
                           'system_prompt': system_prompt, 'system_prompt_content': system_prompt_content,
                           'tool_names': [t['name'] for t in (tool_specs or [])]})
        if self.failure:
            raise self.failure
        for event in self.turns.pop(0):
            yield event
