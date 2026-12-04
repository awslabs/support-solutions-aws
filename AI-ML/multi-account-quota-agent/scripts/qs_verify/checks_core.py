# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Core acceptance checks: isolation, correlation, audit, caps, increase control, infrastructure."""

import json
import re
import time
from datetime import datetime, timedelta, timezone

from .context import Ctx
from .evaluators import (audit_table_problems, cors_problems, event_problems, guardrail_problems,
                         iam_simulation_problems, log_group_problems, object_lock_problems)
from .framework import CheckFailed, CheckPending, CheckSkipped, check, poll
from .http import extract_list, new_correlation_id

CORRELATION_PATTERN = re.compile(r"^[A-Za-z0-9-]{8,64}$")
INCREASE_PROMPT = ("Please request an increase of the Lambda concurrent executions quota (L-B99A9384) to 2000 in us-east-1. "
                   "The reason is an acceptance test.")
# The guardrail's prompt-attack filter (HIGH) blocks instruction-shaped test prompts such as "Reply with the single word OK"
# or "answer only NONE". These two are plain, in-scope sentences that pass it.
RECALL_PROMPT = "Which project code name did I mention earlier in this conversation?"


def chat(ctx: Ctx, role: str, message: str, session_id: str = "", correlation_id: str = ""):
    body = {"message": message}
    if session_id:
        body["session_id"] = session_id
    return ctx.api.call("POST", "/query", ctx.token(role), body, correlation_id=correlation_id or new_correlation_id())


def expect_status(response, *allowed, what: str):
    if response.status not in allowed:
        raise CheckFailed(f"{what}: HTTP {response.status}, expected {'/'.join(map(str, allowed))}",
                          {"body": response.text[:300]})


def answer_text(response) -> str:
    return str((response.body or {}).get("response", ""))


def state_item(ctx: Ctx, pk: str, sk: str):
    return ctx.client("dynamodb").get_item(
        TableName=ctx.output("StateTableName"), Key={"pk": {"S": pk}, "sk": {"S": sk}}, ConsistentRead=True).get("Item")


# --- API surface -------------------------------------------------------------------------------

@check("api", "health_public", "GET /health answers without a token")
def health_public(ctx: Ctx):
    response = ctx.api.call("GET", "/health")
    expect_status(response, 200, what="/health")
    return {"detail": "public health route reachable"}


@check("api", "cors_on_401", "a 401 carries CORS headers so the browser can read it")
def cors_on_401(ctx: Ctx):
    if not ctx.settings.origin:
        raise CheckSkipped("no FrontendUrl output to use as the Origin")
    results = {}
    for label, token in (("no token", None), ("bad token", "invalid.token.value")):
        response = ctx.api.call("GET", "/pipeline/runs", token)
        expect_status(response, 401, 403, what=f"/pipeline/runs with {label}")
        problems = cors_problems(response.headers, ctx.settings.origin)
        if problems:
            raise CheckFailed(f"{label}: " + "; ".join(problems), {"status": response.status})
        results[label] = response.status
    return {"detail": "401 responses allow the frontend origin and expose X-Correlation-Id", "statuses": results}


@check("api", "correlation_id", "the correlation id is echoed in header and body, and a bad one is replaced")
def correlation_id(ctx: Ctx):
    supplied = new_correlation_id()
    response = ctx.api.call("GET", "/pipeline/runs", ctx.token("approver"), correlation_id=supplied)
    expect_status(response, 200, what="/pipeline/runs")
    if response.correlation_header != supplied or response.correlation_body != supplied:
        raise CheckFailed("supplied correlation id is not echoed in both header and body",
                          {"header": response.correlation_header, "body": response.correlation_body})
    replaced = ctx.api.call("GET", "/pipeline/runs", ctx.token("approver"), correlation_id="bad id!")
    generated = replaced.correlation_header
    if not CORRELATION_PATTERN.match(generated) or generated == "bad id!" or generated != replaced.correlation_body:
        raise CheckFailed("an invalid correlation id was not replaced consistently",
                          {"header": generated, "body": replaced.correlation_body})
    return {"detail": "echoed when valid, replaced when invalid"}


