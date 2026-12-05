# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Puts one EventBridge event per finding (plus a scan summary event) on an event bus.

Rules on the bus route them anywhere EventBridge reaches: ticketing, chat, remediation.
"""

import json
from typing import Any, Dict, List, Optional

from botocore.exceptions import BotoCoreError, ClientError

from ..base import (KIND_NOTIFIER, ClientProvider, Finding, NotifyResult, default_hub_client,
                    findings_to_dicts, sort_findings)

SOURCE = 'multi-account-quota-agent'
DETAIL_TYPE_FINDING = 'Multi-Account Quota Agent Quota Finding'
DETAIL_TYPE_SUMMARY = 'Multi-Account Quota Agent Scan Summary'
MAX_ENTRIES_PER_CALL = 10
MAX_FINDINGS = 50
_MAX_SUMMARY_CHARS = 10000


class EventBridgeNotifier:
    id = 'eventbridge_notifier'
    name = 'eventbridge_notifier'
    version = '1.0.0'
    kind = KIND_NOTIFIER

    def __init__(self, settings: Optional[Dict[str, Any]] = None, clients: ClientProvider = default_hub_client):
        settings = settings or {}
        self._bus = str(settings.get('event_bus_name') or 'default')
        self._clients = clients
        self.required_iam = [{
            'Sid': 'EventBridgeNotifierPutEvents',
            'Effect': 'Allow',
            'Action': ['events:PutEvents'],
            'Resource': f'arn:aws:events:*:*:event-bus/{self._bus}',
        }]

    def healthcheck(self) -> None:
        """Nothing to verify locally: PutEvents reports a missing bus per call."""

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult:
        if not findings:
            return NotifyResult(self.name, False, 'no findings to send')
        ordered = sort_findings(findings)[:MAX_FINDINGS]
        entries = [self._entry(DETAIL_TYPE_SUMMARY, {
            'summary': summary[:_MAX_SUMMARY_CHARS], 'finding_count': len(findings),
            'highest_severity': ordered[0].severity,
        })]
        entries += [self._entry(DETAIL_TYPE_FINDING, detail) for detail in findings_to_dicts(ordered)]

        try:
            events = self._clients('events')
            failed = 0
            for start in range(0, len(entries), MAX_ENTRIES_PER_CALL):
                response = events.put_events(Entries=entries[start:start + MAX_ENTRIES_PER_CALL])
                failed += response.get('FailedEntryCount', 0)
        except ClientError as exc:
            return NotifyResult(self.name, False, f'PutEvents failed: {exc.response["Error"]["Code"]}')
        except BotoCoreError as exc:
            return NotifyResult(self.name, False, f'PutEvents failed: {type(exc).__name__}')
        if failed:
            return NotifyResult(self.name, False, f'{failed} of {len(entries)} events were rejected')
        return NotifyResult(self.name, True, f'put {len(entries)} events on bus {self._bus}')

    def _entry(self, detail_type: str, detail: dict) -> dict:
        return {'Source': SOURCE, 'DetailType': detail_type, 'Detail': json.dumps(detail),
                'EventBusName': self._bus}


PLUGIN = EventBridgeNotifier
