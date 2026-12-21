# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deployment modes and settings, checked on the synthesized CloudFormation (no AWS calls)."""
import json
import os
import subprocess
import sys
import zipfile

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from tal_advisor_cdk.app_factory import build
from tal_advisor_cdk.settings import Settings, parse_bus_arn

# account ids built from digits so no real-looking account id appears in the source
SP, A2, A3, A4, A5 = ("9" * 12, "2" * 12, "3" * 12, "4" * 12, "5" * 12)

ENV = cdk.Environment(account="123456789012", region="us-east-1")
BUS = "arn:aws:events:us-east-1:123456789012:event-bus/p-hub"
BASE = {"prefix": "p", "notification_emails": "ops@example.com", "@aws-cdk/core:checkSecretUsage": True}


def synth(**ctx):
    app = cdk.App(context={**BASE, **ctx}, outdir=None)
    stacks = build(app, ENV)
    return stacks, {k: Template.from_stack(v) for k, v in stacks.items() if isinstance(v, cdk.Stack)}


def principals(t, kind):
    return [r["Properties"] for r in t.find_resources(kind).values()]


# ------------------------------------------------------------------ settings
def ctx_settings(**c): return Settings.from_context(cdk.App(context=c).node)


def test_defaults_are_hub_and_spoke_with_auto_discovery_and_no_model_list_needed():
    s = ctx_settings(**BASE)
    assert (s.deploy, s.auto_discover, s.models, s.has_hub, s.has_spoke) == ("both", True, [], True, True)


def test_auto_discovery_can_be_switched_off():
    assert ctx_settings(**BASE, auto_discover="false").auto_discover is False


@pytest.mark.parametrize("bad,msg", [({"deploy": "everything"}, "deploy must be"), ({"deploy": "spoke"}, "hub_bus_arn"), ({"deploy": "spoke", "hub_bus_arn": "nope"}, "not an EventBridge"),
                                     ({"spoke_accounts": "123"}, "12-digit"), ({"org_id": "bad"}, "o-xxxxxxxxxx"), ({"notification_emails": ""}, "who receives")])
def test_bad_settings_are_rejected_with_a_helpful_message(bad, msg):
    with pytest.raises(ValueError, match=msg):
        ctx_settings(**{**BASE, **bad})


def test_a_spoke_does_not_need_recipients():
    assert ctx_settings(prefix="p", deploy="spoke", hub_bus_arn=BUS).recipients == []


def test_bus_arn_parsing():
    assert parse_bus_arn(BUS) == ("123456789012", "us-east-1")


# ------------------------------------------------------------------ modes
def test_both_creates_hub_and_spoke_and_the_hub_owns_no_alarms():
    stacks, t = synth()
    assert set(t) == {"hub", "spoke"} and stacks["spoke"].dependencies == [stacks["hub"]]
    t["hub"].resource_count_is("AWS::CloudWatch::Alarm", 0)
    t["hub"].resource_count_is("AWS::Events::EventBus", 1)
    t["hub"].has_resource_properties("AWS::IAM::Role", {"RoleName": "p-handler-role"})
    t["spoke"].has_resource_properties("AWS::Lambda::Function", {"FunctionName": "p-reconciler", "Handler": "tal_advisor.spoke.handler.handler"})


def test_hub_only_has_no_spoke_and_listens_for_alarms_in_its_own_account():
    stacks, t = synth(deploy="hub")
    assert set(t) == {"hub"}
    rules = {r["Properties"].get("Name") for r in t["hub"].find_resources("AWS::Events::Rule").values()}
    assert {"p-alarm-events", "p-hub-alarm-events", "p-hub-inventory"} <= rules


def test_with_a_spoke_the_hub_does_not_double_deliver_local_alarms():
    _, t = synth()
    rules = {r["Properties"].get("Name") for r in t["hub"].find_resources("AWS::Events::Rule").values()}
    assert "p-alarm-events" not in rules and "p-hub-alarm-events" in rules


def role(t, name):
    return next(r["Properties"] for r in t.find_resources("AWS::IAM::Role").values() if r["Properties"].get("RoleName") == name)


