# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Builds the stacks for the chosen deployment mode (``-c deploy=both|hub|spoke``). Used by ``app.py`` and by the tests."""
from __future__ import annotations

import os

import aws_cdk as cdk

from .settings import Settings, parse_bus_arn
from .stacks.core_stack import TalCoreStack


def build(app: cdk.App, env: cdk.Environment | None = None) -> dict:
    s = Settings.from_context(app.node)
    if env is None:
        env = cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region=os.environ.get("CDK_DEFAULT_REGION"))
    out: dict = {"settings": s}
    core = None
    if s.has_hub:
        core = out["hub"] = TalCoreStack(app, s.prefix, settings=s, env=env, description="Troubleshooting Advisor for LLM Inference hub: incident handling, storage, email and dashboards")
    if s.has_spoke:
        from .stacks.spoke_stack import TalSpokeStack
        # in "both" mode the ARN is built from the hub's fixed bus name, so the stacks share no CloudFormation exports (they stay independently updatable)
        bus_arn = f"arn:{cdk.Aws.PARTITION}:events:{cdk.Aws.REGION}:{cdk.Aws.ACCOUNT_ID}:event-bus/{s.prefix}-hub" if core else s.hub_bus_arn
        hub_account = cdk.Aws.ACCOUNT_ID if core else parse_bus_arn(s.hub_bus_arn)[0]
        # a standalone (packaged) spoke has no CDK assets and is not tied to one account or Region: the same template installs anywhere
        kw = {"synthesizer": cdk.LegacyStackSynthesizer()} if s.standalone else {"env": env}
        spoke = out["spoke"] = TalSpokeStack(app, f"{s.prefix}-spoke", settings=s, hub_bus_arn=bus_arn, hub_account=hub_account, **kw,
                                                  description="Troubleshooting Advisor for LLM Inference spoke: workload discovery, alarms and event forwarding for one account and Region")
        if core:
            spoke.add_stack_dependency(core)
    if s.deploy_hosted_mcp and core:
        from .stacks.mcp_stack import HostedMcpStack
        out["mcp"] = HostedMcpStack(app, f"{s.prefix}-mcp", settings=s, core=core, env=env, description="Troubleshooting Advisor for LLM Inference: hosted MCP server on Amazon Bedrock AgentCore Runtime")
    for k, v in s.tags.items():
        cdk.Tags.of(app).add(k, v)
    return out
