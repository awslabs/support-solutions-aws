# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Runtime configuration discovery. The CDK stack writes one JSON document to an SSM parameter; every component
(Lambda handler, CLI, MCP server) reads it, so nothing is hard-coded and nothing needs to be copied around."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


def resolve_region(explicit: str | None = None) -> str | None:
    """boto3 reads AWS_DEFAULT_REGION but not AWS_REGION; accept both (explicit value first, then AWS_REGION)."""
    return explicit or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or None


@dataclass
class Config:
    prefix: str
    region: str
    table: str
    bucket: str
    sender: str
    recipients_param: str
    models: list[str] = field(default_factory=list)
    guardrails: list[list[str]] = field(default_factory=list)       # [[model_id, guardrail_arn, version], ...]
    dashboards: dict = field(default_factory=dict)                  # {"overview": name, "investigation": name}
    handler_log_group: str = ""
    llm_model_id: str = "global.anthropic.claude-sonnet-4-6"
    retention_days: int = 90
    account: str = ""                       # the hub's own account id; events from any other account/Region are read through the reader role
    hub_bus_arn: str = ""                   # where spokes send alarm events and inventories
    reader_role: str = ""                   # name of the read-only role every spoke creates for the hub (<prefix>-reader)
    auto_discover: bool = True
    adapter: dict | None = None            # None = Amazon Bedrock native metrics; or {"type": "namespace", ...}, see adapters.build_adapter

    @staticmethod
    def param_name(prefix: str) -> str:
        return f"/{prefix}/config"

    @classmethod
    def load(cls, ssm, prefix: str | None = None) -> "Config":
        prefix = prefix or os.environ.get("TAL_PREFIX", "tal-advisor")
        raw = ssm.get_parameter(Name=cls.param_name(prefix))["Parameter"]["Value"]
        return cls(**json.loads(raw))

    def dumps(self) -> str:
        return json.dumps(self.__dict__)
