# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""FastMCP server. Run locally over stdio, or over streamable HTTP (for Amazon Bedrock AgentCore Runtime)."""
from __future__ import annotations

import argparse
import os
from typing import Optional

from mcp.server.fastmcp import FastMCP

from .agent import ask
from .toolbox import ToolBox

INSTRUCTIONS = ("The advisor watches Amazon Bedrock inference for throttling, capacity errors, latency regressions and guardrail false positives. "
                "Tools are read-only except send_report_email. Findings are advisory and must be verified before you act.")

_tb: Optional[ToolBox] = None


def toolbox() -> ToolBox:
    global _tb
    if _tb is None:
        _tb = ToolBox.from_aws(os.environ.get("TAL_PREFIX"))
    return _tb


def create_server(tb_factory=toolbox, host: str = "127.0.0.1", port: int = 8000, stateless: bool = False, bedrock_factory=None) -> FastMCP:
    mcp = FastMCP("tal-advisor", instructions=INSTRUCTIONS, host=host, port=port, stateless_http=stateless)

    @mcp.tool()
    def get_status() -> dict:
        """Monitored models, fleet summary (workloads and their states across accounts and Regions), alarm states, open incidents and dashboard links."""
        return tb_factory().get_status()

    @mcp.tool()
    def list_incidents(limit: int = 10, status: Optional[str] = None) -> dict:
        """Recent incidents, newest first. status: OPEN or RECOVERED (optional)."""
        return tb_factory().list_incidents(limit, status)

    @mcp.tool()
    def get_incident_report(incident_id: str, stage: str = "open", format: str = "text") -> dict:
        """The stored report for an incident. stage: open|update|recovery. format: text|html|json."""
        return tb_factory().get_incident_report(incident_id, stage, format)

    @mcp.tool()
    def get_remediation_plan(incident_id: Optional[str] = None, diagnosis_class: Optional[str] = None) -> dict:
        """Advisory remediation options with copy-paste examples, for an incident or a diagnosis class (for example RPM_THROTTLE)."""
        return tb_factory().get_remediation_plan(incident_id, diagnosis_class)

    @mcp.tool()
    def list_workloads(owner: Optional[str] = None, account: Optional[str] = None, region: Optional[str] = None, state: Optional[str] = None,
                       name: Optional[str] = None, limit: int = 100) -> dict:
        """Every workload watched in every account and Region: name, model, owner, tier and overall state (ALARM first). Filter by owner, account, region, state or name."""
        return tb_factory().list_workloads(owner, account, region, state, name, limit)

    @mcp.tool()
    def diagnose_now(model_id: Optional[str] = None, window_minutes: int = 5, workload: Optional[str] = None,
                     account: Optional[str] = None, region: Optional[str] = None) -> dict:
        """Run a fresh diagnosis from live CloudWatch metrics. Pass a workload name (see list_workloads) or a model id; add account and region for another account or Region."""
        return tb_factory().diagnose_now(model_id, window_minutes, workload, account, region)

    @mcp.tool()
    def send_report_email(incident_id: str, stage: str = "open") -> dict:
        """Re-send a stored incident report to the registered recipients. Recipients can only be changed with the CLI."""
        return tb_factory().send_report_email(incident_id, stage)

    @mcp.tool()
    def ask_tal(question: str) -> dict:
        """Ask the advisor a question in plain language, for example 'why did latency spike an hour ago?'. It inspects live data with its read-only tools."""
        if os.environ.get("TAL_DISABLE_LLM") == "1":
            return {"error": "ask_tal is disabled on this server"}
        tb = tb_factory()
        if bedrock_factory:
            client = bedrock_factory()
        else:
            import boto3
            client = boto3.Session(region_name=tb.cfg.region).client("bedrock-runtime")
        return ask(tb, client, tb.cfg.llm_model_id, question)

    return mcp


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Troubleshooting Advisor for LLM Inference MCP server")
    ap.add_argument("--transport", choices=["stdio", "streamable-http"], default=os.environ.get("TAL_MCP_TRANSPORT", "stdio"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)
    http = a.transport == "streamable-http"
    create_server(host=a.host, port=a.port, stateless=http).run(transport=a.transport)


if __name__ == "__main__":
    main()
