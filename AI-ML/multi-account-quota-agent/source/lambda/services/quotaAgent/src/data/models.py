# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Data models shared by the agent, the Lambda handler and the Slack integration."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


@dataclass
class AgentConfig:
    """Configuration for the Multi-Account Quota Agent."""

    hub_account_id: str
    aws_region: str
    model_id: str      # no default: a missing id must never become a model the operator did not choose
    warn_threshold_pct: float = 80.0
    critical_threshold_pct: float = 90.0

    def __post_init__(self) -> None:
        if not (0 <= self.warn_threshold_pct <= 100):
            raise ValueError('warn_threshold_pct must be between 0 and 100')
        if not (0 <= self.critical_threshold_pct <= 100):
            raise ValueError('critical_threshold_pct must be between 0 and 100')
        if self.warn_threshold_pct >= self.critical_threshold_pct:
            raise ValueError('warn_threshold_pct must be less than critical_threshold_pct')


@dataclass
class AgentResponse:
    """Response from one agent turn.

    usage holds input_tokens, output_tokens, cache_read_tokens, cache_write_tokens and model_id;
    tool_calls holds one {name, args_sha256, duration_ms, status} entry per tool call.
    """

    message: str
    session_id: str
    usage: Dict[str, Any] = field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.session_id:
            raise ValueError('session_id cannot be empty')


@dataclass
class ExhaustionPrediction:
    """Quota exhaustion prediction."""

    days_until_exhaustion: Optional[int]
    predicted_date: Optional[datetime]
    current_utilization_pct: float
    growth_rate_pct_per_day: float
    confidence: str
    recommendation: str

    def __post_init__(self) -> None:
        if self.days_until_exhaustion is not None and self.days_until_exhaustion <= 0:
            raise ValueError('days_until_exhaustion must be positive or None')
        if self.current_utilization_pct < 0:
            raise ValueError('current_utilization_pct must be non-negative')
        if self.confidence not in ('high', 'medium', 'low'):
            raise ValueError(f'Invalid confidence: {self.confidence}')


@dataclass
class QuotaAlert:
    """Proactive quota alert."""

    service_code: str
    quota_code: str
    quota_name: str
    account_id: str
    region: str
    current_utilization_pct: float
    status: str
    prediction: Optional[ExhaustionPrediction]
    recommendation: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if self.current_utilization_pct < 0:
            raise ValueError('current_utilization_pct must be non-negative')
        if self.status not in ('OK', 'WARN', 'ERROR'):
            raise ValueError(f'Invalid status: {self.status}')


@dataclass
class SlackConfig:
    """Configuration for Slack integration."""

    bot_token: str
    signing_secret: str
    alert_channel: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.bot_token:
            raise ValueError('bot_token cannot be empty')
        if not self.signing_secret:
            raise ValueError('signing_secret cannot be empty')