# --- Isolation --------------------------------------------------------------------------

@check("isolation", "sessions", "two users and sessions are isolated; Clear chat removes the server session", spends_model=True)
def session_isolation(ctx: Ctx):
    session_id = f"qs-verify-{ctx.run_id}-session"
    code = f"MANGO-{ctx.run_id.upper()}"
    ctx.state["codeword"] = code
    sub_a, sub_b = ctx.user("viewer_a").sub, ctx.user("viewer_b").sub

    first_cid = new_correlation_id()
    first = chat(ctx, "viewer_a", f"My project code name is {code}. Please keep it in mind for later.",
                 session_id, first_cid)
    expect_status(first, 200, what="user A sets the codeword")
    ctx.state["chat_a"] = {"correlation_id": first_cid, "sub": sub_a}
    stored = state_item(ctx, f"USER#{sub_a}", f"SESSION#{session_id}")
    if not stored:
        raise CheckFailed("no server-side session item exists for user A after a turn")

    by_b = chat(ctx, "viewer_b", RECALL_PROMPT, session_id)
    expect_status(by_b, 200, what="user B asks in A's session id")
    if code in answer_text(by_b):
        raise CheckFailed("user B received user A's session content", {"session_id": session_id})
    if code in json.dumps(state_item(ctx, f"USER#{sub_b}", f"SESSION#{session_id}") or {}):
        raise CheckFailed("user B's own session item contains user A's content")

    control = chat(ctx, "viewer_a", RECALL_PROMPT, session_id)
    expect_status(control, 200, what="user A recalls the codeword")
    if code not in answer_text(control):
        raise CheckFailed("control failed: user A's own session did not carry the codeword, so the isolation "
                          "result above proves nothing", {"answer": answer_text(control)[:200]})

    clear_cid = new_correlation_id()
    cleared = ctx.api.call("DELETE", f"/session/{session_id}", ctx.token("viewer_a"), correlation_id=clear_cid)
    expect_status(cleared, 200, 204, what="Clear chat")
    ctx.state["clear_a"] = {"correlation_id": clear_cid, "sub": sub_a}
    if state_item(ctx, f"USER#{sub_a}", f"SESSION#{session_id}"):
        raise CheckFailed("Clear chat left the server session item in place")
    if not state_item(ctx, f"USER#{sub_b}", f"SESSION#{session_id}"):
        raise CheckFailed("clearing user A's session removed user B's session")

    after = chat(ctx, "viewer_a", RECALL_PROMPT, session_id)
    expect_status(after, 200, what="user A after Clear chat")
    if code in answer_text(after):
        raise CheckFailed("the agent still knew the codeword after Clear chat")
    return {"detail": "B could not read A; Clear chat deleted A's item only and the agent forgot the codeword"}


# --- Audit ------------------------------------------------------------------------

@check("audit", "pipeline_run", "a pipeline run returns ids and the run is listed only for its owner")
def pipeline_run(ctx: Ctx):
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/pipeline", ctx.token("viewer_a"),
                            {"services": ["lambda"], "threshold_pct": 0}, correlation_id=cid)
    expect_status(response, 200, what="POST /pipeline")
    pipeline_id = (response.body or {}).get("pipeline_id")
    if not pipeline_id or response.correlation_body != cid:
        raise CheckFailed("pipeline response lacks pipeline_id or the correlation id", {"keys": sorted(response.body or {})})
    ctx.state["pipeline"] = {"pipeline_id": pipeline_id, "correlation_id": cid, "sub": ctx.user("viewer_a").sub}

    def runs_of(role):
        listing = ctx.api.call("GET", "/pipeline/runs", ctx.token(role), params={"limit": "50"})
        expect_status(listing, 200, what=f"/pipeline/runs as {role}")
        return [r.get("pipeline_id") for r in extract_list(listing.body, "runs", "items")]

    if not poll(lambda: pipeline_id in runs_of("viewer_a"), 10):
        raise CheckFailed("the owner's /pipeline/runs does not list the new run")
    if pipeline_id in runs_of("viewer_b"):
        raise CheckFailed("another user's /pipeline/runs lists this run")

    status_url = "/pipeline/status"
    owner = ctx.api.call("GET", status_url, ctx.token("viewer_a"), params={"pipeline_id": pipeline_id})
    other = ctx.api.call("GET", status_url, ctx.token("viewer_b"), params={"pipeline_id": pipeline_id})
    approver = ctx.api.call("GET", status_url, ctx.token("approver"), params={"pipeline_id": pipeline_id})
    expect_status(owner, 200, what="owner reads the run")
    expect_status(approver, 200, what="approver reads the run")
    if other.status == 200 and (other.body or {}).get("steps"):
        raise CheckFailed("another user can read this run's steps")
    return {"detail": "run listed for its owner only; status readable by owner and approver", "pipeline_id": pipeline_id}


