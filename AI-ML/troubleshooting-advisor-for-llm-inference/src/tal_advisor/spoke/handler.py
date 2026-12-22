# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Lambda entry for the spoke: discover, reconcile alarms, tell the hub what is watched. Runs on a schedule and once after each deployment.

Invoke with ``{"dry_run": true}`` to see what it would change without changing anything."""
from __future__ import annotations

import datetime as dt
import json
import os

from .discovery import discover
from .model import Thresholds
from .reconcile import reconcile

INVENTORY_SOURCE, INVENTORY_TYPE = "tal.advisor", "WorkloadInventory"
CHUNK = 100


def _env_json(env, name: str, default):
    try:
        return json.loads(env.get(name) or "")
    except ValueError:
        return default


def inventory_entries(bus: str, *, account: str, region: str, prefix: str, workloads: list[dict], plan: dict, notes: list[str], auto: bool, now: dt.datetime) -> list[dict]:
    """One or more EventBridge entries (each under the 256 KB limit) describing what this spoke watches."""
    chunks = [workloads[i:i + CHUNK] for i in range(0, len(workloads), CHUNK)] or [[]]
    return [{"EventBusName": bus, "Source": INVENTORY_SOURCE, "DetailType": INVENTORY_TYPE,
             "Detail": json.dumps({"account": account, "region": region, "prefix": prefix, "at": now.isoformat(), "auto_discover": auto,
                                   "part": i + 1, "parts": len(chunks), "workloads": c, "changes": plan if i == 0 else {}, "notes": notes if i == 0 else []})}
            for i, c in enumerate(chunks)]


def run(*, cw, bedrock, events, account: str, region: str, dry_run: bool = False, env=os.environ, now: dt.datetime | None = None) -> dict:
    prefix = env.get("TAL_PREFIX", "tal-advisor")
    auto = env.get("AUTO_DISCOVER", "true").lower() != "false"
    th = Thresholds(float(env.get("THROTTLE_THRESHOLD", 5)), float(env.get("SERVER_ERROR_THRESHOLD", 3)), float(env.get("GUARDRAIL_BLOCK_PCT", 25)),
                    env.get("LATENCY_ALARM", "true").lower() != "false")
    found = discover(cw, bedrock, static_models=_env_json(env, "STATIC_MODELS", []), guardrails=_env_json(env, "GUARDRAILS", []), auto=auto)
    plan = reconcile(cw, prefix, found.workloads, th, dry_run=dry_run).to_dict()
    workloads = [w.to_dict() for w in found.workloads]
    bus = env.get("HUB_BUS_ARN", "")
    sent = False
    if bus and not dry_run:
        entries = inventory_entries(bus, account=account, region=region, prefix=prefix, workloads=workloads, plan=plan, notes=found.notes, auto=auto,
                                    now=now or dt.datetime.now(dt.timezone.utc))
        res = events.put_events(Entries=entries)
        sent = res.get("FailedEntryCount", 0) == 0
        if not sent:
            found.notes.append(f"hub did not accept the inventory: {res.get('Entries', [{}])[0].get('ErrorMessage', 'unknown error')}"[:300])
    return {"account": account, "region": region, "dry_run": dry_run, "workloads": workloads, "plan": plan, "notes": found.notes, "inventory_sent": sent}


def _cfn_respond(event: dict, context, ok: bool, reason: str = "") -> None:
    """Answer a CloudFormation custom resource request (so the stack run waits for the first reconcile, and deletion cleans up)."""
    import urllib.parse
    import urllib.request
    url = event["ResponseURL"]
    if urllib.parse.urlparse(url).scheme != "https":      # CloudFormation always sends an https pre-signed URL; refuse anything else (no file:// or http://)
        print(json.dumps({"event": "cfn_response_url_rejected", "error": "ResponseURL is not https", "host": urllib.parse.urlparse(url).hostname}))
        return
    body = json.dumps({"Status": "SUCCESS" if ok else "FAILED", "Reason": reason[:500] or "see CloudWatch Logs", "PhysicalResourceId": event.get("PhysicalResourceId") or "reconcile",
                       "StackId": event["StackId"], "RequestId": event["RequestId"], "LogicalResourceId": event["LogicalResourceId"], "Data": {}}).encode()
    urllib.request.urlopen(urllib.request.Request(url, data=body, method="PUT", headers={"Content-Type": ""}), timeout=20).read()   # noqa: S310 - scheme checked as https above; pre-signed S3 URL from CloudFormation


def _cfn(event: dict, context) -> dict:
    """Create/Update: reconcile now. Delete: remove the alarms this spoke manages. A failure to reconcile must not block a stack delete."""
    try:
        if event["RequestType"] == "Delete":
            import boto3
            from .reconcile import reconcile
            reconcile(boto3.client("cloudwatch"), os.environ.get("TAL_PREFIX", "tal-advisor"), [], Thresholds())
        else:
            main({}, context)
        _cfn_respond(event, context, True)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"event": "cfn_error", "error": f"{type(e).__name__}: {e}"}))
        _cfn_respond(event, context, event["RequestType"] == "Delete", f"{type(e).__name__}: {e}")
    return {}


def handler(event, context):
    return _cfn(event, context) if isinstance(event, dict) and "RequestType" in event and "ResponseURL" in event else main(event, context)


def main(event, context):
    import boto3
    region = os.environ.get("AWS_REGION", "us-east-1")
    account = context.invoked_function_arn.split(":")[4]
    hub_region = os.environ["HUB_BUS_ARN"].split(":")[3] if os.environ.get("HUB_BUS_ARN") else region      # PutEvents goes to the hub's Region
    out = run(cw=boto3.client("cloudwatch", region_name=region), bedrock=boto3.client("bedrock", region_name=region),
              events=boto3.client("events", region_name=hub_region), account=account, region=region, dry_run=bool((event or {}).get("dry_run")))
    print(json.dumps({"event": "reconciled", "workloads": len(out["workloads"]), "plan": out["plan"], "notes": out["notes"], "inventory_sent": out["inventory_sent"]}))
    return out
