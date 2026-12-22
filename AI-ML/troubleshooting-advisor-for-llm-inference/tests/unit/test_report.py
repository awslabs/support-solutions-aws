# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Report renderer tests: content, escaping and advisory wording."""
import re

from tal_advisor import links
from tal_advisor.report import render_incident, render_recovery
from tests.unit.test_core import run
from tal_advisor import classifier as C

INC = {"incident_id": "i1", "subject": "<script>alert(1)</script>", "opened_at": "2030-01-01T12:00:00+00:00",
       "recovered_at": "2030-01-01T12:20:00+00:00", "duration_s": 1200, "alarms": ["a-throttles"]}
LINKS = [("Dashboard", "https://example.com/?a=1&b=2"), ("Quotas", "https://example.com/q")]


def _res(over):
    return run(over).to_dict()


def test_incident_email_contains_findings_actions_and_is_escaped():
    r = _res({"throttles": 30, "server_errors": 0, "requests": 400})
    out = render_incident("open", INC, r, r["plan"], LINKS)
    assert out["subject"].startswith("[Troubleshooting Advisor for LLM Inference] Incident:")
    assert "<script>" not in out["html"] and "&lt;script&gt;" in out["html"]
    assert "Suggested actions" in out["html"] and "<pre" in out["html"] and "recommended first" in out["html"]
    assert "&amp;b=2" in out["html"]
    assert "Why the obvious fix may not work" in out["html"]
    assert "SUGGESTED ACTIONS" in out["text"] and "advisory" in out["text"].lower()


def test_wording_is_advisory_never_certifies():
    r = _res({"throttles": 30, "requests": 400})
    out = render_incident("open", INC, r, r["plan"], LINKS)
    body = (out["html"] + out["text"]).lower()
    assert "non-compliant" not in body and " compliant" not in body.replace("with your", "")


def test_recovery_email():
    opened = _res({"throttles": 30, "requests": 400})
    now = _res({})
    assert now["diagnosis"]["class"] == C.HEALTHY
    out = render_recovery(INC, opened, now, LINKS)
    assert "after 20m 0s" in out["subject"] and "RECOVERED" in out["html"]
    assert "read-only" in out["html"] and "State now" in out["html"]
    assert "<script>" not in out["html"]


def test_recovery_flags_not_fully_clean():
    opened = _res({"throttles": 30, "requests": 400})
    out = render_recovery(INC, opened, opened, LINKS)
    assert "not fully clean" in out["html"]


def test_link_builders_encode_console_grammar():
    u = links.insights("us-east-1", ["/aws/lambda/x"], "fields @timestamp\n| limit 5")
    assert "*2Faws*2Flambda*2Fx" in u and "*0A" in u and "*40timestamp" in u
    assert links.log_group("us-east-1", "/aws/lambda/x").endswith("$252Faws$252Flambda$252Fx")


def test_alarm_with_normal_window_is_not_reported_as_no_anomaly():
    from tal_advisor.remediation import plan_for
    r = _res({})
    out = render_incident("open", INC, r, plan_for("UNKNOWN").to_dict(), LINKS)
    assert "Alarm raised, but the latest window looks normal" in out["subject"] + out["html"]
    assert "No anomaly detected" not in out["html"] and "Gather more evidence" in out["html"]


def test_on_demand_diagnosis_of_a_healthy_system_is_not_framed_as_an_incident():
    r = _res({})
    out = render_incident("ondemand", INC, r, r["plan"], LINKS)
    assert out["text"].startswith("ON-DEMAND DIAGNOSIS: No anomaly detected")
    assert "Alarm raised" not in out["text"] + out["html"] and "Diagnosis:" in out["subject"]


def test_recovery_of_an_alarm_that_looked_normal_does_not_claim_an_incident_with_no_anomaly():
    healthy = _res({})
    out = render_recovery(INC, healthy, healthy, LINKS)
    assert "Alarm raised, but the latest window looks normal" in out["subject"]
    assert "No anomaly detected" not in out["text"] and "No anomaly detected" not in out["html"]
