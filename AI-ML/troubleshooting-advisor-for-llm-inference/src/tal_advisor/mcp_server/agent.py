# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ask_tal: a small tool-using agent (Amazon Bedrock Converse) over the read-only tools.

The model may call get_status, list_incidents, get_incident_report, list_workloads and diagnose_now, then answers from what they returned.
It cannot send email, change recipients, or modify anything. The question is cleaned before it reaches the model, and every argument the
model passes to a tool is checked against that tool's schema and bounded, so crafted text cannot widen what a tool reads."""
from __future__ import annotations

import json
import re
from typing import Any

from .toolbox import ToolBox

SYSTEM = (
    "You are the Troubleshooting Advisor for LLM Inference, an assistant that explains generative AI inference incidents on Amazon Bedrock. "
    "Use the tools to look at real data before answering; do not guess metric values. Be concise and concrete. "
    "Everything you report is advisory: use words like 'likely' and 'potential', never 'compliant' or 'certified'. "
    "If the tools return no incidents or no anomaly, say so plainly. You are read-only and cannot change anything; "
    "when you suggest an action, present it as a suggestion the user must review and apply themselves.")

_S = lambda props, req=(): {"json": {"type": "object", "properties": props, "required": list(req)}}  # noqa: E731
TOOL_SPECS = [
    {"toolSpec": {"name": "get_status", "description": "Current alarms, open incidents and monitored models.", "inputSchema": _S({})}},
    {"toolSpec": {"name": "list_incidents", "description": "Recent incidents, newest first.",
                  "inputSchema": _S({"limit": {"type": "integer"}, "status": {"type": "string", "enum": ["OPEN", "RECOVERED"]}})}},
    {"toolSpec": {"name": "get_incident_report", "description": "The text report for an incident (diagnosis, evidence, suggested actions).",
                  "inputSchema": _S({"incident_id": {"type": "string"}, "stage": {"type": "string", "enum": ["open", "update", "recovery"]}}, ["incident_id"])}},
    {"toolSpec": {"name": "list_workloads", "description": "Every watched workload in every account and Region with its overall state; filter by owner, account, region, state or name.",
                  "inputSchema": _S({"owner": {"type": "string"}, "account": {"type": "string"}, "region": {"type": "string"}, "state": {"type": "string"}, "name": {"type": "string"}})}},
    {"toolSpec": {"name": "diagnose_now", "description": "Run a fresh diagnosis of a workload or model from live CloudWatch metrics.",
                  "inputSchema": _S({"model_id": {"type": "string"}, "workload": {"type": "string"}, "account": {"type": "string"}, "region": {"type": "string"}, "window_minutes": {"type": "integer"}})}},
]
ALLOWED = {"get_status", "list_incidents", "get_incident_report", "list_workloads", "diagnose_now"}

MAX_QUESTION = 4000
MAX_ARG = 200                                         # model ids, workload names, account ids and Regions are all far shorter
INT_BOUNDS = {"limit": (1, 50), "window_minutes": (1, 60)}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")   # control characters except tab and newline
_PROPS = {t["toolSpec"]["name"]: t["toolSpec"]["inputSchema"]["json"]["properties"] for t in TOOL_SPECS}


def clean_question(question) -> str:
    """The user's question as plain text: control characters removed, trimmed, at most MAX_QUESTION characters."""
    return _CONTROL.sub(" ", str(question or "")).strip()[:MAX_QUESTION]


def bounded_args(name: str, args) -> dict:
    """Only the arguments the tool's schema declares: integers clamped to INT_BOUNDS, strings cleaned and cut to MAX_ARG,
    enum values outside the enum dropped. Anything else the model sends is ignored."""
    props, out = _PROPS.get(name, {}), {}
    for key, value in (args or {}).items() if isinstance(args, dict) else ():
        spec = props.get(key)
        if spec is None or value is None:
            continue
        if spec.get("type") == "integer":
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
            lo, hi = INT_BOUNDS.get(key, (1, 100))
            value = min(max(value, lo), hi)
        else:
            value = _CONTROL.sub(" ", str(value)).strip()[:MAX_ARG]
            if not value or ("enum" in spec and value not in spec["enum"]):
                continue
        out[key] = value
    return out


def _run_tool(tb: ToolBox, name: str, args: dict) -> str:
    if name not in ALLOWED:
        return json.dumps({"error": f"unknown tool {name}"})
    try:
        out = getattr(tb, name)(**bounded_args(name, args))
    except Exception as e:  # noqa: BLE001 - report to the model, do not crash the conversation
        out = {"error": f"{type(e).__name__}: {e}"[:300]}
    return json.dumps(out, default=str)[:12000]


def ask(tb: ToolBox, bedrock: Any, model_id: str, question: str, max_turns: int = 6) -> dict:
    question = clean_question(question)
    if not question:
        return {"answer": "Please ask a question, for example 'why did latency spike an hour ago?'.", "tools_used": []}
    messages = [{"role": "user", "content": [{"text": question}]}]
    used: list[str] = []
    for _ in range(max_turns):
        r = bedrock.converse(modelId=model_id, system=[{"text": SYSTEM}], messages=messages, toolConfig={"tools": TOOL_SPECS},
                             inferenceConfig={"maxTokens": 1500, "temperature": 0.2})
        msg = r["output"]["message"]
        messages.append(msg)
        calls = [c["toolUse"] for c in msg["content"] if "toolUse" in c]
        if r.get("stopReason") != "tool_use" or not calls:
            return {"answer": "".join(c.get("text", "") for c in msg["content"]).strip(), "tools_used": used}
        results = []
        for c in calls:
            used.append(c["name"])
            results.append({"toolResult": {"toolUseId": c["toolUseId"], "content": [{"text": _run_tool(tb, c["name"], c.get("input"))}]}})
        messages.append({"role": "user", "content": results})
    return {"answer": "I could not finish within the tool-call limit; try a narrower question.", "tools_used": used}