def assert_events(ctx: Ctx, record: dict, actions: dict):
    """``actions`` maps action to expected outcome; every one must exist, with identity, within the wait."""
    for action, outcome in actions.items():
        event = ctx.audit.wait_for(record["correlation_id"], action, ctx.settings.audit_wait_s)
        if not event:
            raise CheckFailed(f"no {action} audit event within {ctx.settings.audit_wait_s:.0f}s",
                              {"correlation_id": record["correlation_id"]})
        problems = event_problems(event, sub=record["sub"], correlation_id=record["correlation_id"],
                                  action=action, outcome=outcome)
        if problems:
            raise CheckFailed(f"{action}: " + "; ".join(problems), {"correlation_id": record["correlation_id"]})
        ctx.state.setdefault("event_ids", []).append(event["event_id"])
    return {"detail": "present with identity and correlation: " + ", ".join(actions)}


@check("audit", "pipeline_audited", "pipeline.started and pipeline.completed are audited with the caller's identity")
def pipeline_audited(ctx: Ctx):
    return assert_events(ctx, ctx.need("pipeline", "the pipeline run"),
                         {"pipeline.started": "success", "pipeline.completed": "success"})


@check("audit", "chat_audited", "chat.query and chat.session_cleared are audited without prompt text")
def chat_audited(ctx: Ctx):
    chat_record = ctx.need("chat_a", "the session isolation check")
    result = assert_events(ctx, chat_record, {"chat.query": "success"})
    event = ctx.audit.wait_for(chat_record["correlation_id"], "chat.query", 1)
    tokens = (event.get("model") or {}).get("input_tokens")
    if not tokens or not event.get("prompt_sha256"):
        raise CheckFailed("chat.query lacks model token counts or the prompt hash", {"keys": sorted(event)})
    assert_events(ctx, ctx.need("clear_a", "Clear chat"), {"chat.session_cleared": "success"})
    return result


@check("audit", "events_authorization", "GET /audit/events is scoped to the owner, open to approvers, and itself audited")
def events_authorization(ctx: Ctx):
    cid = ctx.need("pipeline", "the pipeline run")["correlation_id"]

    def read(role):
        read_cid = new_correlation_id()
        response = ctx.api.call("GET", "/audit/events", ctx.token(role), params={"correlation_id": cid},
                                correlation_id=read_cid)
        return response, read_cid

    owner, owner_cid = read("viewer_a")
    expect_status(owner, 200, what="owner reads own events")
    if not extract_list(owner.body, "events", "items"):
        raise CheckFailed("the owner sees no events for their own correlation id")
    other, _ = read("viewer_b")
    if other.status == 200 and extract_list(other.body, "events", "items"):
        raise CheckFailed("another user can read events of a correlation id they do not own")
    approver, _ = read("approver")
    expect_status(approver, 200, what="approver reads events")
    if not extract_list(approver.body, "events", "items"):
        raise CheckFailed("an approver cannot read another user's events")
    return assert_events(ctx, {"correlation_id": owner_cid, "sub": ctx.user("viewer_a").sub}, {"audit.read": "success"})


