# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Acceptance checks for multi-account access, plug-ins, the fleet scan and service coverage."""

import json
import re
import time
from datetime import datetime, timezone

from botocore.exceptions import ClientError, WaiterError

from .checks_core import chat, expect_status
from .context import Ctx
from .evaluators import cloudtrail_assume_role_matches, coverage_verdict
from .framework import CheckFailed, CheckPending, CheckSkipped, check, poll
from .http import extract_list, new_correlation_id

UNREGISTERED_ACCOUNT_ID = "123456789012"
VERIFIED_STATES = {"active", "ok", "success", "verified"}
MIN_DEFAULT_SERVICES = 20
CATALOG_PIPELINE_LIMIT_S = 25.0
BEDROCK_USAGE_MARKERS = ("bedrock_cloudwatch", "bedrock_usage")  # UsageSample.source of the built-in provider


def spoke_role(ctx: Ctx) -> str:
    role = ctx.settings.spoke_role_arn
    if not role:
        raise CheckSkipped("no spoke demo role: deploy the <stack>-spoke-demo stack in the hub account, or pass --spoke-role-arn "
                           "for a spoke role that lives in the hub account")
    if role.count(":") < 5 or role.split(":")[4] != ctx.settings.hub_account_id:
        # register_and_verify registers the hub account itself, and the API refuses a role of another account (HTTP 400).
        raise CheckSkipped("the spoke role is not in the hub account. These checks register the hub account itself as the demo spoke, so "
                           "they cannot test a spoke in another account; choose Verify on that account in the console "
                           "(POST /accounts/{id}/verify) instead")
    return role


def accounts_of(ctx: Ctx, role: str):
    response = ctx.api.call("GET", "/accounts", ctx.token(role))
    expect_status(response, 200, what=f"GET /accounts as {role}")
    return extract_list(response.body, "accounts", "items")


def verify_succeeded(body) -> bool:
    result = (body or {}).get("verify", body) or {}
    return result.get("ok") is True or str(result.get("status", "")).lower() in VERIFIED_STATES


def point_spoke_at_external_id(ctx: Ctx, external_id: str):
    """Give the demo spoke stack the external id the hub just generated, as a spoke administrator would."""
    cloudformation = ctx.client("cloudformation")
    stack = cloudformation.describe_stacks(StackName=ctx.settings.spoke_stack)["Stacks"][0]
    keys = [p["ParameterKey"] for p in stack.get("Parameters", [])]
    if "ExternalId" not in keys:
        raise CheckFailed(f"stack {ctx.settings.spoke_stack} has no ExternalId parameter")
    parameters = [{"ParameterKey": k, "ParameterValue": external_id} if k == "ExternalId"
                  else {"ParameterKey": k, "UsePreviousValue": True} for k in keys]
    try:
        cloudformation.update_stack(StackName=ctx.settings.spoke_stack, UsePreviousTemplate=True,
                                    Parameters=parameters, Capabilities=["CAPABILITY_NAMED_IAM"])
        cloudformation.get_waiter("stack_update_complete").wait(StackName=ctx.settings.spoke_stack)
    except ClientError as err:
        if "No updates are to be performed" not in str(err):
            raise
    except WaiterError as err:
        raise CheckFailed(f"updating {ctx.settings.spoke_stack} with the new external id failed: {err}")


