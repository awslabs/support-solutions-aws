# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The planned calls of the checks are checked against the routes, query parameters and body fields of the API."""

import re
from pathlib import Path

import pytest

import verify_deployment as vd
from qs_verify import plan
from qs_verify.framework import REGISTRY

REPO = Path(__file__).resolve().parents[2]
HANDLER = REPO / "source/lambda/services/quotaIntelligenceAgent/src/lambda_handler.py"
CONSTRUCT = REPO / "source/resources/lib/quota-intelligence-agent.construct.ts"


def test_every_planned_call_exists_in_the_api_with_the_fields_it_sends():
    problems = []
    for spec in REGISTRY:
        problems += [f"{spec.group}/{spec.id}: {p}" for p in plan.mismatches(plan.planned_calls(spec))]
    assert problems == []


def test_no_check_builds_a_path_the_plan_cannot_read():
    dynamic = [(spec.id, call.method, call.path) for spec in REGISTRY for call in plan.planned_calls(spec)
               if plan.DYNAMIC in (call.method, call.path)]
    assert dynamic == []


def test_the_plan_names_the_routes_of_each_group():
    by_id = {spec.id: spec for spec in REGISTRY}
    keys = lambda check_id: {call.key() for call in plan.planned_calls(by_id[check_id])}  # noqa: E731
    assert ("PUT", "/accounts/{id}") in keys("register_and_verify")
    assert ("POST", "/accounts/{id}/verify") in keys("register_and_verify")
    assert ("DELETE", "/accounts/{id}") in keys("remove_revokes")
    assert ("POST", "/fleet/scan") in keys("scan_completed")
    assert ("GET", "/plugins") in keys("listing")
    assert ("GET", "/catalog") in keys("catalog_pipeline")
    assert ("DELETE", "/session/{id}") in keys("sessions")
    assert ("GET", "/pipeline/status") in keys("pipeline_run")


def test_a_route_that_does_not_exist_or_an_unknown_field_is_reported():
    calls = [plan.PlannedCall("GET", "/gone"), plan.PlannedCall("POST", "/query", body=frozenset({"message", "bogus"})),
             plan.PlannedCall("GET", "/pipeline/runs", query=frozenset({"page"}))]
    problems = plan.mismatches(calls)
    assert any("/gone is not a route" in p for p in problems)
    assert any("bogus" in p for p in problems)
    assert any("page" in p for p in problems)


def _handler_routes():
    source = HANDLER.read_text()
    return {(method, re.sub(r"\(\?P<\w+>\[\^/\]\+\)", "{id}", pattern).rstrip("$"))
            for method, pattern in re.findall(r"\('(\w+)', r'([^']+)'", source)}


@pytest.mark.skipif(not HANDLER.exists() or "/fleet/scan" not in HANDLER.read_text(), reason="the multi-account handler is not in this tree")
def test_the_route_table_equals_the_routes_of_the_lambda_handler():
    assert {key for key in plan.API if key[1] != "/health"} == _handler_routes()


def _gateway_routes():
    """(method, path) pairs from the route(...) declarations of the API construct."""
    source = CONSTRUCT.read_text()
    routes = set()
    parents = {"api.root": ""}
    for target, parent, part, methods in re.findall(r'const (\w+) = route\((\S+?), "([^"]+)"((?:, "[A-Z]+")*)\)', source):
        parents[target] = f"{parents[parent]}/{part}"
        routes |= {(m, parents[target]) for m in re.findall(r'"([A-Z]+)"', methods)}
    for parent, part, methods in re.findall(r'^\s+route\((\S+?), "([^"]+)"((?:, "[A-Z]+")*)\);?$', source, re.M):
        base = parents.get(parent)
        if base is None:
            continue
        routes |= {(m, f"{base}/{part}") for m in re.findall(r'"([A-Z]+)"', methods)}
    nested = re.findall(r'route\(route\((\S+?), "([^"]+)"\), "([^"]+)", "([A-Z]+)"\)', source)
    routes |= {(m, f"{parents[p]}/{a}/{b}") for p, a, b, m in nested}
    return routes


@pytest.mark.skipif(not CONSTRUCT.exists(), reason="the CDK construct is not in this tree")
def test_the_route_table_equals_the_routes_of_the_api_gateway_definition():
    gateway = {(m, re.sub(r"\{\w+\}", "{id}", p)) for m, p in _gateway_routes()}
    assert gateway == {key for key in plan.API if key[1] != "/health"}


