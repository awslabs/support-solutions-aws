# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The model, organization, workload and scale checks judged against in-memory fakes of the API, IAM, Lambda and CloudWatch."""

import json
import os
import re
from pathlib import Path

import pytest

from qs_verify import bedrock_arns as arns
from qs_verify import checks_model as model
from qs_verify import checks_r2 as r2
from qs_verify import names, plan
from qs_verify.framework import REGISTRY, CheckFailed, CheckPending, CheckSkipped, select
from r2_fakes import FakeIam, FakeLambda, PathApi, Policy, bedrock_statements, reply
from test_checks import FakeAudit, make_ctx

REPO = Path(os.environ.get("QS_REPO_ROOT", Path(__file__).resolve().parents[2]))
BACKEND = REPO / "source/lambda/services/quotaAgent/src"

HUB = "111122223333"
REGION = "eu-west-1"
AGENT_ROLE = f"arn:aws:iam::{HUB}:role/qs-agent-role"
SCANNER_ROLE = f"arn:aws:iam::{HUB}:role/qs-scanner-role"
GLOBAL = "global.anthropic.claude-sonnet-4-6"
EU_HAIKU = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
BARE = "amazon.nova-pro-v1:0"


# --- names and the plan ---------------------------------------------------------------------------------------------------


def _handler_routes():
    source = (BACKEND / "lambda_handler.py").read_text()
    return {(method, re.sub(r"\(\?P<\w+>\[\^/\]\+\)", "{id}", pattern).rstrip("$"))
            for method, pattern in re.findall(r"\('(\w+)', r'([^']+)'", source)}


def test_names_match_backend():
    """Every route and audit action the checks name exists in the backend; the constants are the ones the documents name."""
    assert set(names.ADDED_ROUTES) <= _handler_routes()
    assert set(names.ADDED_ROUTES) <= set(plan.API)
    events = (BACKEND / "audit/events.py").read_text()
    constants = set(re.findall(r"^[A-Z_]+ = '([a-z_.]+)'$", events, re.M))
    assert set(names.ADDED_AUDIT_ACTIONS) <= constants
    assert (names.SELECT_ALL, names.SELECT_HUB) == ("*", "self")
    http = "\n".join((BACKEND / name).read_text() for name in ("api/http.py", "bodylimits.py") if (BACKEND / name).exists())   # the cap moved to its own module
    cap = re.search(r"^MAX_REQUEST_BODY_BYTES = ([\d_]+)$", http, re.M).group(1)
    assert int(cap.replace("_", "")) == names.MAX_REQUEST_BODY_BYTES
    assert f"'{names.ERROR_REQUEST_TOO_LARGE}'" in http
    assert (names.OUTPUT_EFFECTIVE_MODEL_ID, names.OUTPUT_EFFECTIVE_PROACTIVE_MODEL_ID) == ("EffectiveModelId", "EffectiveProactiveModelId")


def test_plan_fields_for_the_new_routes_come_from_the_shared_names():
    assert plan.API[("PUT", "/organizations/{id}")].body == frozenset(names.ORGANIZATION_BODY_FIELDS)
    assert plan.API[("POST", "/organizations/{id}/sync")].body == frozenset(names.ORGANIZATION_SYNC_FIELDS)
    assert plan.API[("POST", "/workloads")].body == frozenset(names.WORKLOAD_BODY_FIELDS)
    assert plan.API[("GET", "/accounts")].query == frozenset(names.ACCOUNTS_LIST_QUERY)
    assert "workload_id" in plan.API[("POST", "/fleet/scan")].body and "workload_id" in plan.API[("POST", "/query")].body
    assert "workload_id" not in plan.API[("POST", "/pipeline")].body


def test_error_codes_and_attempt_names_exist_in_the_backend_once_it_is_merged():
    orgs, workloads = BACKEND / "api/orgs.py", BACKEND / "api/workloads.py"
    if "not_implemented" in orgs.read_text() or "not_implemented" in workloads.read_text():
        pytest.skip("the organizations and workloads backends are not merged yet; the codes are checked as soon as they are")
    source = "\n".join(p.read_text() for p in BACKEND.rglob("*.py"))
    for code in (names.ERROR_ORGANIZATIONS_DISABLED, names.ERROR_REVISION_CONFLICT, names.ERROR_WORKLOAD_NOT_FOUND,
                 names.ERROR_SCAN_ALREADY_REQUESTED, names.ATTEMPT_ORGANIZATIONS_REGISTER, names.ATTEMPT_WORKLOADS_CREATE):
        assert code in source, code


def test_the_registry_holds_29_core_checks_and_19_in_the_model_organization_workload_and_scale_groups():
    groups = {}
    for spec in REGISTRY:
        groups.setdefault(spec.group, []).append(spec.id)
    assert len(REGISTRY) == 48
    assert {g: len(ids) for g, ids in groups.items() if g in {"model", "organizations", "workloads", "scale"}} == {
        "model": 4, "organizations": 5, "workloads": 7, "scale": 3}
    assert sum(len(ids) for g, ids in groups.items() if g not in {"model", "organizations", "workloads", "scale"}) == 29


def test_the_documented_ids_and_model_flags():
    by_id = {s.id: s for s in REGISTRY}
    for check_id in ("model_config", "model_iam", "model_probe", "model_metrics_visible", "organizations_authz",
                     "organizations_disabled_or_empty", "organizations_isolation", "spoke_allow_list_is_iam_enforced", "import_roundtrip",
                     "crud_and_audit", "viewer_read_only", "request_body_limits", "visibility", "scan_now_snapshot", "all_workload_snapshot", "chat_scoped",
                     "accounts_paging", "selection_beyond_25", "scan_truncation_visible"):
        assert check_id in by_id, check_id
    assert {i for i, s in by_id.items() if s.spends_model and s.group in {"model", "organizations", "workloads", "scale"}} == {"model_probe", "chat_scoped"}


def test_the_model_group_can_be_selected_and_the_organizations_group_skipped():
    assert [s.id for s in select(REGISTRY, ["model"])] == ["model_config", "model_iam", "model_probe", "model_metrics_visible"]
    assert not [s for s in select(REGISTRY, [], ["organizations"]) if s.group == "organizations"]


def test_the_plan_names_the_routes_each_new_check_uses():
    by_id = {s.id: s for s in REGISTRY}
    keys = lambda check_id: {c.key() for c in plan.planned_calls(by_id[check_id])}  # noqa: E731
    assert ("GET", "/model") in keys("model_config")
    assert ("PUT", "/organizations/{id}") in keys("organizations_authz")
    assert {("GET", "/organizations/{id}"), ("GET", "/organizations/{id}/ous"), ("GET", "/accounts/summary")} <= keys("organizations_isolation")
    assert {("POST", "/organizations/{id}/sync"), ("DELETE", "/organizations/{id}")} <= keys("import_roundtrip")
    assert {("POST", "/workloads"), ("PUT", "/workloads/{id}"), ("DELETE", "/workloads/{id}")} <= keys("crud_and_audit")
    assert ("GET", "/workloads/{id}/dashboard") in keys("scan_now_snapshot")
    scan = next(c for c in plan.planned_calls(by_id["scan_now_snapshot"]) if c.key() == ("POST", "/fleet/scan"))
    assert "workload_id" in scan.body
    chat = next(c for c in plan.planned_calls(by_id["chat_scoped"]) if c.key() == ("POST", "/query"))
    assert {"message", "workload_id"} <= chat.body
    assert not any(c.path == "/pipeline" and "workload_id" in c.body for s in REGISTRY for c in plan.planned_calls(s))


def test_no_two_checks_share_an_id():
    ids = [s.id for s in REGISTRY]
    assert len(ids) == len(set(ids)), "the check ids must be unique so that --only <id> is unambiguous"


# --- model: bedrock_arns ----------------------------------------------------------------------------------------------------


