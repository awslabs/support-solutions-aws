# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Model checks: the configured model ids agree everywhere, IAM follows them, a real tool-using call works, metrics are visible.

The model is a free-text stack parameter, so these checks read what the stack really uses (stack outputs, Lambda
environments, ``GET /model``) and prove that IAM and Amazon Bedrock accept it. ``model_probe`` is the only check of this module that
calls the model: a probe used about 1,250 input and 70 output tokens with the default model (measured on 2026-10-13).
"""

import json
import time
from typing import Any, Dict, List, Optional

from botocore.exceptions import ClientError

from . import bedrock_arns as arns
from .context import Ctx
from .framework import CheckFailed, check, poll
from .names import (MODEL_PROBE_ACTION, MODEL_PROBE_SLOW_MS, OUTPUT_EFFECTIVE_MODEL_ID, OUTPUT_EFFECTIVE_PROACTIVE_MODEL_ID)

SCANNER_OUTPUT = "FleetScannerFunctionName"


def effective_ids(ctx: Ctx) -> Dict[str, str]:
    """The chat and scan model ids the stack reports. A stack without the two outputs is older than version 1.1.0: that is a failure."""
    outputs = ctx.settings.outputs
    missing = [k for k in (OUTPUT_EFFECTIVE_MODEL_ID, OUTPUT_EFFECTIVE_PROACTIVE_MODEL_ID) if not outputs.get(k)]
    if missing:
        raise CheckFailed("the stack has no output " + ", ".join(missing) + "; deploy the current template")
    return {"chat": outputs[OUTPUT_EFFECTIVE_MODEL_ID], "scan": outputs[OUTPUT_EFFECTIVE_PROACTIVE_MODEL_ID]}


def function_config(ctx: Ctx, output_key: str) -> Optional[Dict[str, Any]]:
    """The Lambda configuration of the function named by a stack output, cached; None when the stack has no such output."""
    cache = ctx.state.setdefault("function_configs", {})
    if output_key not in cache:
        name = ctx.settings.outputs.get(output_key)
        cache[output_key] = ctx.client("lambda").get_function_configuration(FunctionName=name) if name else None
    return cache[output_key]


def environment_of(config: Optional[Dict[str, Any]]) -> Dict[str, str]:
    return (config or {}).get("Environment", {}).get("Variables", {})


def stack_parameter(ctx: Ctx, key: str) -> Optional[str]:
    """A parameter value of the hub stack, or None when it cannot be read (permission) or the stack has no such parameter."""
    try:
        described = ctx.client("cloudformation").describe_stacks(StackName=ctx.settings.stack)["Stacks"][0]
    except ClientError:
        return None
    return next((p.get("ParameterValue", "") for p in described.get("Parameters", []) if p["ParameterKey"] == key), None)


def model_config_problems(ids: Dict[str, str], environments: Dict[str, Dict[str, str]], body: Any,
                          proactive_parameter: Optional[str]) -> List[str]:
    """What disagrees between the outputs, the function environments, ``GET /model`` and the stack parameter."""
    problems = []
    for name, env in environments.items():
        if env.get("MODEL_ID") != ids["chat"]:
            problems.append(f"{name} MODEL_ID is {env.get('MODEL_ID')!r}, the stack output says {ids['chat']!r}")
        if not env.get("PROACTIVE_MODEL_ID"):
            problems.append(f"{name} PROACTIVE_MODEL_ID is empty; it must never be empty")
        elif env.get("PROACTIVE_MODEL_ID") != ids["scan"]:
            problems.append(f"{name} PROACTIVE_MODEL_ID is {env.get('PROACTIVE_MODEL_ID')!r}, the stack output says {ids['scan']!r}")
    if not isinstance(body, dict):
        return problems + ["GET /model did not return a JSON object"]
    for role in ("chat", "scan"):
        entry = body.get(role)
        if not isinstance(entry, dict):
            problems.append(f"GET /model has no {role} entry")
        elif entry.get("status") != "ok":
            problems.append(f"GET /model reports the {role} model as {entry.get('status')!r} "
                            f"({entry.get('reason', 'no reason')}: {entry.get('message', 'no message')})")
        elif entry.get("model_id") != ids[role]:
            problems.append(f"GET /model {role} model_id is {entry.get('model_id')!r}, the stack output says {ids[role]!r}")
    scan = body.get("scan") if isinstance(body.get("scan"), dict) else {}
    if scan.get("status") == "ok" and scan.get("same_as_chat") is not (ids["chat"] == ids["scan"]):
        problems.append(f"GET /model scan same_as_chat is {scan.get('same_as_chat')!r} but the ids are "
                        f"{'equal' if ids['chat'] == ids['scan'] else 'different'}")
    if proactive_parameter == "" and ids["scan"] != ids["chat"]:
        problems.append("ProactiveModelId is empty, so the scan model must equal the chat model, but the outputs differ")
    return problems


@check("model", "model_config", "the model ids of the outputs, both function environments and GET /model agree")
def model_config(ctx: Ctx):
    ids = effective_ids(ctx)
    environments = {"agent": environment_of(function_config(ctx, "AgentFunctionName"))}
    scanner = function_config(ctx, SCANNER_OUTPUT)
    if scanner is not None:
        environments["scanner"] = environment_of(scanner)
    response = ctx.api.call("GET", "/model", ctx.token("viewer_a"))
    if response.status != 200:
        raise CheckFailed(f"GET /model: HTTP {response.status}, expected 200", {"body": response.text[:300]})
    parameter = stack_parameter(ctx, "ProactiveModelId")
    problems = model_config_problems(ids, environments, response.body, parameter)
    if problems:
        raise CheckFailed("; ".join(problems), {"ids": ids})
    ctx.state["model_ids"] = ids
    body = response.body
    return {"detail": f"chat {ids['chat']} and scan {ids['scan']} agree in {' and '.join(environments)}"
                      + (" (ProactiveModelId is empty: the scan uses the chat model)" if parameter == "" else ""),
            "ids": ids, "routing": body["chat"].get("routing"), "price_status": body["chat"].get("price_status"),
            "degraded": body["chat"].get("degraded", [])}


# --- IAM -----------------------------------------------------------------------------------------------------------

def simulate_case(iam, role_arn: str, case: arns.Case) -> Dict[str, str]:
    """The decision per action for one case, from iam:SimulatePrincipalPolicy."""
    arguments: Dict[str, Any] = {"PolicySourceArn": role_arn, "ActionNames": list(arns.ACTIONS), "ResourceArns": [case.resource]}
    if case.context:
        arguments["ContextEntries"] = case.entries()
    results = iam.simulate_principal_policy(**arguments)["EvaluationResults"]
    return {r["EvalActionName"]: r["EvalDecision"] for r in results}


def run_cases(iam, role_arn: str, cases: List[arns.Case]) -> Dict[str, Dict[str, str]]:
    return {case.name: simulate_case(iam, role_arn, case) for case in cases}


@check("model", "model_iam", "IAM allows exactly the configured model ids (both forms of the profile ARN) and nothing else")
def model_iam(ctx: Ctx):
    ids = effective_ids(ctx)
    region, account = ctx.settings.region, ctx.settings.hub_account_id
    agent_role = function_config(ctx, "AgentFunctionName")["Role"]
    scanner = function_config(ctx, SCANNER_OUTPUT)
    roles = [("agent role", agent_role, "chat", ()), ("agent role", agent_role, "scan", ())]
    if scanner is not None:
        # The scanner role holds the scan model only: the chat model is a negative control when it differs.
        roles.append(("scanner role", scanner["Role"], "scan", (ids["chat"],) if ids["chat"] != ids["scan"] else ()))
    iam = ctx.client("iam")
    problems: List[str] = []
    forms: Dict[str, Optional[str]] = {}
    done = set()
    for label, role_arn, slot, others in roles:
        model_id = ids[slot]
        if (role_arn, model_id) in done:
            continue
        done.add((role_arn, model_id))
        partition = arns.partition_of(role_arn)
        positives = arns.positive_cases(model_id, region, account, partition)
        negatives = arns.negative_cases(model_id, region, account, partition, others)
        decisions = run_cases(iam, role_arn, positives + negatives)
        for case in positives + negatives:
            problems += [f"{label}, {slot} model {model_id}: {p}" for p in arns.decision_problems(case, decisions[case.name])]
        forms[f"{label}:{slot}"] = arns.profile_form_verdict(positives, decisions)
    if problems:
        raise CheckFailed("; ".join(problems[:6]) + (f" (and {len(problems) - 6} more)" if len(problems) > 6 else ""), {"profile_arn_forms": forms})
    seen = sorted({f for f in forms.values() if f})
    return {"detail": "invoke allowed on the configured ids, an unrelated model is implicitly denied"
                      + (f"; profile ARN form accepted by IAM: {', '.join(seen)}" if seen else " (bare model ids: no profile ARN involved)"),
            "profile_arn_forms": forms}


# --- the real call -------------------------------------------------------------------------------------------------

def invoke_probe(ctx: Ctx, function_name: str, role: str) -> Dict[str, Any]:
    """Direct invoke of the model probe. It is not an HTTP route; the operator needs lambda:InvokeFunction."""
    payload = {"service_quota_agent_action": MODEL_PROBE_ACTION, "model": role}
    response = ctx.client("lambda").invoke(FunctionName=function_name, InvocationType="RequestResponse",
                                           Payload=json.dumps(payload).encode("utf-8"))
    raw = response["Payload"].read()
    if response.get("FunctionError"):
        raise CheckFailed(f"the {role} probe ended with a function error ({response['FunctionError']})", {"payload": raw[:300].decode("utf-8", "replace")})
    try:
        body = json.loads(raw or b"null")
    except ValueError:
        raise CheckFailed(f"the {role} probe returned something that is not JSON", {"payload": raw[:300].decode("utf-8", "replace")})
    return body if isinstance(body, dict) else {}


def probe_problems(role: str, body: Dict[str, Any], expected_id: Optional[str]) -> List[str]:
    if not body.get("ok"):
        return [f"the {role} probe failed: {body.get('reason', 'no reason')}"
                f" ({body.get('bedrock_error_code') or 'no Bedrock error code'}): {body.get('message', 'no message')}"]
    problems = []
    if role == "chat" and body.get("tool_call") is not True:
        problems.append("the chat probe answered but did not call its tool: the model may not support tool use over the Converse API")
    if expected_id and body.get("model_id") != expected_id:
        problems.append(f"the {role} probe used {body.get('model_id')!r}, expected {expected_id!r}")
    return problems


@check("model", "model_probe", "a real tool-using call works on the agent (chat model) and the scanner (scan model)", spends_model=True)
def model_probe(ctx: Ctx):
    ids = ctx.state.get("model_ids") or effective_ids(ctx)
    targets = [("chat", "AgentFunctionName")]
    if ctx.settings.outputs.get(SCANNER_OUTPUT):
        targets.append(("scan", SCANNER_OUTPUT))
    notes, latencies = [], {}
    for role, output_key in targets:
        body = invoke_probe(ctx, ctx.output(output_key), role)
        problems = probe_problems(role, body, ids.get(role))
        if problems:
            raise CheckFailed("; ".join(problems), {"role": role, "model_id": body.get("model_id", ids.get(role))})
        latencies[role] = body.get("latency_ms")
        if role == "chat" and isinstance(latencies[role], (int, float)) and latencies[role] > MODEL_PROBE_SLOW_MS:
            notes.append(f"slow for chat (over {MODEL_PROBE_SLOW_MS // 1000} s): {latencies[role] / 1000:.1f} s")
    ctx.state["model_probe"] = {"at": time.time(), "ids": ids}
    return {"detail": "tool call ok on " + " and ".join(role for role, _ in targets) + ("; " + "; ".join(notes) if notes else ""),
            "latency_ms": latencies}


@check("model", "model_metrics_visible", "CloudWatch lists the Bedrock token metrics under the exact configured model id")
def model_metrics_visible(ctx: Ctx):
    model_id = ctx.output(OUTPUT_EFFECTIVE_MODEL_ID)
    cloudwatch = ctx.client("cloudwatch")

    def listed() -> bool:
        pages = cloudwatch.get_paginator("list_metrics").paginate(
            Namespace="AWS/Bedrock", MetricName="InputTokenCount", Dimensions=[{"Name": "ModelId", "Value": model_id}])
        return any(page["Metrics"] for page in pages)

    # Metrics can lag by minutes after the first call of a model, so look again for a while before concluding.
    if poll(listed, ctx.settings.metrics_wait_s, interval_s=15):
        return {"detail": f"AWS/Bedrock InputTokenCount is listed for {model_id}", "model_id": model_id}
    probed = "model_probe" in ctx.state
    return {"detail": f"WARNING: AWS/Bedrock InputTokenCount is not listed for {model_id} "
                      f"{'although the probe ran' if probed else '(no call of this model was seen yet; run model_probe first)'}. "
                      "The spend alarm cannot fire until the exact id appears; MetricsModelId is the documented fallback.",
            "warning": True, "model_id": model_id}