def test_dry_run_prints_the_plan_without_aws_access(capsys, monkeypatch):
    monkeypatch.setattr(vd.boto3, "Session", lambda *a, **k: pytest.fail("a dry run must not create an AWS session"))
    assert vd.main(["--stack", "qs-fake-stack", "--region", "eu-west-1", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "qs-fake-stack-spoke-demo" in out
    assert "PUT    /accounts/{id}" in out
    assert "POST   /fleet/scan" in out
    assert "0 mismatches with the API" in out


def test_dry_run_needs_neither_stack_nor_region_and_honours_the_selection(capsys):
    assert vd.main(["--dry-run", "--only", "plugins", "--no-model-calls"]) == 0
    out = capsys.readouterr().out
    assert "plugins/listing" in out
    assert "multi_account" not in out


def test_dry_run_says_which_external_id_flow_it_will_use(capsys):
    vd.main(["--dry-run", "--only", "plugins"])
    assert "the hub generates one" in capsys.readouterr().out
    vd.main(["--dry-run", "--only", "plugins", "--spoke-external-id", "0123456789abcdef0123456789abcdef"])
    out = capsys.readouterr().out
    assert "registered with it" in out
    assert "0123456789abcdef0123456789abcdef" not in out


def test_dry_run_fails_when_a_check_calls_a_missing_route(capsys, monkeypatch):
    monkeypatch.setattr(plan, "API", {k: v for k, v in plan.API.items() if k != ("GET", "/plugins")})
    assert vd.main(["--dry-run", "--only", "listing"]) == 2
    assert "/plugins is not a route" in capsys.readouterr().err


# --- 48 checks and the organization flags -----------------------------------------------------------------------------------------


def test_dry_run_plans_48_checks_with_no_mismatch(capsys):
    assert vd.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "48 checks planned, 0 mismatches with the API." in out
    for group in ("model/", "organizations/", "workloads/", "scale/"):
        assert group in out


def test_dry_run_with_no_model_calls_leaves_out_the_probe_and_the_scoped_chat(capsys):
    assert vd.main(["--dry-run", "--no-model-calls"]) == 0
    out = capsys.readouterr().out
    assert "Skipped because of --no-model-calls" in out and "model_probe" in out.split("Skipped because of --no-model-calls:")[1]
    assert "chat_scoped" in out.split("Skipped because of --no-model-calls:")[1]


def test_the_two_effective_model_outputs_are_required_outputs():
    assert {"EffectiveModelId", "EffectiveProactiveModelId"} <= set(vd.REQUIRED_OUTPUTS)


def test_dry_run_reports_the_organization_round_trip_without_printing_the_external_id(capsys):
    assert vd.main(["--dry-run", "--only", "organizations"]) == 0
    assert "organization round trip skipped: needs --organization-id" in capsys.readouterr().out
    argv = ["--dry-run", "--only", "organizations", "--organization-id", "o-bbbbbbbbbb",
            "--org-reader-role-arn", "arn:aws:iam::444455556666:role/ServiceQuotaAgentOrgReaderRole", "--org-external-id", "0123456789abcdef0123"]
    assert vd.main(argv) == 0
    out = capsys.readouterr().out
    assert "will run for o-bbbbbbbbbb (skipped when it is already registered)" in out and "0123456789abcdef0123" not in out


def test_the_three_organization_flags_go_together(capsys):
    assert vd.main(["--stack", "s", "--region", "us-east-1", "--organization-id", "o-bbbbbbbbbb"]) == 2
    assert "go together" in capsys.readouterr().err


def test_skip_organizations_removes_the_group_from_the_plan(capsys):
    assert vd.main(["--dry-run", "--skip-organizations"]) == 0
    out = capsys.readouterr().out
    assert "organizations/" not in out and "skipped (--skip-organizations)" in out
    assert "43 checks planned" in out


def test_the_external_id_of_the_organization_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("QS_ORG_EXTERNAL_ID", "from-environment-0000")
    assert vd.build_parser().parse_args([]).org_external_id == "from-environment-0000"


def test_the_r2_wait_options_have_documented_defaults():
    args = vd.build_parser().parse_args([])
    assert (args.workload_wait, args.org_sync_wait, args.metrics_wait) == (180.0, 300.0, 300.0)
