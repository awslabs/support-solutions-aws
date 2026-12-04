# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Slack integration wiring."""

import functools
import os
from typing import Optional

from api import deps
from data.models import SlackConfig
from integrations import SlackIntegration


@functools.lru_cache(maxsize=1)
def slack_integration() -> Optional[SlackIntegration]:
    """The Slack integration, or None when the bot token and signing secret are not configured."""
    bot_token = os.environ.get('SLACK_BOT_TOKEN')
    signing_secret = os.environ.get('SLACK_SIGNING_SECRET')
    if not (bot_token and signing_secret):
        return None
    config = SlackConfig(bot_token=bot_token, signing_secret=signing_secret,
                         alert_channel=os.environ.get('SLACK_ALERT_CHANNEL') or None)
    return SlackIntegration(config, deps.agent(deps.chat_model_id()), limiter=deps.limiter())
