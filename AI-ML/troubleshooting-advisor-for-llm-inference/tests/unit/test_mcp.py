# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""MCP toolbox, ask_tal agent loop, server wiring and CLI helpers, against moto-backed AWS."""
import asyncio
import json

import pytest

from tal_advisor import cli, notify
from tal_advisor.handlers.incident_handler import process
from tal_advisor.mcp_server import agent
from tal_advisor.mcp_server.server import create_server
from tal_advisor.mcp_server.toolbox import ToolBox
from tests.unit.test_handler import FakeAdapter, alarm_event, env  # noqa: F401  (env fixture)

MODEL = "model-x"


def _data(r):
    """call_tool returns content blocks (newer mcp) or (content, structured) (older): normalise to a dict."""
    if isinstance(r, tuple):
        r = r[1] if isinstance(r[1], dict) else r[0]
    if isinstance(r, dict):
        return r.get("result", r)
    return json.loads(r[0].text)


@pytest.fixture
def tb(env):  # noqa: F811
    d, state, clock, sent, ddb = env
    import boto3

    class CW:  # alarms only
        def describe_alarms(self, **kw):
            return {"MetricAlarms": [{"AlarmName": "p-model-x-throttles", "StateValue": "ALARM"}]}

    class SQ:
        def get_paginator(self, _):
            class P:
                def paginate(self, **k): return [{"Quotas": []}]
            return P()
    box = ToolBox(d.cfg, d.store, CW(), SQ(), d.ssm, d.sesv2, lambda m: FakeAdapter(m, state), now=d.now)
    return box, d, state, sent


def _open(d, state):
    state["cur"] = {"throttles": 30, "requests": 400}
    return process(alarm_event("a", "ALARM"), d)["incident_id"]


def test_status_lists_alarms_and_open_incidents(tb):
    box, d, state, _ = tb
    iid = _open(d, state)
    st = box.get_status()
    assert st["alarms_in_alarm"] == ["p-model-x-throttles"] and st["open_incidents"][0]["incident_id"] == iid
    assert st["registered_recipients"] == 1 and "investigation" in st["dashboards"]


def test_reports_and_plans(tb):
    box, d, state, _ = tb
    iid = _open(d, state)
    assert "SUGGESTED ACTIONS" in box.get_incident_report(iid)["content"]
    assert box.get_incident_report(iid, "recovery")["error"]
    assert box.get_incident_report(iid, "bogus")["error"]
    assert box.get_remediation_plan(iid)["plan"]["options"]
    assert box.get_remediation_plan(diagnosis_class="tpm_throttle")["plan"]["class"] == "TPM_THROTTLE"
    assert "error" in box.get_remediation_plan(diagnosis_class="nope") and "error" in box.get_remediation_plan()
    assert box.list_incidents(5, "OPEN")["incidents"][0]["incident_id"] == iid and "error" in box.list_incidents(5, "weird")


def test_diagnose_now_and_resend(tb):
    box, d, state, sent = tb
    state["cur"] = {"throttles": 30, "requests": 400}
    res = box.diagnose_now(MODEL)
    assert res["diagnosis"]["class"] == "RPM_THROTTLE" and "SUGGESTED ACTIONS" in res["report_text"]
    iid = _open(d, state)
    n = len(sent)
    assert box.send_report_email(iid)["sent"] == 1 and len(sent) == n + 1
    assert "error" in box.send_report_email("missing")
    # a failed recipient is reported to the tool caller masked, never in full
    notify.set_recipients(d.ssm, d.cfg.recipients_param, ["ops@example.com", "unverified@example.com"])
    d.sesv2.send_email = lambda **kw: (_ for _ in ()).throw(RuntimeError(f"not verified: {kw['Destination']['ToAddresses'][0]}")) \
        if kw["Destination"]["ToAddresses"][0] == "unverified@example.com" else sent.append(kw)
    box.sesv2 = d.sesv2
    out = box.send_report_email(iid)
    assert out["sent"] == 1 and "unverified@example.com" not in json.dumps(out) and "u***@example.com" in out["failed"]


class ScriptedBedrock:
    def __init__(self): self.calls = []
    def converse(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "t1", "name": "get_status", "input": {}}},
                {"toolUse": {"toolUseId": "t2", "name": "delete_everything", "input": {}}}]}}}
        return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [{"text": "One alarm is firing."}]}}}