def test_profile_ids_are_told_from_model_ids_without_counting_dots():
    for model_id in (GLOBAL, "us.anthropic.claude-sonnet-4-6", EU_HAIKU, "apac.amazon.nova-pro-v1:0", "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"):
        assert arns.is_profile_id(model_id), model_id
    for model_id in (BARE, "anthropic.claude-3-5-sonnet-20241022-v2:0", "deepseek.v3.2", "openai.gpt-oss-120b-1:0", "qwen.qwen3-235b-a22b-2507-v1:0"):
        assert not arns.is_profile_id(model_id), model_id
    assert arns.base_model_id(GLOBAL) == "anthropic.claude-sonnet-4-6" and arns.base_model_id(BARE) == BARE


def test_partition_comes_from_the_role_arn():
    assert arns.partition_of(AGENT_ROLE) == "aws"
    assert arns.partition_of("arn:aws-cn:iam::111122223333:role/x") == "aws-cn"
    assert arns.partition_of("not an arn") == "aws"


def test_a_profile_id_is_simulated_in_both_forms_of_the_profile_arn_and_a_bare_id_is_not():
    cases = arns.positive_cases(GLOBAL, REGION, HUB)
    forms = {dict(c.context).get(arns.PROFILE_ARN_KEY) for c in cases if c.context}
    assert forms == {f"arn:aws:bedrock:{REGION}:{HUB}:inference-profile/{GLOBAL}", f"arn:aws:bedrock:{REGION}::inference-profile/{GLOBAL}"}
    assert any(c.resource == "arn:aws:bedrock:::foundation-model/anthropic.claude-sonnet-4-6" for c in cases)   # the Region-less form
    assert not [c for c in arns.positive_cases(BARE, REGION, HUB) if c.context]
    assert len(arns.positive_cases(BARE, REGION, HUB)) == 2


def test_the_negative_controls_never_name_a_configured_id():
    assert arns.foreign_id(BARE) != BARE
    assert arns.foreign_id("amazon.titan-embed-text-v2:0") == "cohere.embed-english-v3"
    for case in arns.negative_cases(GLOBAL, REGION, HUB, other_ids=(EU_HAIKU,)):
        assert case.expect == arns.IMPLICIT_DENY
    assert any(EU_HAIKU in c.resource for c in arns.negative_cases(GLOBAL, REGION, HUB, other_ids=(EU_HAIKU,)))


@pytest.mark.parametrize("model_id", [GLOBAL, EU_HAIKU, "us.anthropic.claude-sonnet-4-6", BARE])
def test_the_simulation_cases_hold_for_the_statements_the_stack_grants(model_id):
    policy = Policy(bedrock_statements(model_id, REGION, HUB))
    for case in arns.positive_cases(model_id, REGION, HUB) + arns.negative_cases(model_id, REGION, HUB):
        decision = policy.decide(case.resource, dict(case.context))
        assert decision == case.expect, case.name


def test_a_policy_without_the_condition_is_caught_by_the_routed_negative_control():
    broad = Policy([{"resources": ["arn:aws:bedrock:*::foundation-model/*", "arn:aws:bedrock:::foundation-model/*"]}])
    assert any(broad.decide(c.resource, dict(c.context)) != c.expect for c in arns.negative_cases(GLOBAL, REGION, HUB))


def test_a_policy_that_pins_the_account_form_fails_the_empty_form_case():
    statements = bedrock_statements(GLOBAL, REGION, HUB)
    statements[1]["condition_pattern"] = f"arn:aws:bedrock:{REGION}:{HUB}:inference-profile/{GLOBAL}"
    policy = Policy(statements)
    cases = arns.positive_cases(GLOBAL, REGION, HUB)
    decisions = {c.name: {a: policy.decide(c.resource, dict(c.context)) for a in arns.ACTIONS} for c in cases}
    assert arns.profile_form_verdict(cases, decisions) == "account"


def test_decision_problems_name_the_action_and_the_case():
    case = arns.Case("some case", "arn:aws:bedrock:eu-west-1::foundation-model/x", arns.ALLOWED)
    assert arns.decision_problems(case, {a: "allowed" for a in arns.ACTIONS}) == []
    problems = arns.decision_problems(case, {"bedrock:InvokeModel": "implicitDeny"})
    assert len(problems) == 2 and "bedrock:InvokeModel on some case: implicitDeny" in problems[0] and "not evaluated" in problems[1]


# --- model: the checks ------------------------------------------------------------------------------------------------------


def model_ctx(chat=GLOBAL, scan=None, *, agent_env=None, scanner_env=None, with_scanner=True, probes=None, parameter="", policies=None,
              cloudformation_denied=False, **settings):
    scan = scan or chat
    outputs = {"StateTableName": "state", "AuditTableName": "audit", "AgentFunctionName": "agent-fn", "EffectiveModelId": chat,
               "EffectiveProactiveModelId": scan}
    configs = {"agent-fn": {"Role": AGENT_ROLE, "Environment": {"Variables": {"MODEL_ID": chat, "PROACTIVE_MODEL_ID": scan, **(agent_env or {})}}}}
    if with_scanner:
        outputs["FleetScannerFunctionName"] = "scanner-fn"
        configs["scanner-fn"] = {"Role": SCANNER_ROLE, "Environment": {"Variables": {"MODEL_ID": chat, "PROACTIVE_MODEL_ID": scan, **(scanner_env or {})}}}
    ctx = make_ctx(PathApi(), outputs=outputs, region=REGION, hub_account_id=HUB, metrics_wait_s=0.0, **settings)
    ctx._clients["lambda"] = FakeLambda(configs, probes)
    policies = policies or {AGENT_ROLE: Policy(bedrock_statements(chat, REGION, HUB) + (bedrock_statements(scan, REGION, HUB) if scan != chat else [])),
                            SCANNER_ROLE: Policy(bedrock_statements(scan, REGION, HUB))}
    ctx._clients["iam"] = FakeIam(policies)

    class Cloudformation:
        def describe_stacks(self_inner, StackName):
            if cloudformation_denied:
                from botocore.exceptions import ClientError
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "DescribeStacks")
            return {"Stacks": [{"Parameters": [{"ParameterKey": "ProactiveModelId", "ParameterValue": parameter},
                                               {"ParameterKey": "AllowedSpokeAccountIds", "ParameterValue": ""}]}]}

    ctx._clients["cloudformation"] = Cloudformation()

    def get_model(role, match, body, params, cid):
        def entry(model_id):
            return {"status": "ok", "model_id": model_id, "kind": "profile", "routing": "global", "price_status": "set", "degraded": []}
        return reply(200, {"chat": entry(chat), "scan": {**entry(scan), "same_as_chat": scan == chat}})

    ctx.api.route("GET", "/model", get_model)
    return ctx


def test_model_config_passes_when_everything_agrees():
    ctx = model_ctx()
    assert GLOBAL in model.model_config(ctx)["detail"]
    assert ctx.state["model_ids"] == {"chat": GLOBAL, "scan": GLOBAL}


def test_model_config_accepts_a_distinct_scan_model():
    ctx = model_ctx(GLOBAL, EU_HAIKU, parameter=EU_HAIKU)
    model.model_config(ctx)
    assert ctx.state["model_ids"]["scan"] == EU_HAIKU


def test_model_config_says_when_the_scan_uses_the_chat_model_because_the_parameter_is_empty():
    assert "ProactiveModelId is empty" in model.model_config(model_ctx(parameter=""))["detail"]


def test_model_config_fails_when_a_function_environment_disagrees_with_the_output():
    with pytest.raises(CheckFailed, match=r"scanner MODEL_ID is 'amazon.nova-pro-v1:0'"):
        model.model_config(model_ctx(scanner_env={"MODEL_ID": BARE}))


def test_model_config_fails_when_the_proactive_id_is_empty():
    with pytest.raises(CheckFailed, match="PROACTIVE_MODEL_ID is empty"):
        model.model_config(model_ctx(agent_env={"PROACTIVE_MODEL_ID": ""}))