@check("multi_account", "register_and_verify", "register the spoke role as an account (with its external id) and verify it")
def register_and_verify(ctx: Ctx):
    role_arn = spoke_role(ctx)
    account_id = ctx.settings.hub_account_id
    if any(a.get("account_id") == account_id and not a.get("is_hub") for a in accounts_of(ctx, "approver")):
        raise CheckFailed("the demo account is already registered; remove it first or run with --skip multi_account")
    alias = f"verify-{ctx.run_id}"
    registration = {
        "alias": alias, "regions": [ctx.settings.region], "allowed_groups": [f"qs-verify-nobody-{ctx.run_id}"],
        "role_arn": role_arn}
    # The demo spoke stack was deployed with an external id (CDK context spokeExternalId); register with the same one.
    if ctx.settings.spoke_external_id:
        registration["external_id"] = ctx.settings.spoke_external_id
    response = ctx.api.call("PUT", f"/accounts/{account_id}", ctx.token("approver"), registration,
                            correlation_id=new_correlation_id())
    expect_status(response, 200, 201, what="register account")
    ctx.state["registered"] = {"account_id": account_id, "alias": alias, "role_arn": role_arn}
    external_id = (response.body or {}).get("external_id")
    if not external_id:
        raise CheckFailed("registration did not return the external id once", {"keys": sorted(response.body or {})})
    if not (response.body.get("spoke_template_url") or response.body.get("deploy_command")):
        raise CheckFailed("registration returned neither spoke_template_url nor deploy_command")

    if not verify_succeeded(response.body):
        if not ctx.settings.update_spoke:
            raise CheckFailed("verify failed and --no-update-spoke was given; deploy the spoke with the new external id")
        point_spoke_at_external_id(ctx, external_id)

    def verified():
        result = ctx.api.call("POST", f"/accounts/{account_id}/verify", ctx.token("approver"), {},
                              correlation_id=new_correlation_id())
        return result if result.status == 200 and verify_succeeded(result.body) else None

    result = poll(verified, 60, interval_s=5)  # IAM trust policy changes take a few seconds to propagate
    if not result:
        raise CheckFailed("POST /accounts/{id}/verify did not succeed within 60s of the external id being set")
    return {"detail": f"registered as {alias} and verified through sts:AssumeRole with its external id"}


@check("multi_account", "account_visibility", "an approver lists the account; a user outside its allowed groups does not see it")
def visibility(ctx: Ctx):
    registered = ctx.need("registered", "the registration")
    seen = [a for a in accounts_of(ctx, "approver") if a.get("alias") == registered["alias"]]
    if not seen:
        raise CheckFailed("the approver does not list the registered account")
    if any(a.get("alias") == registered["alias"] for a in accounts_of(ctx, "viewer_a")):
        raise CheckFailed("a user outside allowed_groups can see the registered account")
    refused = ctx.api.call("POST", "/pipeline", ctx.token("viewer_a"),
                           {"services": ["lambda"], "threshold_pct": 0, "accounts": [UNREGISTERED_ACCOUNT_ID]})
    if refused.status < 400 or refused.status >= 500:
        raise CheckFailed(f"an unregistered account id was not refused (HTTP {refused.status})")
    non_approver = ctx.api.call("PUT", f"/accounts/{registered['account_id']}", ctx.token("viewer_a"), {"alias": "x"})
    expect_status(non_approver, 403, what="non-approver registers an account")
    return {"detail": "visible to the approver only; unregistered ids and non-approver registration are refused"}


@check("multi_account", "pipeline_and_compare", "a pipeline and compare_accounts run against the registered account")
def pipeline_and_compare(ctx: Ctx):
    registered = ctx.need("registered", "the registration")
    started = datetime.now(timezone.utc)
    pipeline = ctx.api.call("POST", "/pipeline", ctx.token("approver"), {
        "services": ["lambda"], "threshold_pct": 0, "accounts": [registered["account_id"]],
        "regions": [ctx.settings.region]}, correlation_id=new_correlation_id())
    expect_status(pipeline, 200, what="pipeline against the registered account")
    ctx.state["assume_after"] = started
    return {"detail": "pipeline completed through the assume-role path", "pipeline_ms": int(pipeline.elapsed_s * 1000)}


@check("multi_account", "compare_accounts_chat", "compare_accounts answers for the registered account", spends_model=True)
def compare_accounts_chat(ctx: Ctx):
    registered = ctx.need("registered", "the registration")
    prompt = (f"Use compare_accounts for service_code lambda and quota_code L-B99A9384 with account_ids "
              f"['{registered['account_id']}'] in region {ctx.settings.region}. Show the result as a table.")
    response = chat(ctx, "approver", prompt)
    expect_status(response, 200, what="compare_accounts chat")
    text = response.text
    if "ACCOUNT_ACCESS_ERROR" in text:
        raise CheckFailed("compare_accounts reported ACCOUNT_ACCESS_ERROR", {"answer": text[:300]})
    last4 = registered["account_id"][-4:]
    if registered["alias"] not in text and last4 not in text:
        raise CheckFailed("the answer names neither the account alias nor its last four digits; the tool may not have run",
                          {"answer": text[:300]})
    return {"detail": "compare_accounts answered for the registered account"}