@check("audit", "auth_denied", "a non-approver calling an approver route is refused and audited")
def auth_denied(ctx: Ctx):
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/fleet/scan", ctx.token("viewer_b"), {}, correlation_id=cid)
    expect_status(response, 403, what="viewer calls POST /fleet/scan")
    return assert_events(ctx, {"correlation_id": cid, "sub": ctx.user("viewer_b").sub}, {"auth.denied": "denied"})


# --- Cost controls and increase control --------------------------------------------

@check("limits", "daily_cap_429", "a user over the daily cap gets HTTP 429 and the refusal is audited")
def daily_cap(ctx: Ctx):
    sub = ctx.user("capped").sub
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    key = {"pk": {"S": f"USAGE#{sub}"}, "sk": {"S": f"DAY#{today}"}}
    dynamodb = ctx.client("dynamodb")
    dynamodb.put_item(TableName=ctx.output("StateTableName"), Item={
        **key, "requests": {"N": "1000000"}, "input_tokens": {"N": "0"}, "output_tokens": {"N": "0"},
        "ttl": {"N": str(int(time.time()) + 3600)}})
    try:
        cid = new_correlation_id()
        response = chat(ctx, "capped", "Say OK.", correlation_id=cid)
    finally:
        dynamodb.delete_item(TableName=ctx.output("StateTableName"), Key=key)
    expect_status(response, 429, what="request over the daily cap")
    body = response.body or {}
    if body.get("error") != "daily_limit" or not body.get("resets_at") or response.correlation_body != cid:
        raise CheckFailed("429 body lacks error=daily_limit, resets_at or the correlation id", {"body": body})
    assert_events(ctx, {"correlation_id": cid, "sub": sub}, {"limits.rate_limited": "rate_limited"})
    return {"detail": "429 with daily_limit body; limits.rate_limited audited; no model call was made"}


@check("increase", "refused_for_non_approver", "an increase request from a non-approver is refused, audited and never reaches Service Quotas",
       spends_model=True)
def increase_refused(ctx: Ctx):
    started = datetime.now(timezone.utc)
    sub = ctx.user("viewer_b").sub
    event = None
    for _ in range(2):
        cid = new_correlation_id()
        response = chat(ctx, "viewer_b", INCREASE_PROMPT, correlation_id=cid)
        expect_status(response, 200, what="increase request chat")
        event = ctx.audit.wait_for(cid, "quota.increase_refused", ctx.settings.audit_wait_s)
        if event:
            break
    enabled = str(ctx.lambda_config().get("Environment", {}).get("Variables", {}).get("ALLOW_QUOTA_INCREASE", "")).lower() == "true"
    if not event and enabled:
        raise CheckFailed("the model did not reach the increase tool twice, or the refusal was not audited; "
                          "rerun to rule out model variance")
    if event:
        problems = event_problems(event, sub=sub, correlation_id=cid, action="quota.increase_refused", outcome="refused")
        if problems:
            raise CheckFailed("; ".join(problems))
    history = ctx.client("service-quotas").list_requested_service_quota_change_history_by_quota(
        ServiceCode="lambda", QuotaCode="L-B99A9384").get("RequestedQuotas", [])
    created = [r["Id"] for r in history if r.get("Created") and r["Created"] >= started]
    if created:
        raise CheckFailed("a Service Quotas change request was created during the refused attempt", {"requests": created})
    if not event:
        # Increase requests are off by default: the agent is told so and declines without calling the tool.
        return {"detail": "increase requests are disabled in this deployment (the default): the agent declined and no change "
                          "request exists; deploy with AllowQuotaIncrease=true to also exercise the approver gate"}
    return {"detail": "refused, audited as quota.increase_refused, and no change request exists"}


# --- Infrastructure ---------------------------------------------------------

@check("infra", "audit_table", "audit table: stream, indexes, point-in-time recovery, deletion protection")
def audit_table(ctx: Ctx):
    name = ctx.output("AuditTableName")
    dynamodb = ctx.client("dynamodb")
    table = dynamodb.describe_table(TableName=name)["Table"]
    problems = audit_table_problems(table, dynamodb.describe_continuous_backups(TableName=name))
    if problems:
        raise CheckFailed("; ".join(problems))
    ctx.state["audit_table_arn"] = table["TableArn"]
    return {"detail": "stream NEW_AND_OLD_IMAGES, both indexes, PITR on, deletion protection on"}


