# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Posts a scan summary to a Slack incoming webhook.

The webhook URL is a secret: it is read from an SSM SecureString parameter named in
settings.webhook_param, never logged, and never included in a result or error text.
"""

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError

from ..base import (KIND_NOTIFIER, ClientProvider, Finding, NotifyResult, default_hub_client,
                    sort_findings)
from ..formatting import truncate

ALLOWED_WEBHOOK_HOSTS = ('hooks.slack.com', 'hooks.slack-gov.com')
WEBHOOK_CACHE_SECONDS = 300.0
POST_TIMEOUT_SECONDS = 5
MAX_FINDING_BLOCKS = 8
_SECTION_LIMIT = 2900
_HEADER_LIMIT = 150
_ICONS = {'ERROR': ':rotating_light:', 'WARN': ':warning:', 'WATCH': ':eyes:'}

# Posts a JSON body and returns the HTTP status code; replaceable in tests.
HttpPost = Callable[[str, bytes, float], int]


def post_json(url: str, body: bytes, timeout: float) -> int:
    target = url.strip() if isinstance(url, str) else ''
    parsed = urlparse(target)
    if parsed.scheme != 'https' or not parsed.hostname:  # urlparse lower-cases the scheme
        raise urllib.error.URLError('only https URLs are allowed')
    request = urllib.request.Request(target, data=body, method='POST',
                                     headers={'Content-Type': 'application/json'})
    try:
        # The scheme is checked above, so urlopen cannot be pointed at file: or another scheme.
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _escape(text: str) -> str:
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _finding_block(finding: Finding) -> dict:
    icon = _ICONS.get(finding.severity, ':information_source:')
    text = (f'{icon} *{finding.severity}* {_escape(finding.title)}\n'
            f'`{finding.service_code}` `{finding.quota_code}` in {finding.region}, account '
            f'{finding.account_id}: *{finding.utilization:.1f}%* used')
    links = [f'<{link}|link>' for link in finding.links if link.startswith('https://')]
    if links:
        text += '\n' + ' '.join(links)
    return {'type': 'section', 'text': {'type': 'mrkdwn', 'text': truncate(text, _SECTION_LIMIT)}}


class SlackNotifier:
    id = 'slack_notifier'
    name = 'slack_notifier'
    version = '1.0.0'
    kind = KIND_NOTIFIER

    def __init__(self, settings: Optional[Dict[str, Any]] = None, clients: ClientProvider = default_hub_client,
                 post: HttpPost = post_json, clock: Callable[[], float] = time.monotonic):
        settings = settings or {}
        self._param = str(settings.get('webhook_param') or '')
        self._clients = clients
        self._post = post
        self._clock = clock
        self._cached: Optional[tuple] = None
        resource = f'arn:aws:ssm:*:*:parameter{self._param if self._param.startswith("/") else "/" + self._param}'
        self.required_iam = [
            {'Sid': 'SlackNotifierReadWebhook', 'Effect': 'Allow', 'Action': ['ssm:GetParameter'],
             'Resource': resource},
            {'Sid': 'SlackNotifierDecryptWebhook', 'Effect': 'Allow', 'Action': ['kms:Decrypt'],
             'Resource': '*', 'Condition': {'StringLike': {'kms:ViaService': 'ssm.*.amazonaws.com'}}},
        ] if self._param else []

    def healthcheck(self) -> None:
        self._webhook_url(force=True)

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult:
        if not findings:
            return NotifyResult(self.name, False, 'no findings to send')
        try:
            url = self._webhook_url()
        except (ValueError, RuntimeError) as exc:
            return NotifyResult(self.name, False, str(exc))
        body = json.dumps(self._payload(findings, summary)).encode('utf-8')
        try:
            status = self._post(url, body, POST_TIMEOUT_SECONDS)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return NotifyResult(self.name, False, f'Slack request failed: {type(exc).__name__}')
        if status != 200:
            return NotifyResult(self.name, False, f'Slack returned HTTP {status}')
        return NotifyResult(self.name, True, f'posted {len(findings)} finding(s)')

    def _payload(self, findings: List[Finding], summary: str) -> dict:
        ordered = sort_findings(findings)
        title = truncate(f'Multi-Account Quota Agent: {len(findings)} quota finding(s), highest {ordered[0].severity}',
                         _HEADER_LIMIT)
        blocks: List[dict] = [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': title}},
            {'type': 'section', 'text': {'type': 'mrkdwn', 'text': truncate(_escape(summary), _SECTION_LIMIT)}},
            {'type': 'divider'},
        ]
        blocks += [_finding_block(f) for f in ordered[:MAX_FINDING_BLOCKS]]
        omitted = len(ordered) - MAX_FINDING_BLOCKS
        if omitted > 0:
            blocks.append({'type': 'context', 'elements': [
                {'type': 'mrkdwn', 'text': f'and {omitted} more finding(s) in the audit log'}]})
        return {'text': title, 'blocks': blocks}

    def _webhook_url(self, force: bool = False) -> str:
        if not self._param:
            raise ValueError('settings.webhook_param is not set')
        if not force and self._cached and self._clock() - self._cached[0] < WEBHOOK_CACHE_SECONDS:
            return self._cached[1]
        try:
            ssm = self._clients('ssm')
            url = ssm.get_parameter(Name=self._param, WithDecryption=True)['Parameter']['Value'].strip()
        except ClientError as exc:
            raise RuntimeError(f'cannot read webhook parameter: {exc.response["Error"]["Code"]}') from None
        except BotoCoreError as exc:
            raise RuntimeError(f'cannot read webhook parameter: {type(exc).__name__}') from None
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname not in ALLOWED_WEBHOOK_HOSTS:
            raise ValueError(f'webhook parameter is not an https URL on {" or ".join(ALLOWED_WEBHOOK_HOSTS)}')
        self._cached = (self._clock(), url)
        return url


PLUGIN = SlackNotifier
