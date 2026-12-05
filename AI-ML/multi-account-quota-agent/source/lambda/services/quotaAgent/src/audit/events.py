# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Event schema helpers shared by the audit writer, reader and exporter.

Everything here is a pure function so the item layout can be tested without DynamoDB.
"""

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 2

# Actions are stable strings: dashboards, the reader and the verification script match on them.
CHAT_QUERY = 'chat.query'
CHAT_SESSION_CLEARED = 'chat.session_cleared'
PIPELINE_STARTED = 'pipeline.started'
PIPELINE_COMPLETED = 'pipeline.completed'
PIPELINE_FAILED = 'pipeline.failed'
QUOTA_INCREASE_REQUESTED = 'quota.increase_requested'
QUOTA_INCREASE_REFUSED = 'quota.increase_refused'
PROACTIVE_ANALYSIS = 'proactive.analysis'
PROACTIVE_SKIPPED_DEDUPE = 'proactive.skipped_dedupe'
LIMITS_RATE_LIMITED = 'limits.rate_limited'
AUDIT_READ = 'audit.read'
AUTH_DENIED = 'auth.denied'
ACCOUNTS_REGISTERED = 'accounts.registered'
ACCOUNTS_REMOVED = 'accounts.removed'
ACCOUNTS_VERIFIED = 'accounts.verified'
ACCOUNT_ASSUME_ROLE = 'account.assume_role'
FLEET_SCAN_REQUESTED = 'fleet.scan_requested'
FLEET_SCAN_COMPLETED = 'fleet.scan_completed'
FLEET_FINDING = 'fleet.finding'
# Organization, workload and model actions.
ORGANIZATIONS_REGISTERED = 'organizations.registered'
ORGANIZATIONS_REMOVED = 'organizations.removed'
ORGANIZATIONS_SYNC_REQUESTED = 'organizations.sync_requested'
ORGANIZATIONS_SYNCED = 'organizations.synced'
ORGANIZATIONS_VERIFIED = 'organizations.verified'
WORKLOADS_CREATED = 'workloads.created'
WORKLOADS_UPDATED = 'workloads.updated'
WORKLOADS_DELETED = 'workloads.deleted'
MODEL_PROBE = 'model.probe'

SUCCESS = 'success'
REFUSED = 'refused'
RATE_LIMITED = 'rate_limited'
ERROR = 'error'
DENIED = 'denied'

# Per-item caps keep every audit record far below the 400 KB DynamoDB item limit.
MAX_DETAILS_BYTES = 20_000
MAX_STEP_DATA_BYTES = 300_000
MAX_ERROR_CHARS = 500
MAX_TOOLS_PER_EVENT = 50

_MODEL_KEYS = ('model_id', 'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens')
_TINY = 1e-120


@dataclass(frozen=True)
class _Actor:
    sub: str = 'system:unknown'
    username: str = ''
    email: str = ''
    groups: Tuple[str, ...] = ()
    source_ip: str = ''
    user_agent_hash: str = ''


@dataclass(frozen=True)
class _SystemContext:
    """Stand-in for RequestContext when code runs outside a request (scripts, tests, direct invokes)."""
    correlation_id: str
    request_id: str = ''
    session_id: str = ''
    account_id: str = ''
    region: str = ''
    actor: _Actor = _Actor()


def system_context() -> _SystemContext:
    return _SystemContext(correlation_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()))


def current_context() -> Any:
    """The request context published by the handler, or a synthetic system:unknown one."""
    from context import get_current_context
    return get_current_context() or system_context()


def utc_iso(epoch_seconds: float) -> str:
    """Fixed-width UTC timestamp with microseconds; it sorts lexicographically in time order."""
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def to_ddb(value: Any) -> Any:
    """Convert a value into types the DynamoDB resource accepts (no floats, no NaN, no sets of mixed types)."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, (float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite():
            return None
        if number != 0 and abs(number) < Decimal(str(_TINY)):
            return Decimal(0)
        return number
    if isinstance(value, dict):
        return {str(k): to_ddb(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_ddb(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def to_jsonable(value: Any) -> Any:
    """Convert a value into plain JSON types: Decimal becomes int or float, NaN and infinity become null."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


def _size(value: Any) -> int:
    return len(_dumps(value).encode('utf-8'))


def fit_json(payload: Any, max_bytes: int) -> Tuple[str, bool]:
    """Serialize payload to a JSON string of at most max_bytes that is always valid JSON.

    An oversized payload is shrunk by halving its largest top-level lists (the per-quota rows) and
    recording how many items were kept; if that is not enough, long strings are cut, and as a last
    resort a stub that states the original size is returned. Returns (json_text, was_shrunk).
    """
    data = to_jsonable(payload)
    original = _size(data)
    if original <= max_bytes:
        return _dumps(data), False
    if isinstance(data, dict):
        shrunk = dict(data)
        truncated: Dict[str, Dict[str, int]] = {}
        while True:
            lists = [k for k, v in shrunk.items() if isinstance(v, list) and len(v) > 0]
            if not lists:
                break
            largest = max(lists, key=lambda k: _size(shrunk[k]))
            total = truncated.get(largest, {}).get('total', len(shrunk[largest]))
            shrunk[largest] = shrunk[largest][: len(shrunk[largest]) // 2]
            truncated[largest] = {'kept': len(shrunk[largest]), 'total': total}
            candidate = {**shrunk, '_truncated': truncated}
            if _size(candidate) <= max_bytes:
                return _dumps(candidate), True
        candidate = {k: (v[:500] if isinstance(v, str) else v) for k, v in shrunk.items()}
        candidate['_truncated'] = truncated
        if _size(candidate) <= max_bytes:
            return _dumps(candidate), True
    return _dumps({'_truncated': True, 'original_bytes': original}), True


def build_event(ctx: Any, action: str, outcome: str, *, event_id: str, epoch: float, ttl_days: int,
                prompt_prefix_chars: int = 0, resource: Optional[Dict[str, Any]] = None,
                details: Optional[Dict[str, Any]] = None, model: Optional[Dict[str, Any]] = None,
                tools: Optional[List[Dict[str, Any]]] = None, error: Optional[str] = None,
                prompt: Optional[str] = None, response: Optional[str] = None,
                latency_ms: Optional[int] = None) -> Dict[str, Any]:
    """Build the DynamoDB item for one audit event. Prompt and response text are never stored raw."""
    from .redact import redact

    ts = utc_iso(epoch)
    actor = ctx.actor
    resource_map = dict(resource or {})
    for key, value in (('account_id', getattr(ctx, 'account_id', '')), ('region', getattr(ctx, 'region', ''))):
        if value and not resource_map.get(key):
            resource_map[key] = value

    item: Dict[str, Any] = {
        'pk': f'REQ#{ctx.correlation_id}',
        'sk': f'EVT#{ts}#{event_id}',
        'schema_version': SCHEMA_VERSION,
        'event_id': event_id,
        'ts': ts,
        'action': action,
        'outcome': outcome,
        'actor_sub': actor.sub,
        'actor_username': actor.username,
        'actor_email': actor.email,
        'actor_groups': list(actor.groups),
        'source_ip': actor.source_ip,
        'user_agent_hash': actor.user_agent_hash,
        'request_id': ctx.request_id,
        'session_id': ctx.session_id,
        'resource': to_ddb(resource_map),
        'details': json.loads(fit_json(details or {}, MAX_DETAILS_BYTES)[0], parse_float=Decimal),
        'ttl': int(epoch) + ttl_days * 86400,
        'gsi1pk': f'ACTOR#{actor.sub}',
        'gsi1sk': f'{ts}#{event_id}',
        'gsi2pk': f'CORR#{ctx.correlation_id}',
        'gsi2sk': f'{ts}#{event_id}',
    }
    if model:
        item['model'] = to_ddb({k: model[k] for k in _MODEL_KEYS if k in model})
    if tools:
        item['tools'] = to_ddb([_tool_entry(t) for t in tools[:MAX_TOOLS_PER_EVENT]])
    if error:
        item['error'] = redact(str(error))[:MAX_ERROR_CHARS]
    if prompt is not None:
        item['prompt_sha256'] = sha256_hex(prompt)
        item['prompt_len'] = len(prompt)
        if prompt_prefix_chars > 0:
            item['prompt_prefix'] = redact(prompt)[:prompt_prefix_chars]
    if response is not None:
        item['response_sha256'] = sha256_hex(response)
        item['response_len'] = len(response)
    if latency_ms is not None:
        item['latency_ms'] = int(latency_ms)
    return item


def _tool_entry(tool: Dict[str, Any]) -> Dict[str, Any]:
    """Tool calls are stored as a name, a digest of the arguments, a duration and a status; never the arguments."""
    args_sha = tool.get('args_sha256')
    if not args_sha and 'args' in tool:
        args_sha = sha256_hex(_dumps(to_jsonable(tool['args'])))
    return {
        'name': str(tool.get('name', '')),
        'args_sha256': args_sha or '',
        'duration_ms': int(tool.get('duration_ms') or 0),
        'status': str(tool.get('status', '')),
    }