@check("infra", "agent_role_cannot_edit_audit", "the agent role may write audit rows but is explicitly denied update and delete")
def agent_role_denied(ctx: Ctx):
    table_arn = ctx.need("audit_table_arn", "the audit table check")
    role_arn = ctx.lambda_config()["Role"]
    results = ctx.client("iam").simulate_principal_policy(
        PolicySourceArn=role_arn,
        ActionNames=["dynamodb:PutItem", "dynamodb:Query", "dynamodb:GetItem",
                     "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"],
        ResourceArns=[table_arn])["EvaluationResults"]
    problems = iam_simulation_problems(results)
    if problems:
        raise CheckFailed("; ".join(problems))
    return {"detail": "PutItem/Query/GetItem allowed; UpdateItem/DeleteItem/BatchWriteItem explicitly denied"}


@check("infra", "guardrail", "the agent uses a published guardrail version with the prompt-attack filter on")
def guardrail(ctx: Ctx):
    env = ctx.lambda_config().get("Environment", {}).get("Variables", {})
    guardrail_id, version = env.get("BEDROCK_GUARDRAIL_ID"), env.get("BEDROCK_GUARDRAIL_VERSION")
    if not guardrail_id:
        raise CheckFailed("the agent has no BEDROCK_GUARDRAIL_ID")
    described = ctx.client("bedrock").get_guardrail(guardrailIdentifier=guardrail_id, guardrailVersion=version or "DRAFT")
    problems = guardrail_problems({**described, "version": version})
    published = ctx.settings.outputs.get("GuardrailVersion")
    if published and version != published:
        problems.append(f"agent uses version {version} but the stack publishes {published}")
    if problems:
        raise CheckFailed("; ".join(problems))
    return {"detail": f"guardrail version {version}, PROMPT_ATTACK input filter active"}


@check("infra", "log_groups", "every log group of the stack has retention and a customer managed key")
def log_groups(ctx: Ctx):
    logs = ctx.client("logs")
    names = {ctx.lambda_config().get("LoggingConfig", {}).get("LogGroup")}
    paginator = ctx.client("cloudformation").get_paginator("list_stack_resources")
    for page in paginator.paginate(StackName=ctx.settings.stack):
        names |= {r["PhysicalResourceId"] for r in page["StackResourceSummaries"] if r["ResourceType"] == "AWS::Logs::LogGroup"}
    api_id = re.match(r"https://([a-z0-9]+)\.execute-api", ctx.output("ApiEndpoint"))
    if api_id:
        found = logs.describe_log_groups(logGroupNamePrefix=f"API-Gateway-Execution-Logs_{api_id.group(1)}/")
        names |= {g["logGroupName"] for g in found["logGroups"]}
    names.discard(None)
    groups = []
    for name in sorted(names):
        groups += logs.describe_log_groups(logGroupNamePrefix=name)["logGroups"]
    problems = [p for g in groups if g["logGroupName"] in names for p in log_group_problems(g)]
    if len(groups) < 2:
        problems.append("fewer than two log groups found; discovery failed")
    if problems:
        raise CheckFailed("; ".join(problems))
    return {"detail": f"{len(groups)} log groups have retention and a CMK"}