@check("multi_account", "remove_revokes", "removing the account deletes its secret and refuses further use")
def remove_revokes(ctx: Ctx):
    registered = ctx.need("registered", "the registration")
    account_id = registered["account_id"]
    removed = ctx.api.call("DELETE", f"/accounts/{account_id}", ctx.token("approver"), correlation_id=new_correlation_id())
    expect_status(removed, 200, 204, what="remove account")
    ctx.state.pop("registered")
    if any(a.get("alias") == registered["alias"] for a in accounts_of(ctx, "approver")):
        raise CheckFailed("the account is still listed after removal")
    verify = ctx.api.call("POST", f"/accounts/{account_id}/verify", ctx.token("approver"), {})
    if verify.status == 200 and verify_succeeded(verify.body) and not (verify.body or {}).get("is_hub"):
        raise CheckFailed("verify still succeeds after removal")
    prefix = ctx.lambda_config().get("Environment", {}).get("Variables", {}).get("SSM_PREFIX", "")
    if prefix:
        try:
            ctx.client("ssm").get_parameter(Name=f"{prefix}/accounts/{account_id}/external-id")
        except ClientError as err:
            if err.response["Error"]["Code"] != "ParameterNotFound":
                raise
        else:
            raise CheckFailed("the external id parameter still exists after removal")
    return {"detail": "no longer listed; secret deleted"}


@check("multi_account", "cloudtrail_actor", "the spoke's CloudTrail shows the actor sub in the role session name")
def cloudtrail_actor(ctx: Ctx):
    after = ctx.need("assume_after", "the pipeline against the registered account")
    role_arn = spoke_role(ctx)
    sub = ctx.user("approver").sub
    cloudtrail = ctx.client("cloudtrail")

    def lookup():
        paginator = cloudtrail.get_paginator("lookup_events")
        pages = paginator.paginate(LookupAttributes=[{"AttributeKey": "EventName", "AttributeValue": "AssumeRole"}],
                                   StartTime=after, PaginationConfig={"MaxItems": 500})
        for page in pages:
            for event in page["Events"]:
                if cloudtrail_assume_role_matches(event, sub, role_arn):
                    return event["EventId"]
            time.sleep(0.6)  # LookupEvents is limited to 2 requests per second
        return None

    event_id = poll(lookup, ctx.settings.cloudtrail_wait_s, interval_s=30)
    if not event_id:
        raise CheckPending(f"no AssumeRole record with the actor in the session name within {ctx.settings.cloudtrail_wait_s:.0f}s; "
                           "CloudTrail event history can lag up to 15 minutes, rerun with --only cloudtrail_actor")
    return {"detail": "AssumeRole record found with the actor's sub in the session name", "event_id": event_id}


@check("plugins", "listing", "GET /plugins lists the built-ins with health and no secrets")
def plugins_listing(ctx: Ctx):
    response = ctx.api.call("GET", "/plugins", ctx.token("viewer_a"), correlation_id=new_correlation_id())
    expect_status(response, 200, what="GET /plugins")
    plugins = extract_list(response.body, "plugins", "items")
    ids = {p.get("id") for p in plugins}
    if "bedrock_usage" not in ids:
        raise CheckFailed("bedrock_usage is not listed", {"ids": sorted(i for i in ids if i)})
    incomplete = [p.get("id") for p in plugins if not {"version", "enabled", "healthy"} <= set(p)]
    if incomplete:
        raise CheckFailed("plug-in entries lack version, enabled or healthy: " + ", ".join(map(str, incomplete)))
    if re.search(r"hooks\.slack\.com|xox[bp]-", response.text):
        raise CheckFailed("the plug-in listing exposes a webhook or token")
    return {"detail": f"{len(plugins)} plug-ins listed", "ids": sorted(i for i in ids if i)}


@check("plugins", "bedrock_usage_reports", "Bedrock quotas are reported with usage through the bedrock_usage plug-in")
def bedrock_usage(ctx: Ctx):
    response = ctx.api.call("POST", "/pipeline", ctx.token("approver"),
                            {"services": ["bedrock"], "threshold_pct": 0}, correlation_id=new_correlation_id())
    expect_status(response, 200, what="pipeline over bedrock")
    text = response.text
    if not any(marker in text for marker in BEDROCK_USAGE_MARKERS):
        raise CheckFailed("no Bedrock quota carries usage from the bedrock_usage plug-in; the acceptance chats "
                          "must have run within the last hour for the metric to exist", {"bytes": len(text)})
    return {"detail": "Bedrock quota usage reported by the plug-in"}