def test_spoke_only_forwards_to_the_given_hub_and_trusts_only_that_hubs_handler():
    hub = f"arn:aws:events:eu-west-1:{SP}:event-bus/p-hub"
    _, t = synth(deploy="spoke", hub_bus_arn=hub, notification_emails="")
    assert set(t) == {"spoke"}
    trust = json.dumps(role(t["spoke"], "p-reader-us-east-1")["AssumeRolePolicyDocument"])
    assert f":iam::{SP}:root" in trust and f"{SP}:role/p-handler-role" in trust and f"{SP}:role/p-mcp-role" in trust and "ArnEquals" in trust
    rule = next(r["Properties"] for r in t["spoke"].find_resources("AWS::Events::Rule").values() if r["Properties"].get("Name") == "p-forward-alarms")
    assert rule["Targets"][0]["Arn"] == hub and rule["Targets"][0]["DeadLetterConfig"]
    env = principals(t["spoke"], "AWS::Lambda::Function")[0]["Environment"]["Variables"]
    assert env["HUB_BUS_ARN"] == hub


def test_extra_trusted_roles_can_be_added_for_operators():
    _, t = synth(deploy="spoke", hub_bus_arn=BUS, reader_trusted_roles="arn:aws:iam::123456789012:role/ops")
    assert "role/ops" in json.dumps(role(t["spoke"], "p-reader-us-east-1")["AssumeRolePolicyDocument"])


def test_the_reader_role_is_read_only_and_limited_to_its_region():
    _, t = synth(deploy="spoke", hub_bus_arn=BUS)
    pol = [st for p in principals(t["spoke"], "AWS::IAM::Policy") for st in p["PolicyDocument"]["Statement"] if "cloudwatch:GetMetricData" in st["Action"]]
    assert len(pol) == 1 and sorted(pol[0]["Action"]) == ["cloudwatch:GetMetricData", "cloudwatch:ListMetrics", "servicequotas:ListServiceQuotas"]
    assert pol[0]["Condition"] == {"StringEquals": {"aws:RequestedRegion": {"Ref": "AWS::Region"}}} or "aws:RequestedRegion" in json.dumps(pol[0]["Condition"])


def test_reconciler_can_only_write_alarms_with_the_deployments_prefix():
    _, t = synth()
    stmts = [st for p in principals(t["spoke"], "AWS::IAM::Policy") for st in p["PolicyDocument"]["Statement"]]
    write = next(st for st in stmts if "cloudwatch:PutMetricAlarm" in st["Action"])
    assert "alarm:p-*" in json.dumps(write["Resource"]) and "cloudwatch:DeleteAlarms" in write["Action"]
    assert not any("cloudwatch:DeleteAlarms" in st["Action"] and st["Resource"] == "*" for st in stmts)
    comp = next(st for st in stmts if st["Action"] == "cloudwatch:PutCompositeAlarm")      # CloudWatch cannot scope this one by name
    assert json.dumps(comp["Resource"]).count("alarm:*") == 1


def test_reconciler_is_scheduled_and_runs_once_at_deploy_time_and_cleans_up_on_delete():
    _, t = synth(discovery_minutes="30")
    t["spoke"].has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(30 minutes)"})
    t["spoke"].resource_count_is("AWS::CloudFormation::CustomResource", 1)


def test_models_and_switches_reach_the_reconciler():
    _, t = synth(model_ids="a,b", auto_discover="false", throttle_threshold="9", latency_alarm="false", guardrails="a|arn:g|1")
    env = principals(t["spoke"], "AWS::Lambda::Function")[0]["Environment"]["Variables"]
    assert json.loads(env["STATIC_MODELS"]) == ["a", "b"] and env["AUTO_DISCOVER"] == "false" and env["THROTTLE_THRESHOLD"] == "9.0" and env["LATENCY_ALARM"] == "false"
    assert json.loads(env["GUARDRAILS"]) == [["a", "arn:g", "1"]]


def test_custom_adapter_deployments_get_no_reconciler_but_keep_forwarding():
    _, t = synth(create_default_alarms="false", adapter_json='{"type":"namespace","namespace":"N","mapping":{"requests":["R","Sum"]}}')
    t["spoke"].resource_count_is("AWS::Lambda::Function", 0)
    assert any(r["Properties"].get("Name") == "p-forward-alarms" for r in t["spoke"].find_resources("AWS::Events::Rule").values())


