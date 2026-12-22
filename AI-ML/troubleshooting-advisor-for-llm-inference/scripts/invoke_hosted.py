# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Call the hosted MCP server on AgentCore Runtime with SigV4 (IAM) authentication. Needs boto3 and httpx.

    python scripts/invoke_hosted.py --arn <RUNTIME_ARN> [--region <REGION>] [--tool get_status] [--args '{}']
"""
import argparse
import json
from urllib.parse import quote

import boto3
import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arn", required=True, help="runtime ARN from the stack output")
    ap.add_argument("--region", default=None)
    ap.add_argument("--tool", default="get_status")
    ap.add_argument("--args", default="{}")
    a = ap.parse_args()
    region = a.region or a.arn.split(":")[3]
    url = f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/{quote(a.arn, safe='')}/invocations?qualifier=DEFAULT"
    creds = boto3.Session(region_name=region).get_credentials()

    def call(method, params=None, session_id=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if not notify:
            body["id"] = 1
        if params is not None:
            body["params"] = params
        data = json.dumps(body)
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        req = AWSRequest(method="POST", url=url, data=data, headers=headers)
        SigV4Auth(creds, "bedrock-agentcore", region).add_auth(req)
        resp = httpx.post(url, headers=dict(req.headers), content=data, timeout=120)
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return resp, json.loads(line[5:].strip())
        return resp, (resp.json() if resp.headers.get("content-type", "").startswith("application/json") and resp.text else None)

    resp, init = call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "invoke-hosted", "version": "1"}})
    print("initialize:", resp.status_code, (init or {}).get("result", {}).get("serverInfo"))
    sid = resp.headers.get("mcp-session-id")
    call("notifications/initialized", session_id=sid, notify=True)
    _, tools = call("tools/list", session_id=sid)
    print("tools:", [t["name"] for t in tools["result"]["tools"]])
    _, out = call("tools/call", {"name": a.tool, "arguments": json.loads(a.args)}, session_id=sid)
    print(f"\n{a.tool}:\n" + out["result"]["content"][0]["text"][:1500])


if __name__ == "__main__":
    main()