def test_model_config_fails_when_get_model_reports_another_id_or_an_invalid_configuration():
    ctx = model_ctx()
    ctx.api.route("GET", "/model", lambda *a: reply(200, {"chat": {"status": "ok", "model_id": BARE}, "scan": {"status": "ok", "model_id": GLOBAL, "same_as_chat": True}}))
    with pytest.raises(CheckFailed, match="GET /model chat model_id"):
        model.model_config(ctx)
    ctx.api.route("GET", "/model", lambda *a: reply(200, {"chat": {"status": "invalid", "reason": "not_configured", "message": "No model is configured."},
                                                          "scan": {"status": "invalid", "reason": "not_configured", "message": "x", "same_as_chat": True}}))
    with pytest.raises(CheckFailed, match="not_configured"):
        model.model_config(ctx)
    ctx.api.route("GET", "/model", lambda *a: reply(503, {"error": "x"}))
    with pytest.raises(CheckFailed, match="HTTP 503"):
        model.model_config(ctx)


def test_model_config_fails_when_same_as_chat_contradicts_the_ids():
    ctx = model_ctx(GLOBAL, EU_HAIKU, parameter=EU_HAIKU)
    ctx.api.route("GET", "/model", lambda *a: reply(200, {"chat": {"status": "ok", "model_id": GLOBAL},
                                                          "scan": {"status": "ok", "model_id": EU_HAIKU, "same_as_chat": True}}))
    with pytest.raises(CheckFailed, match="same_as_chat"):
        model.model_config(ctx)


def test_model_config_fails_when_an_empty_proactive_parameter_still_gives_a_different_scan_model():
    with pytest.raises(CheckFailed, match="ProactiveModelId is empty"):
        model.model_config(model_ctx(GLOBAL, EU_HAIKU, parameter=""))


def test_model_config_tolerates_a_stack_whose_parameters_cannot_be_read():
    assert model.model_config(model_ctx(GLOBAL, EU_HAIKU, cloudformation_denied=True))["ids"]["scan"] == EU_HAIKU


def test_model_config_needs_the_effective_outputs_of_an_r2_stack():
    ctx = model_ctx()
    del ctx.settings.outputs["EffectiveModelId"]
    with pytest.raises(CheckFailed, match="EffectiveModelId"):
        model.model_config(ctx)


@pytest.mark.parametrize("chat,scan", [(GLOBAL, None), (GLOBAL, EU_HAIKU), (BARE, None)])
def test_model_iam_passes_for_the_statements_the_stack_grants(chat, scan):
    ctx = model_ctx(chat, scan)
    result = model.model_iam(ctx)
    assert "implicitly denied" in result["detail"]
    if arns.is_profile_id(chat):
        assert "both" in result["detail"]


def test_model_iam_simulates_both_forms_of_the_profile_arn_through_context_entries():
    ctx = model_ctx()
    model.model_iam(ctx)
    forms = {e["ContextKeyValues"][0] for r in ctx._clients["iam"].requests for e in (r["context"] or [])}
    assert f"arn:aws:bedrock:{REGION}:{HUB}:inference-profile/{GLOBAL}" in forms
    assert f"arn:aws:bedrock:{REGION}::inference-profile/{GLOBAL}" in forms


def test_model_iam_fails_when_the_condition_only_matches_one_form_of_the_profile_arn():
    statements = bedrock_statements(GLOBAL, REGION, HUB)
    statements[1]["condition_pattern"] = f"arn:aws:bedrock:{REGION}:{HUB}:inference-profile/{GLOBAL}"
    ctx = model_ctx(policies={AGENT_ROLE: Policy(statements), SCANNER_ROLE: Policy(statements)})
    with pytest.raises(CheckFailed, match="empty account field"):
        model.model_iam(ctx)


def test_model_iam_fails_when_the_policy_is_too_broad():
    broad = Policy([{"resources": ["arn:aws:bedrock:*::foundation-model/*", "arn:aws:bedrock:*:*:inference-profile/*"]}])
    ctx = model_ctx(policies={AGENT_ROLE: broad, SCANNER_ROLE: broad})
    with pytest.raises(CheckFailed, match="expected implicitDeny"):
        model.model_iam(ctx)


def test_model_iam_fails_when_the_model_is_not_allowed_at_all():
    ctx = model_ctx(policies={AGENT_ROLE: Policy([]), SCANNER_ROLE: Policy([])})
    with pytest.raises(CheckFailed, match="expected allowed"):
        model.model_iam(ctx)


def test_the_scanner_role_must_not_hold_the_chat_model_when_the_models_differ():
    both = Policy(bedrock_statements(GLOBAL, REGION, HUB) + bedrock_statements(EU_HAIKU, REGION, HUB))
    ctx = model_ctx(GLOBAL, EU_HAIKU, policies={AGENT_ROLE: both, SCANNER_ROLE: both})
    with pytest.raises(CheckFailed, match=r"scanner role, scan model .*other configured"):
        model.model_iam(ctx)


def test_model_iam_without_a_scanner_output_checks_the_agent_only():
    ctx = model_ctx(with_scanner=False)
    model.model_iam(ctx)
    assert {r["role"] for r in ctx._clients["iam"].requests} == {AGENT_ROLE}


PROBE_OK = {"ok": True, "model_id": GLOBAL, "role": "chat", "region": REGION, "tool_call": True, "input_tokens": 60, "output_tokens": 20, "latency_ms": 2400, "degraded": []}


def test_model_probe_invokes_the_agent_for_chat_and_the_scanner_for_scan():
    ctx = model_ctx(probes={("agent-fn", "chat"): PROBE_OK, ("scanner-fn", "scan"): {**PROBE_OK, "role": "scan", "tool_call": True}})
    assert "tool call ok on chat and scan" in model.model_probe(ctx)["detail"]
    lam = ctx._clients["lambda"]
    assert [(i["function"], i["type"], i["event"]) for i in lam.invocations] == [
        ("agent-fn", "RequestResponse", {"multi_account_quota_agent_action": "model_probe", "model": "chat"}),
        ("scanner-fn", "RequestResponse", {"multi_account_quota_agent_action": "model_probe", "model": "scan"})]
    assert "model_probe" in ctx.state


def test_model_probe_prints_slow_for_chat_above_ten_seconds():
    ctx = model_ctx(probes={("agent-fn", "chat"): {**PROBE_OK, "latency_ms": 10_001}, ("scanner-fn", "scan"): {**PROBE_OK, "role": "scan"}})
    assert "slow for chat (over 10 s)" in model.model_probe(ctx)["detail"]
    ctx = model_ctx(probes={("agent-fn", "chat"): {**PROBE_OK, "latency_ms": 10_000}, ("scanner-fn", "scan"): {**PROBE_OK, "role": "scan"}})
    assert "slow for chat" not in model.model_probe(ctx)["detail"]


def test_model_probe_fails_with_the_cause_the_probe_reports():
    failure = {"ok": False, "reason": "access_denied", "bedrock_error_code": "AccessDeniedException", "message": "Amazon Bedrock refused the call", "model_id": GLOBAL}
    ctx = model_ctx(probes={("agent-fn", "chat"): failure})
    with pytest.raises(CheckFailed, match=r"access_denied \(AccessDeniedException\): Amazon Bedrock refused the call"):
        model.model_probe(ctx)


def test_model_probe_needs_a_tool_call_for_chat_but_not_for_scan():
    ctx = model_ctx(probes={("agent-fn", "chat"): {**PROBE_OK, "tool_call": False}, ("scanner-fn", "scan"): {**PROBE_OK, "role": "scan"}})
    with pytest.raises(CheckFailed, match="did not call its tool"):
        model.model_probe(ctx)
    ctx = model_ctx(probes={("agent-fn", "chat"): PROBE_OK, ("scanner-fn", "scan"): {**PROBE_OK, "role": "scan", "tool_call": False}})
    model.model_probe(ctx)


