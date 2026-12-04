# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Append-only audit writer.

Every record is a conditional PutItem into the audit table. The agent role is denied UpdateItem and
DeleteItem on that table, and no code path here issues either call, so a record can be added but never
changed. A failed write is reported through a metric and an error log that carries no payload; callers that
must not proceed without a record (quota increase requests) use fail-closed mode.
"""

import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

import boto3
from botocore.config import Config

from . import events

logger = logging.getLogger(__name__)

METRICS_NAMESPACE = 'QuotaMonitor/Agent'
WRITE_FAILED_METRIC = 'AuditWriteFailed'

PIPELINE_TTL_SECONDS = 30 * 86400
MAX_PROMPT_PREFIX_CHARS = 200
DEFAULT_TTL_DAYS = 400

# A short timeout keeps a degraded DynamoDB from stalling the request that is being audited.
_DDB_CONFIG = Config(connect_timeout=2, read_timeout=4, retries={'max_attempts': 2, 'mode': 'standard'})

_NEW_ITEM = 'attribute_not_exists(pk) AND attribute_not_exists(sk)'
_STEP_STATUSES = {'complete', 'failed', 'skipped', 'timeout'}


class AuditUnavailable(RuntimeError):
    """The audit record could not be written and the caller asked not to continue without it."""


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _emit_write_failed() -> None:
    print(json.dumps({
        '_aws': {
            'Timestamp': int(time.time() * 1000),
            'CloudWatchMetrics': [{
                'Namespace': METRICS_NAMESPACE,
                'Dimensions': [[]],
                'Metrics': [{'Name': WRITE_FAILED_METRIC, 'Unit': 'Count'}],
            }],
        },
        WRITE_FAILED_METRIC: 1,
    }))


def _failure_code(exc: BaseException) -> str:
    response = getattr(exc, 'response', None)
    if isinstance(response, dict):
        return str(response.get('Error', {}).get('Code') or type(exc).__name__)
    return type(exc).__name__


class AuditWriter:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time):
        self._table_name = os.environ.get('AUDIT_TABLE', '') if table_name is None else table_name
        self._ddb = ddb_resource
        self._clock = clock
        self._table = None
        self._step_started: Dict[tuple, str] = {}

    def record(self, ctx: Any, action: str, *, outcome: str, resource: Optional[Dict[str, Any]] = None,
               details: Optional[Dict[str, Any]] = None, model: Optional[Dict[str, Any]] = None,
               tools: Optional[List[Dict[str, Any]]] = None, error: Optional[str] = None,
               prompt: Optional[str] = None, response: Optional[str] = None,
               latency_ms: Optional[int] = None, fail_closed: Optional[bool] = None) -> str:
        """Write one event and return its id.

        Never raises unless fail-closed is in force: either fail_closed=True from the caller or env
        AUDIT_FAIL_CLOSED=true. Then an unwritable record raises AuditUnavailable.
        """
        event_id = str(uuid.uuid4())
        try:
            item = events.build_event(
                ctx, action, outcome, event_id=event_id, epoch=self._clock(),
                ttl_days=_env_int('AUDIT_TTL_DAYS', DEFAULT_TTL_DAYS, 1, 3650),
                prompt_prefix_chars=_env_int('AUDIT_STORE_PROMPT_PREFIX', 0, 0, MAX_PROMPT_PREFIX_CHARS),
                resource=resource, details=details, model=model, tools=tools, error=error,
                prompt=prompt, response=response, latency_ms=latency_ms)
        except Exception as exc:
            self._write_failed(action, exc, self._closed(fail_closed))
            return event_id
        self._put(item, action, self._closed(fail_closed))
        return event_id

    def pipeline_start(self, ctx: Any, pipeline_id: str, config: Dict[str, Any]) -> None:
        """Write the immutable START#META record first, then the pipeline.started event."""
        actor = ctx.actor
        started_at = events.utc_iso(self._clock())
        self._put({
            'pk': f'PIPELINE#{pipeline_id}',
            'sk': 'START#META',
            'schema_version': events.SCHEMA_VERSION,
            'pipeline_id': pipeline_id,
            'actor_sub': actor.sub,
            'actor_username': actor.username,
            'actor_email': actor.email,
            'correlation_id': ctx.correlation_id,
            'request_id': ctx.request_id,
            'source_ip': actor.source_ip,
            'config': events.to_ddb(events.to_jsonable(config)),
            'started_at': started_at,
            'ttl': int(self._clock()) + PIPELINE_TTL_SECONDS,
        }, events.PIPELINE_STARTED, False)
        self.record(ctx, events.PIPELINE_STARTED, outcome=events.SUCCESS,
                    resource=_pipeline_resource(pipeline_id, config),
                    details={'pipeline_id': pipeline_id, 'config': config})

    def pipeline_step(self, ctx: Any, pipeline_id: str, step: str, phase: str,
                      payload: Optional[Dict[str, Any]] = None, status: Optional[str] = None) -> None:
        """Write START#<step> when a step begins and STEP#<step> once when it ends.

        Ending the META step also emits pipeline.completed (status complete) or pipeline.failed
        (failed or timeout) as a normal event so the actor index can list runs.
        """
        if phase == 'start':
            started_at = events.utc_iso(self._clock())
            self._step_started[(pipeline_id, step)] = started_at
            self._put({
                'pk': f'PIPELINE#{pipeline_id}', 'sk': f'START#{step}', 'step': step, 'status': 'running',
                'started_at': started_at, 'correlation_id': ctx.correlation_id,
                'ttl': int(self._clock()) + PIPELINE_TTL_SECONDS,
            }, f'pipeline.step_start.{step}', False)
            return
        if phase != 'end':
            raise ValueError(f"phase must be 'start' or 'end', got {phase!r}")

        ended_at = events.utc_iso(self._clock())
        step_status = status if status in _STEP_STATUSES else 'complete'
        data_text, shrunk = events.fit_json(payload or {}, events.MAX_STEP_DATA_BYTES)
        item: Dict[str, Any] = {
            'pk': f'PIPELINE#{pipeline_id}', 'sk': f'STEP#{step}', 'step': step, 'status': step_status,
            'started_at': self._step_started.pop((pipeline_id, step), ended_at), 'ended_at': ended_at,
            'data': data_text, 'data_truncated': shrunk, 'correlation_id': ctx.correlation_id,
            'ttl': int(self._clock()) + PIPELINE_TTL_SECONDS,
        }
        severity = (payload or {}).get('severity')
        if severity:
            item['severity'] = str(severity)
        self._put(item, f'pipeline.step_end.{step}', False)
        if step == 'META':
            self._record_pipeline_end(ctx, pipeline_id, step_status, payload or {}, item)

    def _record_pipeline_end(self, ctx: Any, pipeline_id: str, status: str, payload: Dict[str, Any],
                             item: Dict[str, Any]) -> None:
        completed = status == 'complete'
        self.record(
            ctx, events.PIPELINE_COMPLETED if completed else events.PIPELINE_FAILED,
            outcome=events.SUCCESS if completed else events.ERROR,
            resource=_pipeline_resource(pipeline_id, payload),
            details={
                'pipeline_id': pipeline_id,
                'status': status,
                'severity': payload.get('severity', ''),
                'services': payload.get('services', []),
                'quotas_found': payload.get('quotas_found', 0),
                'accounts': payload.get('accounts', []),
                'regions': payload.get('regions', []),
                'started_at': item['started_at'],
                'ended_at': item['ended_at'],
            },
            error=payload.get('error'))

    def _put(self, item: Dict[str, Any], action: str, fail_closed: bool) -> bool:
        try:
            self._get_table().put_item(Item=item, ConditionExpression=_NEW_ITEM)
            return True
        except Exception as exc:
            self._write_failed(action, exc, fail_closed)
            return False

    def _get_table(self):
        if not self._table_name:
            raise AuditUnavailable('AUDIT_TABLE is not configured')
        if self._table is None:
            ddb = self._ddb or boto3.resource('dynamodb', config=_DDB_CONFIG)
            self._table = ddb.Table(self._table_name)
        return self._table

    @staticmethod
    def _closed(fail_closed: Optional[bool]) -> bool:
        if fail_closed is not None:
            return fail_closed
        return os.environ.get('AUDIT_FAIL_CLOSED', 'false').lower() == 'true'

    @staticmethod
    def _write_failed(action: str, exc: BaseException, fail_closed: bool) -> None:
        # Only the action and the error code are logged: the payload may hold user text.
        logger.error('Audit write failed: action=%s error=%s', action, _failure_code(exc))
        _emit_write_failed()
        if fail_closed:
            raise AuditUnavailable(f'audit record for {action} could not be written') from None


def _pipeline_resource(pipeline_id: str, source: Dict[str, Any]) -> Dict[str, Any]:
    resource: Dict[str, Any] = {'pipeline_id': pipeline_id}
    accounts = source.get('accounts') or []
    regions = source.get('regions') or []
    if accounts:
        resource['account_id'] = accounts[0] if len(accounts) == 1 else ','.join(accounts)
    if regions:
        resource['region'] = regions[0] if len(regions) == 1 else ','.join(regions)
    return resource
