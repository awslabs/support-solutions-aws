# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Read side of the audit trail: a user's pipeline runs, events by correlation id, one merged pipeline run.

Callers pass the actor sub and whether the actor is an approver; non-approvers only ever see their own
records. Reads never modify anything.
"""

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config

from . import events
from .writer import AuditUnavailable

ACTOR_INDEX = 'actor-time'
MAX_RUNS = 100
MAX_EVENTS = 500
# Chat events share the actor index with runs, so finding N runs can take several pages.
MAX_RUN_PAGES = 10
# A Lambda cannot outlive its 15 minute limit, so a run with no end record after this long was cut off.
INTERRUPTED_AFTER_SECONDS = 20 * 60

_DDB_CONFIG = Config(connect_timeout=2, read_timeout=5, retries={'max_attempts': 2, 'mode': 'standard'})
_INTERNAL_KEYS = ('pk', 'sk', 'gsi1pk', 'gsi1sk', 'gsi2pk', 'gsi2sk')
_RUN_ACTIONS = [events.PIPELINE_COMPLETED, events.PIPELINE_FAILED]
_TS_FORMAT = '%Y-%m-%dT%H:%M:%S.%fZ'


class AuditReader:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None, clock=time.time):
        self._table_name = os.environ.get('AUDIT_TABLE', '') if table_name is None else table_name
        self._ddb = ddb_resource
        self._clock = clock
        self._table = None

    def list_runs(self, actor_sub: str, limit: int = 20) -> List[Dict[str, Any]]:
        """The actor's finished pipeline runs, newest first."""
        limit = max(1, min(MAX_RUNS, int(limit)))
        runs: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {
            'IndexName': ACTOR_INDEX,
            'KeyConditionExpression': Key('gsi1pk').eq(f'ACTOR#{actor_sub}'),
            'FilterExpression': Attr('action').is_in(_RUN_ACTIONS),
            'ScanIndexForward': False,
        }
        for _ in range(MAX_RUN_PAGES):
            page = self._get_table().query(**kwargs)
            for item in page.get('Items', []):
                runs.append(_run_summary(item))
                if len(runs) == limit:
                    return runs
            if 'LastEvaluatedKey' not in page:
                break
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']
        return runs

    def events_for_correlation(self, correlation_id: str, actor_sub: str, is_approver: bool) -> List[Dict[str, Any]]:
        """Events recorded under one correlation id, oldest first; own events only unless approver."""
        condition = Key('pk').eq(f'REQ#{correlation_id}') & Key('sk').begins_with('EVT#')
        return [_public(item) for item in self._query_all(condition, MAX_EVENTS)
                if is_approver or item.get('actor_sub') == actor_sub]

    def get_pipeline(self, pipeline_id: str, actor_sub: str, is_approver: bool) -> Optional[Dict[str, Any]]:
        """Merge the START and STEP records of one run; None when it is absent or belongs to someone else.

        `steps` maps a step name to the data that step produced, which is the shape POST /pipeline
        returns. `timeline` adds the status and timings of every step in start order.
        """
        records = {item['sk']: item for item in self._query_all(Key('pk').eq(f'PIPELINE#{pipeline_id}'), MAX_EVENTS)}
        start = records.get('START#META')
        if start is None or not (is_approver or start.get('actor_sub') == actor_sub):
            return None

        end = records.get('STEP#META')
        meta = _parse_data(end) if end else {}
        names = {sk.split('#', 1)[1] for sk in records} - {'META'}

        def first_seen(name: str) -> str:
            return (records.get(f'START#{name}') or records[f'STEP#{name}']).get('started_at', '')

        steps: Dict[str, Any] = {}
        timeline: List[Dict[str, Any]] = []
        for name in sorted(names, key=first_seen):
            started = records.get(f'START#{name}')
            finished = records.get(f'STEP#{name}')
            if finished is not None:
                steps[name] = _parse_data(finished)
            timeline.append({
                'step': name,
                'status': finished['status'] if finished else 'running',
                'started_at': (finished or started).get('started_at'),
                'ended_at': finished.get('ended_at') if finished else None,
            })

        config = events.to_jsonable(start.get('config', {}))
        return {
            'pipeline_id': pipeline_id,
            'correlation_id': start.get('correlation_id', ''),
            'status': self._run_status(start, end),
            'started_at': start.get('started_at'),
            'completed_at': end.get('ended_at') if end else None,
            'actor_sub': start.get('actor_sub'),
            'config': config,
            'accounts': config.get('accounts', []),
            'regions': config.get('regions', []),
            'severity': meta.get('severity', ''),
            'steps': steps,
            'timeline': timeline,
        }

    def _run_status(self, start: Dict[str, Any], end: Optional[Dict[str, Any]]) -> str:
        if end is not None:
            return str(end['status'])
        started = datetime.strptime(start['started_at'], _TS_FORMAT).replace(tzinfo=timezone.utc).timestamp()
        return 'interrupted' if self._clock() - started > INTERRUPTED_AFTER_SECONDS else 'running'

    def _query_all(self, key_condition: Any, max_items: int) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {'KeyConditionExpression': key_condition, 'ConsistentRead': True}
        while len(items) < max_items:
            page = self._get_table().query(**kwargs)
            items.extend(page.get('Items', []))
            if 'LastEvaluatedKey' not in page:
                break
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']
        return items[:max_items]

    def _get_table(self):
        if not self._table_name:
            raise AuditUnavailable('AUDIT_TABLE is not configured')
        if self._table is None:
            ddb = self._ddb or boto3.resource('dynamodb', config=_DDB_CONFIG)
            self._table = ddb.Table(self._table_name)
        return self._table


def _public(item: Dict[str, Any]) -> Dict[str, Any]:
    return events.to_jsonable({k: v for k, v in item.items() if k not in _INTERNAL_KEYS})


def _parse_data(item: Dict[str, Any]) -> Dict[str, Any]:
    try:
        parsed = json.loads(item.get('data') or '{}')
    except ValueError:
        return {'error': 'unreadable_step_data'}
    return parsed if isinstance(parsed, dict) else {'value': parsed}


def _run_summary(item: Dict[str, Any]) -> Dict[str, Any]:
    details = events.to_jsonable(item.get('details') or {})
    return {
        'pipeline_id': details.get('pipeline_id', ''),
        'correlation_id': str(item.get('pk', ''))[len('REQ#'):],
        'status': details.get('status', ''),
        'severity': details.get('severity', ''),
        'services': details.get('services', []),
        'quotas_found': details.get('quotas_found', 0),
        'accounts': details.get('accounts', []),
        'regions': details.get('regions', []),
        'started_at': details.get('started_at'),
        'completed_at': details.get('ended_at'),
        'ts': item.get('ts'),
    }