def test_model_probe_fails_on_a_function_error_and_on_the_wrong_model():
    ctx = model_ctx(probes={("agent-fn", "chat"): PROBE_OK})
    ctx._clients["lambda"].function_error = "Unhandled"
    with pytest.raises(CheckFailed, match="function error"):
        model.model_probe(ctx)
    ctx = model_ctx(probes={("agent-fn", "chat"): {**PROBE_OK, "model_id": BARE}})
    with pytest.raises(CheckFailed, match="expected"):
        model.model_probe(ctx)


class FakeCloudWatchMetrics:
    def __init__(self, listed):
        self.listed, self.asked = listed, []

    def get_paginator(self, name):
        outer = self

        class Pages:
            def paginate(self_inner, **kwargs):
                outer.asked.append(kwargs)
                return [{"Metrics": [{"MetricName": "InputTokenCount"}] if outer.listed else []}]
        return Pages()


def test_model_metrics_visible_passes_when_the_exact_id_is_listed():
    ctx = model_ctx()
    ctx._clients["cloudwatch"] = FakeCloudWatchMetrics(True)
    assert "is listed" in model.model_metrics_visible(ctx)["detail"]
    asked = ctx._clients["cloudwatch"].asked[0]
    assert asked["Namespace"] == "AWS/Bedrock" and asked["MetricName"] == "InputTokenCount"
    assert asked["Dimensions"] == [{"Name": "ModelId", "Value": GLOBAL}]


def test_model_metrics_visible_warns_and_does_not_fail_when_the_series_is_absent():
    ctx = model_ctx()
    ctx._clients["cloudwatch"] = FakeCloudWatchMetrics(False)
    result = model.model_metrics_visible(ctx)
    assert result["warning"] is True and result["detail"].startswith("WARNING")
    assert "MetricsModelId" in result["detail"]


def test_model_metrics_visible_retries_for_the_configured_wait():
    sleeps = []
    ctx = model_ctx()
    listed = iter([False, False, True])

    class Flaky:
        def get_paginator(self, name):
            class Pages:
                def paginate(self_inner, **kwargs):
                    return [{"Metrics": [{"x": 1}] if next(listed) else []}]
            return Pages()

    ctx._clients["cloudwatch"] = Flaky()
    ctx.settings.metrics_wait_s = 300.0
    import qs_verify.checks_model as module
    real_poll = module.poll
    module.poll = lambda fn, timeout, interval_s=0.5: real_poll(fn, timeout, interval_s, clock=lambda: len(sleeps) * 15.0, sleep=lambda s: sleeps.append(s))
    try:
        assert "is listed" in model.model_metrics_visible(ctx)["detail"]
    finally:
        module.poll = real_poll
    assert sleeps == [15, 15]


# --- organizations ------------------------------------------------------------------------------------------------------------


def r2_ctx(**settings):
    ctx = make_ctx(PathApi(), **settings)
    ctx.state["lambda_config"] = {"Environment": {"Variables": {}}}
    return ctx


def set_env(ctx, **variables):
    ctx.state["lambda_config"] = {"Environment": {"Variables": variables}}


def denied_audit(ctx, attempted, sub="sub-viewer_a"):
    ctx.audit.any_correlation["auth.denied"] = {"outcome": "denied", "actor_sub": sub, "details": {"attempted": attempted}}


def organization_routes(ctx, *, viewer_status=403, anonymous_status=401):
    def put(role, match, body, params, cid):
        if role is None:
            return reply(anonymous_status, {"message": "Unauthorized"})
        return reply(viewer_status if role != "approver" else 409, {"error": "forbidden" if role != "approver" else "organizations_disabled",
                                                                     "message": "x", "correlation_id": cid})
    ctx.api.route("PUT", r"/organizations/(?P<id>[^/]+)", put)


def test_organizations_authz_passes_for_a_refused_viewer_and_an_anonymous_caller():
    ctx = r2_ctx()
    organization_routes(ctx)
    denied_audit(ctx, "organizations.register")
    assert "403" in r2.organizations_authz(ctx)["detail"] and "401" in r2.organizations_authz(ctx)["detail"]
    assert [c[2] for c in ctx.api.seen("PUT")] == ["viewer_a", None, "viewer_a", None]


def test_organizations_authz_fails_when_a_viewer_is_not_refused_or_the_audit_names_another_attempt_or_anonymous_gets_403():
    ctx = r2_ctx()
    organization_routes(ctx, viewer_status=200)
    denied_audit(ctx, "organizations.register")
    with pytest.raises(CheckFailed, match="HTTP 200"):
        r2.organizations_authz(ctx)
    ctx = r2_ctx()
    organization_routes(ctx)
    denied_audit(ctx, "organizations.remove")
    with pytest.raises(CheckFailed, match="attempted='organizations.remove'"):
        r2.organizations_authz(ctx)
    ctx = r2_ctx()
    organization_routes(ctx, anonymous_status=403)
    denied_audit(ctx, "organizations.register")
    with pytest.raises(CheckFailed, match="HTTP 403"):
        r2.organizations_authz(ctx)


def test_organizations_disabled_when_the_allow_list_is_empty():
    ctx = r2_ctx()
    ctx.api.route("GET", "/organizations", lambda *a: reply(200, {"organizations": [], "limit": 10, "enabled": False}))
    ctx.api.route("PUT", r"/organizations/[^/]+", lambda role, m, b, p, cid: reply(409, {"error": "organizations_disabled", "message": "off", "correlation_id": cid}))
    assert "409 organizations_disabled" in r2.organizations_disabled_or_empty(ctx)["detail"]
    ctx.api.route("PUT", r"/organizations/[^/]+", lambda *a: reply(403, {"error": "organization_not_allowed"}))
    with pytest.raises(CheckFailed, match="HTTP 403"):
        r2.organizations_disabled_or_empty(ctx)
    ctx.api.route("PUT", r"/organizations/[^/]+", lambda *a: reply(409, {"error": "something_else"}))
    with pytest.raises(CheckFailed, match="something_else"):
        r2.organizations_disabled_or_empty(ctx)


def test_organizations_disabled_check_rejects_a_list_that_claims_to_be_enabled_while_the_allow_list_is_empty():
    ctx = r2_ctx()
    ctx.api.route("GET", "/organizations", lambda *a: reply(200, {"organizations": [{"org_id": "o-bbbbbbbbbb"}], "enabled": True}))
    with pytest.raises(CheckFailed, match="empty list with enabled=false"):
        r2.organizations_disabled_or_empty(ctx)


def test_organizations_enabled_when_the_allow_list_is_set_reads_the_list_and_never_writes():
    ctx = r2_ctx()
    set_env(ctx, ALLOWED_ORGANIZATION_IDS="o-bbbbbbbbbb,o-cccccccccc")
    ctx.api.route("GET", "/organizations", lambda *a: reply(200, {"organizations": [], "limit": 10, "enabled": True}))
    assert "2 listed id(s)" in r2.organizations_disabled_or_empty(ctx)["detail"]
    assert not ctx.api.seen("PUT")
    ctx.api.route("GET", "/organizations", lambda *a: reply(200, {"organizations": [], "limit": 10, "enabled": False}))
    with pytest.raises(CheckFailed, match="enabled is not true"):
        r2.organizations_disabled_or_empty(ctx)


ORG = {"org_id": "o-bbbbbbbbbb", "alias": "Acme Secret Org"}


