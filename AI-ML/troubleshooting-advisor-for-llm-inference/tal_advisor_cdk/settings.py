# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deployment settings read from CDK context (``cdk deploy -c key=value``). No values are hard-coded."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

MODES = ("hub", "spoke", "both")


def _csv(v) -> list[str]:
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _truthy(v, default: bool) -> bool:
    return default if v is None else str(v).lower() in ("1", "true", "yes")


def parse_bus_arn(arn: str) -> tuple[str, str]:
    """-> (account, region) of an EventBridge bus ARN. Raises ValueError when it is not one."""
    m = re.match(r"^arn:[a-z-]+:events:([a-z0-9-]+):(\d{12}):event-bus/[\w.\-/]+$", arn or "")
    if not m:
        raise ValueError(f"hub_bus_arn is not an EventBridge event bus ARN: {arn!r}")
    return m.group(2), m.group(1)


@dataclass
class Settings:
    prefix: str
    models: list[str]                    # always watched, in addition to anything discovered
    recipients: list[str]
    sender: str
    deploy: str = "both"                 # hub | spoke | both
    auto_discover: bool = True           # watch every model that receives traffic; False = static list and tagged profiles only
    discovery_minutes: int = 15
    spoke_accounts: list[str] = field(default_factory=list)   # accounts allowed to send events to the hub bus
    org_id: str = ""                     # or: every account of this AWS Organization
    hub_bus_arn: str = ""                # spoke-only: where to forward alarm events
    standalone: bool = False             # spoke packaged for manual install (no CDK bootstrap, code supplied as a parameter)
    guardrails: list[list[str]] = field(default_factory=list)   # [[model, arn, version]]
    create_ses_identities: bool = True
    throttle_threshold: float = 5
    server_error_threshold: float = 3
    latency_alarm: bool = True
    guardrail_block_pct: float = 25
    llm_model_id: str = "global.anthropic.claude-sonnet-4-6"
    retention_days: int = 90
    tags: dict = field(default_factory=dict)
    deploy_hosted_mcp: bool = False
    create_default_alarms: bool = True
    create_dashboards: bool = True
    adapter: dict | None = None
    handler_concurrency: int = 0         # reserved concurrency for the incident handler; 0 = unreserved (the default)

    @property
    def has_hub(self) -> bool:
        return self.deploy in ("hub", "both")

    @property
    def has_spoke(self) -> bool:
        return self.deploy in ("spoke", "both")

    @classmethod
    def from_context(cls, ctx) -> "Settings":
        g = ctx.try_get_context
        deploy = (g("deploy") or "both").lower()
        if deploy not in MODES:
            raise ValueError(f"deploy must be one of {', '.join(MODES)}")
        models, recipients = _csv(g("model_ids")), _csv(g("notification_emails") or g("notification_email"))
        hub_bus_arn = g("hub_bus_arn") or ""
        if deploy != "spoke" and not recipients:
            raise ValueError("Set who receives reports: -c notification_emails=<EMAIL>[,<EMAIL>...]")
        if deploy == "spoke":
            if not hub_bus_arn:
                raise ValueError("A spoke needs the hub to report to: -c hub_bus_arn=<EVENT_BUS_ARN> (printed as HubBusArn by the hub deployment)")
            parse_bus_arn(hub_bus_arn)
        auto = _truthy(g("auto_discover"), True)
        guardrails = []
        for spec in _csv(g("guardrails")):                       # <model_id>|<guardrail_arn>|<version>
            parts = spec.split("|")
            if len(parts) != 3:
                raise ValueError("guardrails must look like <model_id>|<guardrail_arn>|<version>")
            guardrails.append(parts)
        tags = dict(t.split("=", 1) for t in _csv(g("tags")) if "=" in t)
        accounts = _csv(g("spoke_accounts"))
        for a in accounts:
            if not re.fullmatch(r"\d{12}", a):
                raise ValueError(f"spoke_accounts must be 12-digit account ids, got {a!r}")
        concurrency = int(g("handler_concurrency") or 0)
        if concurrency < 0:
            raise ValueError("handler_concurrency must be 0 (unreserved) or a positive number of concurrent handlers")
        org = g("org_id") or ""
        if org and not re.fullmatch(r"o-[a-z0-9]{10,32}", org):
            raise ValueError(f"org_id must look like o-xxxxxxxxxx, got {org!r}")
        return cls(prefix=g("prefix") or "tal-advisor", models=models, recipients=recipients, sender=g("sender_email") or (recipients[0] if recipients else ""),
                   deploy=deploy, auto_discover=auto, discovery_minutes=int(g("discovery_minutes") or 15), spoke_accounts=accounts, org_id=org,
                   hub_bus_arn=hub_bus_arn, standalone=_truthy(g("standalone"), False),
                   guardrails=guardrails, create_ses_identities=_truthy(g("create_ses_identities"), True),
                   throttle_threshold=float(g("throttle_threshold") or 5), server_error_threshold=float(g("server_error_threshold") or 3),
                   latency_alarm=_truthy(g("latency_alarm"), True), guardrail_block_pct=float(g("guardrail_block_pct") or 25),
                   llm_model_id=g("llm_model_id") or cls.llm_model_id, retention_days=int(g("retention_days") or 90), tags=tags,
                   deploy_hosted_mcp=_truthy(g("deploy_hosted_mcp"), False), create_default_alarms=_truthy(g("create_default_alarms"), True),
                   create_dashboards=_truthy(g("create_dashboards"), True), adapter=json.loads(g("adapter_json")) if g("adapter_json") else None,
                   handler_concurrency=concurrency)
