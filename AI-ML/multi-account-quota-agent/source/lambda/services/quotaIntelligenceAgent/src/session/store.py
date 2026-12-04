# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DynamoDB-backed conversation store, isolated per signed-in user.

Item: pk = USER#<actor_sub>, sk = SESSION#<session_id>. The actor sub is part of
every key, so one user cannot address another user's session even with a
guessed session id. History is bounded three ways before it is written: a
message count, a 2,000 character cap on each tool result, and a 300 KB cap on the
stored JSON. Trimming only ever cuts at a plain user message so that a toolUse
is never separated from its toolResult (Bedrock rejects such a history).
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import boto3

from settings import env_int

logger = logging.getLogger(__name__)

TOOL_RESULT_MAX_CHARS = 2000
MAX_STORED_BYTES = 300 * 1024
_TRUNCATION_MARKER = '...[truncated]'

Message = Dict[str, Any]


class SessionStore:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time):
        name = table_name or os.environ.get('STATE_TABLE', '')
        if not name:
            raise ValueError('STATE_TABLE is not configured')
        self._table = (ddb_resource or boto3.resource('dynamodb')).Table(name)
        self._clock = clock
        self._max_messages = env_int('SESSION_MAX_MESSAGES', 20)
        self._ttl_seconds = env_int('SESSION_TTL_SECONDS', 86400)

    def load(self, actor_sub: str, session_id: str) -> List[Message]:
        # Consistent read: the next turn often lands on a different warm container
        # right after the previous turn saved.
        item = self._table.get_item(Key=_key(actor_sub, session_id), ConsistentRead=True).get('Item')
        if not item:
            return []
        # DynamoDB TTL deletion can lag by up to 48 hours, so expiry is enforced here.
        if int(item.get('ttl', 0)) <= int(self._clock()):
            return []
        return json.loads(item['messages'])

    def save(self, actor_sub: str, session_id: str, messages: List[Message]) -> None:
        stored = self._bounded(messages)
        encoded = json.dumps(stored, separators=(',', ':'))
        now = self._clock()
        self._table.put_item(Item={
            **_key(actor_sub, session_id),
            'messages': encoded,
            'turn_count': sum(1 for m in stored if _is_plain_user(m)),
            'bytes': len(encoded.encode('utf-8')),
            'updated_at': datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            'ttl': int(now) + self._ttl_seconds,
        })

    def delete(self, actor_sub: str, session_id: str) -> bool:
        response = self._table.delete_item(Key=_key(actor_sub, session_id), ReturnValues='ALL_OLD')
        return 'Attributes' in response

    def _bounded(self, messages: List[Message]) -> List[Message]:
        # A JSON round trip copies the messages so the caller's agent state is untouched.
        stored = _truncate_tool_results(json.loads(json.dumps(messages)))
        stored = _drop_dangling_tail(stored)
        stored = _keep_recent(stored, self._max_messages)
        while _encoded_size(stored) > MAX_STORED_BYTES:
            trimmed = _drop_oldest_turn(stored)
            if trimmed is None:
                logger.warning('Session history exceeds %d bytes in a single turn; storing none', MAX_STORED_BYTES)
                return []
            stored = trimmed
        return stored


def _key(actor_sub: str, session_id: str) -> Dict[str, str]:
    if not actor_sub or not session_id:
        raise ValueError('actor_sub and session_id are required')
    return {'pk': f'USER#{actor_sub}', 'sk': f'SESSION#{session_id}'}


def _encoded_size(messages: List[Message]) -> int:
    return len(json.dumps(messages, separators=(',', ':')).encode('utf-8'))


def _is_plain_user(message: Message) -> bool:
    return message.get('role') == 'user' and not any('toolResult' in block for block in message.get('content', []))


def _has_tool_use(message: Message) -> bool:
    return any('toolUse' in block for block in message.get('content', []))


def _drop_dangling_tail(messages: List[Message]) -> List[Message]:
    """A finished turn never ends in a toolUse; drop one left by an interrupted run."""
    while messages and _has_tool_use(messages[-1]):
        messages = messages[:-1]
    return messages


def _keep_recent(messages: List[Message], limit: int) -> List[Message]:
    """Keep about the last `limit` messages, starting at a plain user message.

    A tool loop can span more than `limit` messages; rather than lose the latest
    turn, the window then extends back to the start of that turn.
    """
    if len(messages) <= limit:
        return messages
    cut = len(messages) - limit
    start = next((i for i in range(cut, len(messages)) if _is_plain_user(messages[i])), None)
    if start is None:
        start = next((i for i in range(cut, -1, -1) if _is_plain_user(messages[i])), None)
    return [] if start is None else messages[start:]


def _drop_oldest_turn(messages: List[Message]) -> Optional[List[Message]]:
    """Remove the oldest turn; None when only one turn is left to remove."""
    next_turn = next((i for i in range(1, len(messages)) if _is_plain_user(messages[i])), None)
    return None if next_turn is None else messages[next_turn:]


def _truncate_tool_results(messages: List[Message]) -> List[Message]:
    for message in messages:
        for block in message.get('content', []):
            result = block.get('toolResult')
            if result:
                result['content'] = [_truncate_result_block(part) for part in result.get('content', [])]
    return messages


def _truncate_result_block(part: Dict[str, Any]) -> Dict[str, Any]:
    if 'json' in part:
        text = json.dumps(part['json'], separators=(',', ':'))
        return part if len(text) <= TOOL_RESULT_MAX_CHARS else {'text': _clip(text)}
    if 'text' in part and len(part['text']) > TOOL_RESULT_MAX_CHARS:
        return {**part, 'text': _clip(part['text'])}
    return part


def _clip(text: str) -> str:
    return text[:TOOL_RESULT_MAX_CHARS - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER
