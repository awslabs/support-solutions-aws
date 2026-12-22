# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Validate a deployment: start the MCP server over stdio (as an IDE would) and call each read-only tool.

    TAL_PREFIX=<your-prefix> python scripts/mcp_smoke.py [--ask "your question"]
"""
import argparse
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def show(title: str, result) -> None:
    text = result.content[0].text if result.content else ""
    print(f"\n== {title}\n{text[:900]}{'...' if len(text) > 900 else ''}")


async def main(ask: str | None) -> int:
    params = StdioServerParameters(command=sys.executable, args=["-m", "tal_advisor.mcp_server.server"], env={**os.environ})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        tools = [t.name for t in (await s.list_tools()).tools]
        print("tools:", ", ".join(tools))
        show("get_status", await s.call_tool("get_status", {}))
        show("list_incidents", await s.call_tool("list_incidents", {"limit": 3}))
        d = await s.call_tool("diagnose_now", {})
        data = json.loads(d.content[0].text)
        print("\n== diagnose_now\n", data.get("diagnosis", data).get("summary", data), "| class:", data.get("diagnosis", {}).get("class"))
        show("get_remediation_plan(TPM_THROTTLE)", await s.call_tool("get_remediation_plan", {"diagnosis_class": "TPM_THROTTLE"}))
        if ask:
            show(f"ask_tal: {ask}", await s.call_tool("ask_tal", {"question": ask}))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ask", help="also call ask_tal with this question (uses Amazon Bedrock model invocation)")
    sys.exit(asyncio.run(main(ap.parse_args().ask)))