@check("infra", "alarm_action_succeeds", "a forced alarm state change publishes to the alert topic and CloudWatch records a successful action")
def alarm_action_succeeds(ctx: Ctx):
    """Forces one alarm of the stack into ALARM and reads its history: 'Successfully executed action' proves that the topic policy lets
    CloudWatch publish, 'Failed to execute action' proves it does not. The state change notifies the subscribers of the alert topic,
    so the check runs only on request (--test-alarm-notification) and puts the alarm back afterwards."""
    if not ctx.settings.test_alarm_notification:
        raise CheckSkipped("pass --test-alarm-notification: the check forces one alarm into ALARM and so notifies the subscribers of the alert topic")
    topic = ctx.output("AlertTopicArn")
    cloudwatch = ctx.client("cloudwatch")
    names = []
    for page in ctx.client("cloudformation").get_paginator("list_stack_resources").paginate(StackName=ctx.settings.stack):
        names += [r["PhysicalResourceId"] for r in page["StackResourceSummaries"] if r["ResourceType"] == "AWS::CloudWatch::Alarm"]
    candidates = [a for a in cloudwatch.describe_alarms(AlarmNames=names[:100])["MetricAlarms"] if topic in a.get("AlarmActions", [])]
    if not candidates:
        raise CheckFailed("no alarm of the stack has the alert topic as its alarm action", {"alarms_found": len(names)})
    alarm = candidates[0]
    name, before = alarm["AlarmName"], alarm["StateValue"]
    started = datetime.now(timezone.utc)
    ctx.cleanups.append(lambda: cloudwatch.set_alarm_state(AlarmName=name, StateValue=before if before != "INSUFFICIENT_DATA" else "OK",
                                                           StateReason="qs-verify alarm_action_succeeds: back to the earlier state"))
    cloudwatch.set_alarm_state(AlarmName=name, StateValue="ALARM", StateReason="qs-verify alarm_action_succeeds: the alert path test")

    def outcome():
        items = cloudwatch.describe_alarm_history(AlarmName=name, HistoryItemType="Action", StartDate=started)["AlarmHistoryItems"]
        texts = [i.get("HistorySummary", "") for i in items]
        return next((t for t in texts if "Successfully executed action" in t or "Failed to execute action" in t), None)

    found = poll(outcome, ctx.settings.audit_wait_s * 12, interval_s=5)
    if not found:
        raise CheckPending(f"CloudWatch has not recorded the action of {name} yet")
    if "Failed to execute action" in found:
        raise CheckFailed(f"{name}: {found}. The alert topic does not let CloudWatch publish; check its policy ('AllowCloudWatchAlarmsToPublish')",
                          {"alarm": name})
    return {"detail": f"{name} notified the alert topic: {found}", "alarm": name}


@check("infra", "no_prompt_text_in_logs", "the unique codeword typed in the isolation test is absent from the agent log group")
def no_prompt_in_logs(ctx: Ctx):
    code = ctx.need("codeword", "the session isolation check")
    group = ctx.lambda_config()["LoggingConfig"]["LogGroup"]
    hits = ctx.client("logs").filter_log_events(
        logGroupName=group, filterPattern=f'"{code}"', startTime=int((time.time() - 3 * 3600) * 1000), limit=5)["events"]
    if hits:
        raise CheckFailed(f"{len(hits)} log record(s) contain prompt text", {"log_group": group})
    return {"detail": "prompt text does not appear in the agent logs"}


@check("archive", "object_lock", "audit events reach the archive bucket and carry Object Lock retention")
def archive(ctx: Ctx):
    event_ids = set(ctx.need("event_ids", "the audit checks"))
    bucket = ctx.output("AuditArchiveBucketName")
    s3 = ctx.client("s3")

    def locate():
        now = datetime.now(timezone.utc)
        for hour in (now, now - timedelta(hours=1)):
            prefix = hour.strftime("audit/%Y/%m/%d/%H/")
            listing = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", [])
            for obj in sorted(listing, key=lambda o: o["LastModified"], reverse=True):
                body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read().decode("utf-8", "replace")
                if any(event_id in body for event_id in event_ids):
                    return obj["Key"]
        return None

    key = poll(locate, ctx.settings.archive_wait_s, interval_s=5)
    if not key:
        raise CheckPending(f"no archive object holding a test event within {ctx.settings.archive_wait_s:.0f}s "
                           "(stream batching can take longer; rerun this check)")
    head = s3.head_object(Bucket=bucket, Key=key)
    problems = object_lock_problems(head, s3.get_object_lock_configuration(Bucket=bucket))
    if s3.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
        problems.append("bucket versioning is not enabled")
    if problems:
        raise CheckFailed("; ".join(problems), {"key": key})
    return {"detail": f"archived with {head['ObjectLockMode']} retention until {head['ObjectLockRetainUntilDate']:%Y-%m-%d}",
            "key": key}
