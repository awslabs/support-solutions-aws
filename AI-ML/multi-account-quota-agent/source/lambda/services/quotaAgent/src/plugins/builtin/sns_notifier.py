# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publishes a scan summary to an SNS topic (email, SMS, Lambda, chat bridges subscribe to it)."""

import os
from typing import Any, Dict, List, Optional

from botocore.exceptions import BotoCoreError, ClientError

from ..base import (KIND_NOTIFIER, ClientProvider, Finding, NotifyResult, default_hub_client,
                    sort_findings)
from ..formatting import finding_line, subject, truncate

MAX_MESSAGE_CHARS = 20000
MAX_LISTED_FINDINGS = 50
_SUBJECT_LIMIT = 100


def _region_of(topic_arn: str) -> str:
    parts = topic_arn.split(':')
    return parts[3] if len(parts) > 5 and parts[0] == 'arn' else ''


class SnsNotifier:
    id = 'sns_notifier'
    name = 'sns_notifier'
    version = '1.0.0'
    kind = KIND_NOTIFIER

    def __init__(self, settings: Optional[Dict[str, Any]] = None, clients: ClientProvider = default_hub_client):
        settings = settings or {}
        self._topic_arn = settings.get('topic_arn') or os.environ.get('ALERT_TOPIC_ARN', '')
        self._clients = clients
        self.required_iam = [{
            'Sid': 'SnsNotifierPublish',
            'Effect': 'Allow',
            'Action': ['sns:Publish'],
            'Resource': self._topic_arn,
        }] if self._topic_arn else []

    def healthcheck(self) -> None:
        if not _region_of(self._topic_arn):
            raise ValueError('no valid SNS topic ARN: set settings.topic_arn or ALERT_TOPIC_ARN')

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult:
        if not findings:
            return NotifyResult(self.name, False, 'no findings to send')
        try:
            self.healthcheck()
        except ValueError as exc:
            return NotifyResult(self.name, False, str(exc))
        ordered = sort_findings(findings)
        lines = [finding_line(f) for f in ordered[:MAX_LISTED_FINDINGS]]
        omitted = len(ordered) - len(lines)
        if omitted:
            lines.append(f'... and {omitted} more')
        message = truncate('\n\n'.join([summary, '\n'.join(lines)]), MAX_MESSAGE_CHARS)
        try:
            sns = self._clients('sns', region=_region_of(self._topic_arn))
            sns.publish(
                TopicArn=self._topic_arn,
                Subject=truncate(subject(findings), _SUBJECT_LIMIT),
                Message=message,
                MessageAttributes={'severity': {'DataType': 'String', 'StringValue': ordered[0].severity}},
            )
        except ClientError as exc:
            return NotifyResult(self.name, False, f'SNS publish failed: {exc.response["Error"]["Code"]}')
        except BotoCoreError as exc:
            return NotifyResult(self.name, False, f'SNS publish failed: {type(exc).__name__}')
        return NotifyResult(self.name, True, f'published {len(findings)} finding(s)')


PLUGIN = SnsNotifier