def test_agent_runs_tools_and_refuses_unknown_ones(tb):
    box, d, state, _ = tb
    _open(d, state)
    br = ScriptedBedrock()
    out = agent.ask(box, br, "any-model", "what is happening?")
    assert out["answer"] == "One alarm is firing." and out["tools_used"] == ["get_status", "delete_everything"]
    results = br.calls[1]["messages"][-2]["content"]   # the list is shared, so the final answer was appended after the call
    assert "unknown tool" in results[1]["toolResult"]["content"][0]["text"]
    assert "p-model-x-throttles" in results[0]["toolResult"]["content"][0]["text"]
    assert {t["toolSpec"]["name"] for t in agent.TOOL_SPECS} == agent.ALLOWED
    assert "send_report_email" not in agent.ALLOWED


def test_agent_stops_at_turn_limit(tb):
    box, *_ = tb
    class Loop:
        def converse(self, **kw):
            return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [{"toolUse": {"toolUseId": "x", "name": "get_status", "input": {}}}]}}}
    assert "limit" in agent.ask(box, Loop(), "m", "q", max_turns=2)["answer"]


def test_server_exposes_expected_tools_and_calls_them(tb):
    box, d, state, _ = tb
    iid = _open(d, state)
    srv = create_server(lambda: box, bedrock_factory=ScriptedBedrock)
    names = {t.name for t in asyncio.run(srv.list_tools())}
    assert names == {"get_status", "list_incidents", "get_incident_report", "get_remediation_plan", "diagnose_now", "list_workloads", "send_report_email", "ask_tal"}
    assert "add_recipient" not in names                       # recipients are never changeable through MCP
    data = _data(asyncio.run(srv.call_tool("list_incidents", {"limit": 3})))
    assert data["incidents"][0]["incident_id"] == iid
    data = _data(asyncio.run(srv.call_tool("ask_tal", {"question": "status?"})))
    assert data["answer"] == "One alarm is firing."


def test_ask_can_be_disabled(tb, monkeypatch):
    box, *_ = tb
    monkeypatch.setenv("TAL_DISABLE_LLM", "1")
    srv = create_server(lambda: box)
    data = _data(asyncio.run(srv.call_tool("ask_tal", {"question": "x"})))
    assert "disabled" in data["error"]


def test_cli_recipient_management(env):  # noqa: F811
    d, *_ = env
    import boto3
    session = boto3.Session(region_name="us-east-1")
    out = cli.add_recipient(session, d.cfg, "new@example.com")
    assert "new@example.com" in out["recipients"] and "verification" in out["ses"]
    assert cli.add_recipient(session, d.cfg, "new@example.com")["recipients"].count("new@example.com") == 1
    assert "new@example.com" not in cli.remove_recipient(session, d.cfg, "new@example.com")["recipients"]
    with pytest.raises(SystemExit):
        cli.add_recipient(session, d.cfg, "not-an-email")


def test_the_question_is_cleaned_and_tool_arguments_are_bounded():
    assert agent.clean_question("  hi\x00\x1b[31m there\n ") == "hi  [31m there"
    assert agent.clean_question("x" * 5000) == "x" * agent.MAX_QUESTION
    assert agent.bounded_args("list_incidents", {"limit": 10_000, "status": "DELETED", "evil": 1}) == {"limit": 50}
    assert agent.bounded_args("diagnose_now", {"window_minutes": "-3", "model_id": "m" * 500}) == {"window_minutes": 1, "model_id": "m" * agent.MAX_ARG}
    assert agent.bounded_args("get_incident_report", {"incident_id": "i-1", "stage": "open"}) == {"incident_id": "i-1", "stage": "open"}
    assert agent.bounded_args("get_status", "not a dict") == {}


def test_an_empty_question_never_reaches_the_model(tb):
    box, *_ = tb
    br = ScriptedBedrock()
    out = agent.ask(box, br, "any-model", " \x00 \x07 ")
    assert "question" in out["answer"].lower() and out["tools_used"] == [] and br.calls == []


def test_unbounded_tool_arguments_from_the_model_are_clamped(tb):
    box, d, state, _ = tb
    _open(d, state)
    seen = {}
    real = box.list_incidents
    box.list_incidents = lambda **kw: (seen.update(kw), real(**kw))[1]

    class Greedy:
        def __init__(self): self.n = 0
        def converse(self, **kw):
            self.n += 1
            if self.n == 1:
                return {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [
                    {"toolUse": {"toolUseId": "g", "name": "list_incidents", "input": {"limit": 999999, "table": "other"}}}]}}}
            return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [{"text": "done"}]}}}
    assert agent.ask(box, Greedy(), "m", "list everything")["answer"] == "done"
    assert seen == {"limit": 50}