def isolation_routes(ctx, *, listed=(ORG,), viewer_list=(), summary=None, leak_in_summary="", distinct_404=False, members_total=0):
    uniform = {"error": "organization_not_found", "message": "Organization not found"}

    def organizations(role, match, body, params, cid):
        return reply(200, {"organizations": list(listed if role == "approver" else viewer_list), "limit": 10, "enabled": True})

    def one(role, match, body, params, cid):
        if distinct_404 and match.group("id") == ORG["org_id"]:
            return reply(404, {"error": "organization_not_found", "message": "No such organization " + ORG["alias"], "correlation_id": cid})
        return reply(404, {**uniform, "correlation_id": cid})

    ctx.api.route("GET", "/organizations", organizations)
    ctx.api.route("GET", r"/organizations/(?P<id>[^/]+)", one)
    ctx.api.route("GET", r"/organizations/(?P<id>[^/]+)/ous", one)
    ctx.api.route("GET", "/accounts/summary", lambda *a: reply(200, summary or {"total": 1, "standalone": 1, "organizations": [], "note": leak_in_summary}))
    ctx.api.route("GET", "/accounts", lambda role, m, b, p, cid: reply(200, {"accounts": [], "total": members_total}))


def test_organizations_isolation_passes_when_a_viewer_learns_nothing():
    ctx = r2_ctx()
    isolation_routes(ctx)
    assert "uniform 404" in r2.organizations_isolation(ctx)["detail"]


def test_organizations_isolation_works_when_no_organization_is_registered():
    ctx = r2_ctx()
    isolation_routes(ctx, listed=())
    assert "0 registered" in r2.organizations_isolation(ctx)["detail"]


def test_organizations_isolation_fails_when_a_viewer_gets_organizations():
    ctx = r2_ctx()
    isolation_routes(ctx, viewer_list=(ORG,))
    with pytest.raises(CheckFailed, match="receives organizations"):
        r2.organizations_isolation(ctx)


def test_organizations_isolation_fails_when_a_registered_organization_is_answered_differently():
    ctx = r2_ctx()
    isolation_routes(ctx, distinct_404=True)
    with pytest.raises(CheckFailed, match="answered differently"):
        r2.organizations_isolation(ctx)


def test_organizations_isolation_fails_when_the_summary_carries_a_foreign_alias_or_id():
    ctx = r2_ctx()
    isolation_routes(ctx, leak_in_summary="member of Acme Secret Org")
    with pytest.raises(CheckFailed, match="Acme Secret Org"):
        r2.organizations_isolation(ctx)
    ctx = r2_ctx()
    isolation_routes(ctx, leak_in_summary="o-bbbbbbbbbb")
    with pytest.raises(CheckFailed, match="o-bbbbbbbbbb"):
        r2.organizations_isolation(ctx)


def test_organizations_isolation_allows_an_organization_the_viewer_has_a_member_of_but_not_an_empty_one():
    ctx = r2_ctx()
    isolation_routes(ctx, summary={"total": 3, "standalone": 1, "organizations": [{"org_id": "o-bbbbbbbbbb", "alias": "Acme Secret Org", "accounts": 2}]},
                     members_total=2)
    assert r2.organizations_isolation(ctx)["detail"]
    ctx = r2_ctx()
    isolation_routes(ctx, summary={"total": 1, "standalone": 1, "organizations": [{"org_id": "o-bbbbbbbbbb", "alias": "Acme", "accounts": 2}]},
                     members_total=0)
    with pytest.raises(CheckFailed, match="can use no member"):
        r2.organizations_isolation(ctx)


def iam_for_spoke(listed, role=AGENT_ROLE, leak=False):
    resources = [f"arn:aws:iam::{a}:role/MultiAccountQuotaAgentSpokeRole" for a in listed] + (["arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole"] if leak else [])
    return FakeIam({role: Policy([{"resources": resources}])})


def test_spoke_allow_list_is_skipped_when_empty_and_explains_the_registry_when_organizations_are_listed():
    ctx = r2_ctx()
    ctx.state["stack_parameters"] = {"AllowedSpokeAccountIds": "", "AllowedOrganizationIds": ""}
    with pytest.raises(CheckSkipped, match="any account"):
        r2.spoke_allow_list_is_iam_enforced(ctx)
    ctx = r2_ctx()
    ctx.state["stack_parameters"] = {"AllowedSpokeAccountIds": "444455556666", "AllowedOrganizationIds": "o-bbbbbbbbbb"}
    result = r2.spoke_allow_list_is_iam_enforced(ctx)
    assert "not enforced by IAM: the registry enforces the list (docs/SECURITY_SCOPE.md)" in result["detail"]
    assert result["enforced_by"] == "registry"


def test_spoke_allow_list_is_iam_enforced_when_no_organization_is_listed():
    ctx = r2_ctx()
    ctx.state["stack_parameters"] = {"AllowedSpokeAccountIds": "444455556666,777788889999", "AllowedOrganizationIds": ""}
    ctx._clients["iam"] = iam_for_spoke(["444455556666", "777788889999"])
    ctx.state["lambda_config"]["Role"] = AGENT_ROLE
    assert r2.spoke_allow_list_is_iam_enforced(ctx)["enforced_by"] == "iam"
    request = ctx._clients["iam"].requests
    assert request[0]["actions"] == ["sts:AssumeRole"] and request[0]["resources"] == [f"arn:aws:iam::444455556666:role/MultiAccountQuotaAgentSpokeRole"]
    assert "999999999999" in request[1]["resources"][0]


def test_spoke_allow_list_checks_the_scanner_role_too():
    ctx = r2_ctx()
    ctx.state["stack_parameters"] = {"AllowedSpokeAccountIds": "444455556666", "AllowedOrganizationIds": ""}
    ctx.settings.outputs["FleetScannerFunctionName"] = "scanner-fn"
    ctx._clients["lambda"] = FakeLambda({"scanner-fn": {"Role": SCANNER_ROLE}})
    ctx._clients["iam"] = FakeIam({AGENT_ROLE: Policy([{"resources": ["arn:aws:iam::444455556666:role/MultiAccountQuotaAgentSpokeRole"]}]),
                                   SCANNER_ROLE: Policy([{"resources": ["arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole"]}])})
    ctx.state["lambda_config"]["Role"] = AGENT_ROLE
    with pytest.raises(CheckFailed, match="scanner role: sts:AssumeRole on an unlisted account is allowed"):
        r2.spoke_allow_list_is_iam_enforced(ctx)


def test_spoke_allow_list_fails_when_iam_allows_an_unlisted_account():
    ctx = r2_ctx()
    ctx.state["stack_parameters"] = {"AllowedSpokeAccountIds": "444455556666", "AllowedOrganizationIds": ""}
    ctx._clients["iam"] = iam_for_spoke(["444455556666"], leak=True)
    ctx.state["lambda_config"]["Role"] = AGENT_ROLE
    with pytest.raises(CheckFailed, match="unlisted account is allowed, expected implicitDeny"):
        r2.spoke_allow_list_is_iam_enforced(ctx)


def test_the_unlisted_id_for_the_negative_control_skips_listed_ids():
    assert r2.unlisted_account_id(["999999999999", "888888888888"]) == "777777777777"


