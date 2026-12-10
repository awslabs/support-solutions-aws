# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Runtime configuration for the collector, loaded from environment variables.

The SAM template sets these; `Settings.from_env` parses them into typed values
so the rest of the collector never touches ``os.environ`` directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    """Typed view of the collector's environment configuration."""

    regions: tuple[str, ...]
    spoke_role_arns: tuple[str, ...]
    external_id: str | None
    allowed_spoke_role_arn_pattern: str
    scan_self: bool
    metric_namespace: str
    metric_strategy: str
    alert_lead_days: int
    metadata_max_age_days: int
    alert_topic_arn: str | None
    max_retry_attempts: int
    retry_mode: str
    state_table_name: str | None = None
    inventory_bucket: str | None = None
    data_bucket: str | None = None
    # v2 org-wide fan-out
    org_scan: bool = False
    org_ou_id: str | None = None
    spoke_role_name: str | None = None
    results_bucket: str | None = None
    max_concurrent_targets: int = 8
    # v2 fan-out limits. Discovery returns these as numbers so the state machine
    # can read them with MaxConcurrencyPath / ToleratedFailurePercentagePath;
    # Amazon States Language needs integers, and template substitution only
    # produces strings.
    fanout_max_concurrency: int = 40
    fanout_tolerated_failure_percentage: int = 100

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def _csv(key: str) -> tuple[str, ...]:
            return tuple(s.strip() for s in env.get(key, "").split(",") if s.strip())

        regions = _csv("SCAN_REGIONS") or (
            env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or "us-east-1",
        )
        spokes = _csv("SPOKE_ROLE_ARNS")
        # SCAN_SELF: "true"/"false" force it; empty or "auto" scans the hub's own
        # account only when no spokes are configured.
        scan_self_raw = env.get("SCAN_SELF", "").strip().lower()
        if scan_self_raw in ("", "auto"):
            scan_self_raw = "false" if spokes else "true"
        return cls(
            regions=regions,
            spoke_role_arns=spokes,
            external_id=env.get("EXTERNAL_ID") or None,
            allowed_spoke_role_arn_pattern=env.get("ALLOWED_SPOKE_ROLE_ARN_PATTERN", ""),
            scan_self=scan_self_raw == "true",
            metric_namespace=env.get("METRIC_NAMESPACE", "SageMaker/ContainerEOL"),
            metric_strategy=env.get("METRIC_STRATEGY", "emf"),
            alert_lead_days=int(env.get("ALERT_LEAD_DAYS", "90")),
            metadata_max_age_days=int(env.get("METADATA_MAX_AGE_DAYS", "30")),
            alert_topic_arn=env.get("ALERT_TOPIC_ARN") or None,
            max_retry_attempts=int(env.get("MAX_RETRY_ATTEMPTS", "5")),
            retry_mode=env.get("RETRY_MODE", "standard"),
            state_table_name=env.get("STATE_TABLE_NAME") or None,
            inventory_bucket=env.get("INVENTORY_BUCKET") or None,
            data_bucket=env.get("DATA_BUCKET") or None,
            max_concurrent_targets=max(1, int(env.get("MAX_CONCURRENT_TARGETS", "8"))),
            org_scan=env.get("ORG_SCAN", "false").lower() == "true",
            org_ou_id=env.get("ORG_OU_ID") or None,
            spoke_role_name=env.get("SPOKE_ROLE_NAME") or None,
            results_bucket=env.get("RESULTS_BUCKET") or None,
            fanout_max_concurrency=max(1, int(env.get("FANOUT_MAX_CONCURRENCY", "40"))),
            fanout_tolerated_failure_percentage=min(
                100, max(0, int(env.get("FANOUT_TOLERATED_FAILURE_PERCENTAGE", "100")))
            ),
        )