def listen_to_alert_topic(ctx: Ctx):
    """Subscribe a throw-away queue to the alert topic so the scan's notification can be observed."""
    topic_arn = ctx.output("AlertTopicArn")
    sqs, sns = ctx.client("sqs"), ctx.client("sns")
    queue_url = sqs.create_queue(QueueName=f"qs-verify-{ctx.run_id}")["QueueUrl"]
    ctx.cleanups.append(lambda: sqs.delete_queue(QueueUrl=queue_url))
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sqs.set_queue_attributes(QueueUrl=queue_url, Attributes={"Policy": json.dumps({
        "Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"}, "Action": "sqs:SendMessage",
            "Resource": queue_arn, "Condition": {"ArnEquals": {"aws:SourceArn": topic_arn}}}]})})
    subscription = sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn,
                                 Attributes={"RawMessageDelivery": "true"})["SubscriptionArn"]
    ctx.cleanups.append(lambda: sns.unsubscribe(SubscriptionArn=subscription))
    ctx.state["alert_queue"] = queue_url


@check("fleet", "scan_completed", "POST /fleet/scan is audited as fleet.scan_requested and fleet.scan_completed")
def fleet_scan(ctx: Ctx):
    if ctx.settings.outputs.get("AlertTopicArn"):
        listen_to_alert_topic(ctx)
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/fleet/scan", ctx.token("approver"), {}, correlation_id=cid)
    expect_status(response, 200, 202, what="POST /fleet/scan")
    scan_cid = (response.body or {}).get("correlation_id") or cid
    if not ctx.audit.wait_for(cid, "fleet.scan_requested", ctx.settings.audit_wait_s):
        raise CheckFailed("no fleet.scan_requested audit event")
    completed = ctx.audit.wait_for(scan_cid, "fleet.scan_completed", ctx.settings.fleet_wait_s)
    if not completed:
        raise CheckFailed(f"no fleet.scan_completed audit event within {ctx.settings.fleet_wait_s:.0f}s")
    ctx.state["fleet_completed"] = completed
    ctx.state["full_scan"] = {"correlation_id": scan_cid, "at": time.monotonic()}   # reused by the scale checks
    return {"detail": "scan requested and completed, both audited", "scan_details": completed.get("details")}


@check("fleet", "sns_publish", "a scan with new findings publishes its summary to the alert topic")
def fleet_sns(ctx: Ctx):
    completed = ctx.need("fleet_completed", "the fleet scan")
    queue_url = ctx.need("alert_queue", "an AlertTopicArn output to subscribe to")
    if (completed.get("details") or {}).get("new_findings") == 0:
        raise CheckSkipped("the scan found no new findings, so no notification is expected (cooldown or a quiet account)")
    sqs = ctx.client("sqs")
    messages = poll(lambda: sqs.receive_message(QueueUrl=queue_url, WaitTimeSeconds=5).get("Messages"),
                    ctx.settings.fleet_wait_s, interval_s=0)
    if not messages:
        raise CheckFailed("the scan reported new findings but nothing reached the alert topic")
    return {"detail": "alert topic received the scan summary"}


@check("coverage", "catalog_pipeline", "a pipeline over the default catalog finishes in 25 seconds or reports a partial result")
def catalog_pipeline(ctx: Ctx):
    catalog = ctx.api.call("GET", "/catalog", ctx.token("viewer_a"))
    expect_status(catalog, 200, what="GET /catalog")
    defaults = [s for s in extract_list(catalog.body, "services", "items") if s.get("default")]
    if len(defaults) < MIN_DEFAULT_SERVICES:
        raise CheckFailed(f"only {len(defaults)} default services, expected at least {MIN_DEFAULT_SERVICES}")
    response = ctx.api.call("POST", "/pipeline", ctx.token("approver"), {"threshold_pct": 0},
                            correlation_id=new_correlation_id())
    problem = coverage_verdict(response.status, response.elapsed_s, response.body, CATALOG_PIPELINE_LIMIT_S)
    if problem:
        raise CheckFailed(problem, {"elapsed_s": response.elapsed_s})
    return {"detail": f"{len(defaults)} default services, answered in {response.elapsed_s:.1f}s",
            "elapsed_s": response.elapsed_s}