class OrgBackend:
    """An organization that can be registered, dry-run synced, imported and deleted."""

    def __init__(self, ctx, *, verify_ok=True, members=7, wrong_count=False, ends_dry=False, registered=False):
        self.created, self.deleted, self.imported_flag, self.sync_n, self.sync = False, 0, False, 0, {}
        self.registered = registered    # the organization was registered before the check ran
        self.members, self.verify_ok, self.wrong_count, self.ends_dry = members, verify_ok, wrong_count, ends_dry
        ctx.api.route("PUT", r"/organizations/(?P<id>[^/]+)", self.put)
        ctx.api.route("POST", r"/organizations/(?P<id>[^/]+)/sync", self.start_sync)
        ctx.api.route("GET", r"/organizations/(?P<id>[^/]+)", self.get)
        ctx.api.route("DELETE", r"/organizations/(?P<id>[^/]+)", self.delete)
        ctx.api.route("GET", "/accounts", self.accounts)

    def put(self, role, match, body, params, cid):
        self.created, self.put_body = True, body
        return reply(200, {"organization": {"org_id": match.group("id")}, "created": True, "external_id": "x",
                           "verify": {"ok": self.verify_ok, "error": "The organization reader role could not be assumed."}})

    def start_sync(self, role, match, body, params, cid):
        self.sync_n += 1
        self.imported_flag = bool((body or {}).get("import"))
        dry = self.ends_dry or not self.imported_flag
        self.sync = {"status": "ok", "sync_id": f"sync-{self.sync_n}", "finished_at": f"t{self.sync_n}", "dry_run": dry}
        return reply(202, {"sync_id": self.sync["sync_id"], "status": "queued"})

    def get(self, role, match, body, params, cid):
        if not (self.registered or self.created):
            return reply(404, {"error": "organization_not_found", "message": "Organization not found"})
        imported = 0 if self.sync.get("dry_run", True) else self.members
        return reply(200, {"organization": {"org_id": match.group("id"), "sync": self.sync, "counts": {"imported": imported + (1 if self.wrong_count else 0)}}})

    def accounts(self, role, match, body, params, cid):
        return reply(200, {"accounts": [], "total": 0 if self.sync.get("dry_run", True) else self.members})

    def delete(self, role, match, body, params, cid):
        self.deleted += 1
        return reply(200, {"org_id": match.group("id"), "removed": True})


def org_flags(ctx):
    ctx.settings.organization_id = "o-bbbbbbbbbb"
    ctx.settings.org_reader_role_arn = "arn:aws:iam::444455556666:role/MultiAccountQuotaAgentOrgReaderRole"
    ctx.settings.org_external_id = "0123456789abcdef0123"
    ctx.settings.org_sync_wait_s = 0.0


def test_import_roundtrip_is_skipped_without_the_three_flags():
    ctx = r2_ctx()
    OrgBackend(ctx)
    with pytest.raises(CheckSkipped, match="--organization-id"):
        r2.import_roundtrip(ctx)
    ctx.settings.organization_id = "o-bbbbbbbbbb"
    with pytest.raises(CheckSkipped):
        r2.import_roundtrip(ctx)
    assert not ctx.api.calls


def test_import_roundtrip_registers_counts_imports_and_removes_the_registration():
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx)
    result = r2.import_roundtrip(ctx)
    assert result["imported"] == 7 and backend.deleted == 1
    body = backend.put_body
    assert body["discovery_account_id"] == "444455556666" and body["external_id"] == "0123456789abcdef0123"
    assert body["include_ou_ids"] == ["*"] and body["default_regions"] == ["us-east-1"]
    assert [c[3] for c in ctx.api.seen("POST")] == [{"import": False}, {"import": True}]
    assert ctx.api.seen("DELETE")[0][4] == {"members": "disable"}


def test_import_roundtrip_removes_the_registration_even_when_it_fails():
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx, verify_ok=False)
    with pytest.raises(CheckFailed, match="could not be assumed"):
        r2.import_roundtrip(ctx)
    assert backend.deleted == 1
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx, wrong_count=True)
    with pytest.raises(CheckFailed, match="counts.imported is 8"):
        r2.import_roundtrip(ctx)
    assert backend.deleted == 1


def test_import_roundtrip_leaves_a_registered_organization_alone():
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx, registered=True)
    with pytest.raises(CheckSkipped, match="already registered"):
        r2.import_roundtrip(ctx)
    assert not backend.created and backend.deleted == 0
    assert [call[:2] for call in ctx.api.calls] == [("GET", "/organizations/o-bbbbbbbbbb")]


def test_import_roundtrip_fails_when_the_import_sync_stays_a_dry_run():
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx, ends_dry=True)
    with pytest.raises(CheckFailed, match="still a dry run"):
        r2.import_roundtrip(ctx)
    assert backend.deleted == 1


def test_import_roundtrip_gives_up_when_the_sync_never_finishes():
    ctx = r2_ctx()
    org_flags(ctx)
    backend = OrgBackend(ctx)
    ctx.api.route("GET", r"/organizations/(?P<id>[^/]+)", lambda *a: reply(200, {"organization": {"sync": {"status": "running", "sync_id": "sync-1"}}})
                  if backend.created else reply(404, {"error": "organization_not_found"}))
    with pytest.raises(CheckFailed, match="did not finish within"):
        r2.import_roundtrip(ctx)
    assert backend.deleted == 1


# --- workloads ---------------------------------------------------------------------------------------------------------------


class WorkloadBackend:
    """A workload store with revisions, groups, snapshots and a scan that writes one."""

    def __init__(self, ctx, *, viewer_can_create=False, hide_leak=False, stale_ok=False, snapshot_counts=None, scan_status=202, writes_snapshot=True,
                 waf_blocks_above=None, cap=131_072):
        self.items, self.next, self.removed = {}, 0, []
        self.waf_blocks_above, self.cap = waf_blocks_above, cap
        self.viewer_can_create, self.hide_leak, self.stale_ok = viewer_can_create, hide_leak, stale_ok
        self.scan_status, self.writes_snapshot = scan_status, writes_snapshot
        self.snapshots, self.scans = {}, []
        self.counts = snapshot_counts or {"critical": 0, "warning": 1, "watch": 2, "inspected": 40, "trackable": 12, "measured": 10, "metric_queries": 10}
        ctx.api.route("POST", "/workloads", self.create)
        ctx.api.route("GET", "/workloads", self.listing)
        ctx.api.route("PUT", r"/workloads/(?P<id>[^/]+)", self.update)
        ctx.api.route("DELETE", r"/workloads/(?P<id>[^/]+)", self.delete)
        ctx.api.route("GET", r"/workloads/(?P<id>[^/]+)/dashboard", self.dashboard)
        ctx.api.route("POST", "/fleet/scan", self.scan)
        ctx.audit.any_correlation.update({
            "workloads.created": {"outcome": "success", "actor_sub": "sub-approver"}, "workloads.updated": {"outcome": "success", "actor_sub": "sub-approver"},
            "workloads.deleted": {"outcome": "success", "actor_sub": "sub-approver"},
            "auth.denied": {"outcome": "denied", "actor_sub": "sub-viewer_a", "details": {"attempted": "workloads.create"}}})

    def create(self, role, match, body, params, cid):
        size = len(json.dumps(body).encode("utf-8"))
        if self.waf_blocks_above is not None and size > self.waf_blocks_above:
            return reply(403, {"message": "Forbidden"})
        if size > self.cap:
            return reply(413, {"error": "request_too_large", "message": "The request body is larger than 128 KiB.", "max_bytes": self.cap, "correlation_id": cid})
        if role != "approver" and not self.viewer_can_create:
            return reply(403, {"error": "forbidden", "correlation_id": cid})
        self.next += 1
        wid = f"verify-{self.next:04x}"
        self.items[wid] = {**body, "workload_id": wid, "revision": 1}
        return reply(201, {"workload": dict(self.items[wid]), "warnings": [], "correlation_id": cid})

    def visible(self, role, item):
        return role == "approver" or not item.get("allowed_groups")

    def listing(self, role, match, body, params, cid):
        shown = [{"workload_id": "all", "virtual": True}] + [w for w in self.items.values() if self.visible(role, w) or self.hide_leak]
        return reply(200, {"workloads": shown})

    def update(self, role, match, body, params, cid):
        item = self.items[match.group("id")]
        if body["revision"] != item["revision"] and not self.stale_ok:
            return reply(409, {"error": "revision_conflict", "current_revision": item["revision"], "correlation_id": cid})
        item.update({k: v for k, v in body.items() if k != "revision"}, revision=item["revision"] + 1)
        return reply(200, {"workload": dict(item), "warnings": []})

    def delete(self, role, match, body, params, cid):
        self.items.pop(match.group("id"), None)
        self.removed.append(match.group("id"))
        return reply(200, {"workload_id": match.group("id"), "removed": True})

    def dashboard(self, role, match, body, params, cid):
        wid = match.group("id")
        item = self.items.get(wid)
        if wid != "all" and (item is None or not self.visible(role, item)):
            return reply(404, {"error": "workload_not_found", "message": "Workload not found", "correlation_id": cid})
        snapshot = self.snapshots.get(wid)
        return reply(200, {"workload": {"workload_id": wid}, "snapshot": snapshot, "trend": None})

    def scan(self, role, match, body, params, cid):
        if self.scan_status == 409:
            return reply(409, {"error": "scan_already_requested", "correlation_id": cid})
        wid = (body or {}).get("workload_id") or "all"
        self.scans.append(wid)
        if self.writes_snapshot:
            self.snapshots[wid] = {"scan_id": cid, "counts": dict(self.counts), "coverage": {"partial": False}, "health": "WARNING"}
        return reply(self.scan_status, {"status": "started", "mode": "async", "workload_id": wid, "correlation_id": cid})


