# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Recording fakes for the audit writer and reader."""

from typing import Any, Dict, List, Optional


class FakeAuditWriter:
    def __init__(self):
        self.events: List[Dict[str, Any]] = []

    def record(self, ctx, action, *, outcome, **fields) -> str:
        self.events.append({'action': action, 'outcome': outcome, 'ctx': ctx, **fields})
        return f'evt-{len(self.events)}'

    def actions(self) -> List[str]:
        return [e['action'] for e in self.events]

    def last(self, action: str) -> Dict[str, Any]:
        return next(e for e in reversed(self.events) if e['action'] == action)


class FakeAuditReader:
    def __init__(self, runs: Optional[List[dict]] = None, events: Optional[List[dict]] = None,
                 pipelines: Optional[Dict[str, dict]] = None):
        self.runs = runs or []
        self.events = events or []
        self.pipelines = pipelines or {}
        self.calls: List[tuple] = []

    def list_runs(self, actor_sub, limit=20):
        self.calls.append(('list_runs', actor_sub, limit))
        return self.runs[:limit]

    def events_for_correlation(self, correlation_id, actor_sub, is_approver):
        self.calls.append(('events_for_correlation', correlation_id, actor_sub, is_approver))
        return self.events

    def get_pipeline(self, pipeline_id, actor_sub, is_approver):
        self.calls.append(('get_pipeline', pipeline_id, actor_sub, is_approver))
        return self.pipelines.get(pipeline_id)
