# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Slack integration: answers mentions and direct messages, and posts proactive alerts.

Slack users have no Cognito identity. Each message runs under the context of the
Slack user (`slack:<user id>`, no groups), so Slack conversations are stored per
user and Slack can never reach an approver-only action.
"""

import logging
from typing import Any, Dict, List, Optional

from slack_bolt import App
from slack_bolt.adapter.aws_lambda import SlackRequestHandler
from slack_sdk.errors import SlackApiError

from agent.core import QuotaIntelligenceAgent
from context import RequestContext, reset_current_context, set_current_context
from data.models import AgentResponse, QuotaAlert, SlackConfig
from limits import LimitExceeded, UsageLimiter
from validation import ResponseSanitizer

logger = logging.getLogger(__name__)

GREETING = ("Hi. Ask me about your AWS service quotas. For example: 'What are my EC2 quotas?' or "
            "'Predict when my Lambda concurrent executions will run out'")
FAILURE_TEXT = 'Sorry, I could not process that request. Please try again.'
_ALERT_COLORS = {'OK': '#36a64f', 'WARN': '#ff9900', 'ERROR': '#ff0000'}


class SlackIntegration:
    def __init__(self, config: SlackConfig, agent: QuotaIntelligenceAgent, limiter: Optional[UsageLimiter] = None):
        self.config = config
        self.agent = agent
        self.limiter = limiter
        self.app = App(token=config.bot_token, signing_secret=config.signing_secret, process_before_response=True)
        self._register_handlers()
        self.handler = SlackRequestHandler(self.app)

    def _register_handlers(self) -> None:
        @self.app.event('app_mention')
        def handle_app_mention(event, say, client):
            self.handle_mention(event, say, client)

        @self.app.event('message')
        def handle_message(event, say, client):
            if event.get('channel_type') == 'im':
                self.handle_dm(event, say, client)

    def handle_mention(self, event: Dict[str, Any], say, client) -> None:
        user_id, channel_id = event.get('user'), event.get('channel')
        thread_ts = event.get('thread_ts') or event.get('ts')
        text = event.get('text', '').replace(f"<@{client.auth_test()['user_id']}>", '').strip()
        if not text:
            say(text=GREETING, thread_ts=thread_ts)
            return
        client.chat_postMessage(channel=channel_id, text='Thinking...', thread_ts=thread_ts)
        self._answer(user_id, text, f'slack-{channel_id}-{thread_ts}', say, thread_ts=thread_ts)

    def handle_dm(self, event: Dict[str, Any], say, client) -> None:
        if event.get('bot_id') or not event.get('text'):
            return
        user_id = event.get('user')
        client.chat_postMessage(channel=event.get('channel'), text='Thinking...')
        self._answer(user_id, event['text'], f'slack-dm-{user_id}', say)

    def _answer(self, user_id: str, text: str, session_id: str, say, **say_kwargs: Any) -> None:
        ctx = RequestContext.from_slack(user_id)
        token = set_current_context(ctx)
        try:
            if self.limiter:
                self.limiter.start_request(ctx.actor.sub)
            response = self.agent.invoke(text, session_id)
            if self.limiter:
                usage = response.usage
                self.limiter.record_tokens(
                    ctx.actor.sub, usage['input_tokens'] + usage['cache_read_tokens'] + usage['cache_write_tokens'],
                    usage['output_tokens'])
            say(blocks=self._format_response_blocks(response), **say_kwargs)
        except LimitExceeded as exc:
            say(text=f'You have reached your daily {exc.kind} limit. It resets at {exc.resets_at}.', **say_kwargs)
        except Exception:  # noqa: BLE001 - the user gets a generic message; details stay in the logs
            logger.exception('Error handling Slack message')
            say(text=FAILURE_TEXT, **say_kwargs)
        finally:
            reset_current_context(token)

    @staticmethod
    def _format_response_blocks(response: AgentResponse) -> List[Dict[str, Any]]:
        # The same masking as the chat answer: keys and the account id inside an ARN, not a bare account id.
        text = ResponseSanitizer.sanitize_text(response.message, mask_account_ids=False)
        blocks: List[Dict[str, Any]] = [{'type': 'section', 'text': {'type': 'mrkdwn', 'text': text}}]
        tools = sorted({call['name'] for call in response.tool_calls})
        if tools:
            blocks.append({'type': 'context',
                           'elements': [{'type': 'mrkdwn', 'text': f"_Tools used: {', '.join(tools)}_"}]})
        return blocks

    def post_proactive_alert(self, alert: QuotaAlert) -> bool:
        """Post to the configured alert channel; False when none is configured or Slack rejects it."""
        if not self.config.alert_channel:
            logger.warning('SLACK_ALERT_CHANNEL is not set; alert not posted')
            return False
        try:
            self.app.client.chat_postMessage(
                channel=self.config.alert_channel,
                text=f'Quota alert: {alert.service_code} - {alert.quota_name}',
                attachments=[{'color': _ALERT_COLORS.get(alert.status, '#808080'),
                              'blocks': self._format_alert_blocks(alert)}],
            )
            return True
        except SlackApiError:
            logger.exception('Error posting alert to Slack')
            return False

    @staticmethod
    def _format_alert_blocks(alert: QuotaAlert) -> List[Dict[str, Any]]:
        fields = [
            ('Service', alert.service_code), ('Quota', alert.quota_name), ('Account', alert.account_id),
            ('Region', alert.region), ('Utilization', f'{alert.current_utilization_pct:.1f}%'),
        ]
        blocks: List[Dict[str, Any]] = [
            {'type': 'header', 'text': {'type': 'plain_text', 'text': f'Quota alert: {alert.status}'}},
            {'type': 'section', 'fields': [{'type': 'mrkdwn', 'text': f'*{label}:*\n{value}'} for label, value in fields]},
        ]
        if alert.prediction and alert.prediction.days_until_exhaustion:
            blocks.append({'type': 'section', 'text': {'type': 'mrkdwn', 'text': (
                f'*Prediction:*\nMay be exhausted in about *{alert.prediction.days_until_exhaustion} days*')}})
        if alert.recommendation:
            blocks.append({'type': 'section', 'text': {'type': 'mrkdwn', 'text': f'*Recommendation:*\n{alert.recommendation}'}})
        blocks.append({'type': 'context', 'elements': [{'type': 'mrkdwn', 'text': f'Generated at {alert.timestamp.isoformat()}'}]})
        return blocks

    def handle_lambda_event(self, event: Dict[str, Any], context: Any) -> Dict[str, Any]:
        return self.handler.handle(event, context)