def workload_ctx(**options):
    ctx = r2_ctx(workload_wait_s=0.0)
    return ctx, WorkloadBackend(ctx, **options)


def test_workload_crud_passes_and_leaves_nothing_behind():
    ctx, backend = workload_ctx()
    assert "stale update refused" in r2.crud_and_audit(ctx)["detail"]
    assert backend.items == {} and len(backend.removed) == 1 and ctx.cleanups == []


def test_workload_crud_fails_when_a_stale_revision_is_accepted_and_still_cleans_up():
    ctx, backend = workload_ctx(stale_ok=True)
    with pytest.raises(CheckFailed, match="HTTP 200"):
        r2.crud_and_audit(ctx)
    assert len(ctx.cleanups) == 1
    ctx.cleanups[0]()
    assert backend.items == {}


def test_workload_crud_fails_without_the_audit_events():
    ctx, backend = workload_ctx()
    del ctx.audit.any_correlation["workloads.updated"]
    with pytest.raises(CheckFailed, match="no workloads.updated"):
        r2.crud_and_audit(ctx)


def test_a_viewer_cannot_create_a_workload_and_the_refusal_is_audited():
    ctx, backend = workload_ctx()
    assert "workloads.create" in r2.viewer_read_only(ctx)["detail"]
    assert backend.items == {}
    ctx, backend = workload_ctx(viewer_can_create=True)
    with pytest.raises(CheckFailed, match="HTTP 201"):
        r2.viewer_read_only(ctx)
    ctx, backend = workload_ctx()
    ctx.audit.any_correlation["auth.denied"]["details"]["attempted"] = "workloads.update"
    with pytest.raises(CheckFailed, match="attempted='workloads.update'"):
        r2.viewer_read_only(ctx)


def test_a_large_workload_is_created_and_a_body_above_the_cap_is_refused_with_413():
    ctx, backend = workload_ctx()
    result = r2.request_body_limits(ctx)
    assert "request_too_large" in result["detail"] and "413" in result["detail"]
    sent = [len(json.dumps(call[3]).encode("utf-8")) for call in ctx.api.seen("POST", "/workloads")]
    assert 8 * 1024 < sent[0] < 16 * 1024 and sent[1] > 131_072
    assert len(ctx.cleanups) == 1
    ctx.cleanups[0]()
    assert backend.items == {}


def test_the_large_workload_body_is_valid_for_the_backend_limits():
    body = r2.large_workload_body("abc12345")
    assert len(body["accounts"]) <= 200 and len(body["services"]) <= 60 and len(body["description"]) <= 300
    assert len(set(body["accounts"])) == len(body["accounts"]) and all(len(s) <= 80 for s in body["accounts"])
    assert set(body) <= set(names.WORKLOAD_BODY_FIELDS)


def test_a_web_acl_that_blocks_bodies_above_8_kib_fails_the_body_check_with_the_cause():
    ctx, backend = workload_ctx(waf_blocks_above=8 * 1024)
    with pytest.raises(CheckFailed, match="web ACL blocks bodies above 8192 bytes"):
        r2.request_body_limits(ctx)
    assert backend.items == {}


def test_a_missing_body_cap_fails_the_body_check():
    ctx, backend = workload_ctx(cap=10**9)
    with pytest.raises(CheckFailed, match="HTTP 201"):
        r2.request_body_limits(ctx)
    assert len(ctx.cleanups) == 2          # the huge body was created too: both are removed by the cleanups
    for cleanup in ctx.cleanups:
        cleanup()
    assert backend.items == {}


def test_workload_visibility_hidden_equals_unknown_and_everything_is_removed():
    ctx, backend = workload_ctx()
    assert "identical 404" in r2.workload_visibility(ctx)["detail"]
    assert len(ctx.cleanups) == 2
    for cleanup in reversed(ctx.cleanups):
        cleanup()
    assert backend.items == {}
    assert {c[3]["name"] for c in ctx.api.seen("POST", "/workloads")} == {"verify-abc12345-open", "verify-abc12345-hidden"}
    assert any(c[3]["allowed_groups"] == ["qs-verify-nobody-abc12345"] for c in ctx.api.seen("POST", "/workloads"))


def test_workload_visibility_fails_when_a_viewer_lists_the_hidden_workload():
    ctx, backend = workload_ctx(hide_leak=True)
    with pytest.raises(CheckFailed, match="lists the hidden workload"):
        r2.workload_visibility(ctx)


def test_workload_visibility_fails_when_a_hidden_workload_is_answered_differently_from_an_unknown_id():
    ctx, backend = workload_ctx()
    original = backend.dashboard

    def distinct(role, match, body, params, cid):
        response = original(role, match, body, params, cid)
        if response.status == 404 and match.group("id") != "nope-0000":
            return reply(404, {"error": "workload_not_found", "message": "Workload exists but you may not see it", "correlation_id": cid})
        return response

    ctx.api.route("GET", r"/workloads/(?P<id>[^/]+)/dashboard", distinct)
    with pytest.raises(CheckFailed, match="answered differently"):
        r2.workload_visibility(ctx)


def test_scan_now_writes_a_snapshot_with_the_seven_counts():
    ctx, backend = workload_ctx()
    result = r2.scan_now_snapshot(ctx)
    assert result["counts"]["measured"] == 10 and len(backend.scans) == 1 and backend.scans[0].startswith("verify-")
    assert ctx.api.seen("POST", "/fleet/scan")[0][3] == {"workload_id": backend.scans[0]}


def test_scan_now_fails_when_the_dashboard_never_shows_the_scan_or_a_count_is_missing_or_measured_exceeds_inspected():
    ctx, backend = workload_ctx(writes_snapshot=False)
    with pytest.raises(CheckFailed, match="shows no snapshot of scan"):
        r2.scan_now_snapshot(ctx)
    broken = {"critical": 0, "warning": 0, "watch": 0, "inspected": 5, "trackable": 1, "measured": 1}
    ctx, backend = workload_ctx(snapshot_counts=broken)
    with pytest.raises(CheckFailed, match="metric_queries"):
        r2.scan_now_snapshot(ctx)
    ctx, backend = workload_ctx(snapshot_counts={**broken, "metric_queries": 1, "measured": 9})
    with pytest.raises(CheckFailed, match=r"measured \(9\) exceeds inspected \(5\)"):
        r2.scan_now_snapshot(ctx)


def test_scan_now_reports_the_request_lock():
    ctx, backend = workload_ctx(scan_status=409)
    with pytest.raises(CheckFailed, match="scan_already_requested"):
        r2.scan_now_snapshot(ctx)


def test_the_all_workload_has_a_snapshot_after_a_full_scan_and_the_scan_is_started_once():
    ctx, backend = workload_ctx()
    assert "survives a reload" in r2.all_workload_snapshot(ctx)["detail"]
    assert backend.scans == ["all"]
    r2.all_workload_snapshot(ctx)
    assert backend.scans == ["all"], "a scan started less than 100 s ago is reused, not repeated"