def test_the_hub_publishes_what_spokes_need_and_what_the_runtime_reads():
    _, t = synth()
    out = t["hub"].to_json()["Outputs"]
    assert "HubBusArn" in out and "HubAccountId" in out
    cfg = [p["Properties"]["Value"] for p in t["hub"].find_resources("AWS::SSM::Parameter").values() if p["Properties"]["Name"] == "/p/config"][0]
    flat = json.dumps(cfg)
    assert "reader_role" in flat and "hub_bus_arn" in flat and "auto_discover" in flat


def test_hub_may_assume_only_reader_roles_of_this_deployment():
    _, t = synth()
    stmts = [st for p in principals(t["hub"], "AWS::IAM::Policy") for st in p["PolicyDocument"]["Statement"]]
    assume = next(st for st in stmts if st["Action"] == "sts:AssumeRole")
    assert "role/p-reader-*" in json.dumps(assume["Resource"])


# ------------------------------------------------------------------ who may send events to the hub
def test_named_accounts_and_organizations_are_allowed_on_the_bus():
    _, t = synth(deploy="hub", spoke_accounts=f"{A4},123456789012", org_id="o-abcdefghij")
    pol = principals(t["hub"], "AWS::Events::EventBusPolicy")
    assert len(pol) == 2                                                 # own account needs no policy
    org = next(p for p in pol if p["StatementId"] == "spokes-in-organization")["Statement"]
    assert org["Condition"] == {"StringEquals": {"aws:PrincipalOrgID": "o-abcdefghij"}} and org["Action"] == "events:PutEvents"
    acct = next(p for p in pol if p["StatementId"] == f"spoke-{A4}")["Statement"]
    assert acct["Principal"] == {"AWS": f"{A4}"} and acct["Action"] == "events:PutEvents"


def test_nobody_else_can_send_events_by_default():
    _, t = synth(deploy="hub")
    t["hub"].resource_count_is("AWS::Events::EventBusPolicy", 0)


# ------------------------------------------------------------------ standalone (packaged) spoke
def test_standalone_spoke_uses_no_cdk_assets_and_works_in_any_account_and_region():
    stacks, t = synth(deploy="spoke", standalone="true", hub_bus_arn=BUS)
    tpl = t["spoke"].to_json()
    assert set(tpl["Parameters"]) == {"CodeBucket", "CodeKey"} and "Rules" not in tpl
    fn = principals(t["spoke"], "AWS::Lambda::Function")[0]
    assert fn["Code"] == {"S3Bucket": {"Ref": "CodeBucket"}, "S3Key": {"Ref": "CodeKey"}}
    flat = json.dumps(tpl)
    assert "cdk-hnb659fds" not in flat and "AWS::Region" in flat and "123456789012:role" in flat
    assert principals(t["spoke"], "AWS::CloudFormation::CustomResource")[0]["CodeKey"] == {"Ref": "CodeKey"}


def test_standalone_zip_contains_exactly_what_the_spoke_imports(tmp_path):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
    import package_spoke
    z = tmp_path / "code.zip"
    package_spoke.build_zip(str(z))
    with zipfile.ZipFile(z) as f:
        assert sorted(f.namelist()) == sorted(package_spoke.CODE_FILES)
    # prove it: import the handler from the zip alone, with nothing else of this project on the path
    code = "import sys; sys.path.insert(0, sys.argv[1]); import tal_advisor.spoke.handler as h; print(h.__file__)"
    # Unit test only (not shipped): runs this Python interpreter on a fixed snippet against a temp file; argument list, no shell.
    r = subprocess.run([sys.executable, "-c", code, str(z)], capture_output=True, text=True, cwd=tmp_path)  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
    assert r.returncode == 0 and r.stdout.strip().startswith(str(z)), r.stderr


def test_the_install_script_is_valid_shell():
    here = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "install_spoke.sh")
    # Unit test only (not shipped): syntax-checks the repo's own install script with bash -n; fixed argument list, no shell.
    assert subprocess.run(["bash", "-n", here]).returncode == 0  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit


def test_handler_concurrency_is_unreserved_by_default_and_can_be_capped():
    def handler(t):
        return next(p for p in principals(t["hub"], "AWS::Lambda::Function") if p.get("FunctionName") == "p-handler")
    assert "ReservedConcurrentExecutions" not in handler(synth()[1])
    assert handler(synth(handler_concurrency="10")[1])["ReservedConcurrentExecutions"] == 10
    with pytest.raises(ValueError, match="handler_concurrency"):
        ctx_settings(**BASE, handler_concurrency="-1")