def test_the_all_workload_check_falls_back_to_any_snapshot_when_another_caller_holds_the_request_lock():
    ctx, backend = workload_ctx(scan_status=409)
    backend.snapshots["all"] = {"scan_id": "older", "counts": {}}
    assert r2.all_workload_snapshot(ctx)["scan_id"] == "older"
    ctx, backend = workload_ctx(scan_status=409)
    with pytest.raises(CheckFailed, match="shows no snapshot"):
        r2.all_workload_snapshot(ctx)


def test_the_all_workload_check_fails_when_the_scan_never_writes_a_snapshot():
    ctx, backend = workload_ctx(writes_snapshot=False)
    with pytest.raises(CheckFailed, match="shows no snapshot of scan"):
        r2.all_workload_snapshot(ctx)


def test_chat_scoped_needs_the_workload_in_the_audit_record():
    ctx, backend = workload_ctx()
    ctx.api.route("POST", "/query", lambda role, m, b, p, cid: reply(200, {"response": "ok", "correlation_id": cid}))
    ctx.audit.any_correlation["chat.query"] = {"outcome": "success", "actor_sub": "sub-approver"}
    with pytest.raises(CheckFailed, match="details.workload_id is None"):
        r2.chat_scoped(ctx)

    def query(role, match, body, params, cid):
        ctx.audit.any_correlation["chat.query"] = {"outcome": "success", "actor_sub": "sub-approver", "details": {"workload_id": body["workload_id"]}}
        return reply(200, {"response": "ok", "correlation_id": cid})

    ctx.api.route("POST", "/query", query)
    assert "names the workload" in r2.chat_scoped(ctx)["detail"]
    assert ctx.api.seen("POST", "/query")[-1][3]["workload_id"].startswith("verify-")
    assert len(ctx.cleanups) == 2


# --- scale ---------------------------------------------------------------------------------------------------------------------


def accounts_routes(ctx, total=3, repeat=False, no_token=False):
    ids = ["self", "111122223333", "444455556666"][:max(total, 1)]

    def accounts(role, match, body, params, cid):
        if params.get("next_token"):
            return reply(200, {"accounts": [{"account_id": ids[0] if repeat else ids[1]}], "total": total})
        return reply(200, {"accounts": [{"account_id": ids[0]}], "total": total, **({} if no_token or total < 2 else {"next_token": "abc"})})  # nosec B105 - dummy paging cursor in a test

    ctx.api.route("GET", "/accounts", accounts)


def test_accounts_paging_needs_a_total_a_token_and_a_different_second_page():
    ctx = r2_ctx()
    accounts_routes(ctx)
    assert "distinct" in r2.accounts_paging(ctx)["detail"]
    assert ctx.api.seen("GET", "/accounts")[0][4] == {"limit": "1"} and ctx.api.seen("GET", "/accounts")[1][4] == {"limit": "1", "next_token": "abc"}  # nosec B105 - dummy paging cursor in a test
    accounts_routes(ctx, repeat=True)
    with pytest.raises(CheckFailed, match="repeats the first account"):
        r2.accounts_paging(ctx)
    accounts_routes(ctx, no_token=True)
    with pytest.raises(CheckFailed, match="no next_token"):
        r2.accounts_paging(ctx)
    accounts_routes(ctx, total=1)
    assert "fewer than two" in r2.accounts_paging(ctx)["detail"]


def test_accounts_paging_fails_without_a_total():
    ctx = r2_ctx()
    ctx.api.route("GET", "/accounts", lambda *a: reply(200, {"accounts": [{"account_id": "self"}]}))
    with pytest.raises(CheckFailed, match="integer total"):
        r2.accounts_paging(ctx)


def test_a_selection_beyond_25_is_accepted_and_the_old_limit_is_not():
    ctx = r2_ctx()
    ctx.api.route("POST", "/pipeline", lambda role, m, body, p, cid: reply(200, {"status": "completed", "accounts": body["accounts"]}))
    assert "HTTP 200" in r2.selection_beyond_25(ctx)["detail"]
    assert ctx.api.seen("POST", "/pipeline")[0][3]["accounts"] == ["*"]
    ctx.api.route("POST", "/pipeline", lambda *a: reply(400, {"error": "invalid_request", "message": "accounts must have at most 25 entries"}))
    with pytest.raises(CheckFailed, match="old limit"):
        r2.selection_beyond_25(ctx)
    ctx.api.route("POST", "/pipeline", lambda *a: reply(500, {"error": "boom"}))
    with pytest.raises(CheckFailed, match="HTTP 500"):
        r2.selection_beyond_25(ctx)
    # any other 400 is wrong too: accounts=['*'] is a valid selector
    ctx.api.route("POST", "/pipeline", lambda *a: reply(400, {"error": "invalid_request", "message": "accounts is not valid"}))
    with pytest.raises(CheckFailed, match="HTTP 400"):
        r2.selection_beyond_25(ctx)


def test_a_cut_selection_is_reported_at_the_top_level_of_the_pipeline_answer():
    ctx = r2_ctx()
    cut = {"matched": 40, "used": 25, "truncated": True}
    ctx.api.route("POST", "/pipeline", lambda *a: reply(200, {"status": "completed", "selection": cut}))
    assert "matched 40 accounts and used 25" in r2.selection_beyond_25(ctx)["detail"]
    ctx.api.route("POST", "/pipeline", lambda *a: reply(200, {"status": "completed", "config": {"selection": cut}}))
    with pytest.raises(CheckFailed, match="top level"):
        r2.selection_beyond_25(ctx)
    ctx.api.route("POST", "/pipeline", lambda *a: reply(200, {"status": "completed", "selection": {"matched": 40}}))
    with pytest.raises(CheckFailed, match="lacks matched, used or truncated"):
        r2.selection_beyond_25(ctx)


def test_scan_truncation_is_visible_in_the_audit_record_of_the_scan():
    ctx, backend = workload_ctx()
    ctx.audit.any_correlation["fleet.scan_completed"] = {"outcome": "success", "details": {"truncated": False, "targets_skipped": 0, "next_cursor": ""}}
    assert "truncated=False" in r2.scan_truncation_visible(ctx)["detail"]
    ctx, backend = workload_ctx()
    ctx.audit.any_correlation["fleet.scan_completed"] = {"outcome": "success", "details": {"truncated": False}}
    with pytest.raises(CheckFailed, match="details.targets_skipped, details.next_cursor"):
        r2.scan_truncation_visible(ctx)


def test_scan_truncation_check_reuses_the_scan_of_the_fleet_check_and_waits_when_another_caller_started_one():
    ctx, backend = workload_ctx()
    ctx.audit.any_correlation["fleet.scan_completed"] = {"outcome": "success", "details": {"truncated": True, "targets_skipped": 4, "next_cursor": "x"}}
    r2.all_workload_snapshot(ctx)
    r2.scan_truncation_visible(ctx)
    assert backend.scans == ["all"]
    ctx, backend = workload_ctx(scan_status=409)
    with pytest.raises(CheckPending, match="rerun this check"):
        r2.scan_truncation_visible(ctx)


def test_the_fleet_check_records_its_scan_for_the_scale_checks():
    from qs_verify import checks_tier2 as t2
    ctx, backend = workload_ctx()
    ctx.audit.any_correlation["fleet.scan_requested"] = {"outcome": "success"}
    ctx.audit.any_correlation["fleet.scan_completed"] = {"outcome": "success", "details": {"new_findings": 0, "truncated": False, "targets_skipped": 0, "next_cursor": ""}}
    t2.fleet_scan(ctx)
    assert ctx.state["full_scan"]["correlation_id"]
    r2.scan_truncation_visible(ctx)
    assert len(ctx.api.seen("POST", "/fleet/scan")) == 1
