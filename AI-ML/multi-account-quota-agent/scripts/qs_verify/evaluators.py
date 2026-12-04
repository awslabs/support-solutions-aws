# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pure judgement functions: describe a deployed setting, return the list of problems (empty = good)."""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

SESSION_NAME_CHARS = re.compile(r"[^A-Za-z0-9+=,.@-]")
DENIED_AUDIT_ACTIONS = ("dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem")
ALLOWED_AUDIT_ACTIONS = ("dynamodb:PutItem", "dynamodb:Query", "dynamodb:GetItem")


def expected_session_prefix(sub: str) -> str:
    """The role session name the hub builds for an actor: ``qs-`` plus 20 sanitized characters of the sub."""
    return "qs-" + SESSION_NAME_CHARS.sub("-", sub)[:20]


def cloudtrail_assume_role_matches(event: Dict[str, Any], sub: str, role_arn: str) -> bool:
    """True when a CloudTrail record is the hub assuming ``role_arn`` on behalf of ``sub``."""
    detail = event.get("CloudTrailEvent")
    record = json.loads(detail) if isinstance(detail, str) else detail or {}
    params = record.get("requestParameters") or {}
    return (params.get("roleArn") == role_arn
            and str(params.get("roleSessionName", "")).startswith(expected_session_prefix(sub)))


def event_problems(event: Dict[str, Any], *, sub: str, correlation_id: str, action: str, outcome: Optional[str] = None) -> List[str]:
    """What is wrong with one audit record (identity and correlation on every record)."""
    problems = []
    if event.get("action") != action:
        problems.append(f"action is {event.get('action')!r}, expected {action!r}")
    if outcome and event.get("outcome") != outcome:
        problems.append(f"outcome is {event.get('outcome')!r}, expected {outcome!r}")
    if event.get("actor_sub") != sub:
        problems.append("actor_sub does not match the caller's Cognito sub")
    if event.get("pk") and event["pk"] != f"REQ#{correlation_id}":
        problems.append("record is filed under a different correlation id")
    for required in ("event_id", "ts", "request_id", "source_ip"):
        if not event.get(required):
            problems.append(f"missing {required}")
    for forbidden in ("prompt", "response"):
        if forbidden in event:
            problems.append(f"raw {forbidden} text is stored")
    return problems


def audit_table_problems(table: Dict[str, Any], backups: Dict[str, Any]) -> List[str]:
    problems = []
    stream = table.get("StreamSpecification") or {}
    if not stream.get("StreamEnabled") or stream.get("StreamViewType") != "NEW_AND_OLD_IMAGES":
        problems.append("stream is not enabled with NEW_AND_OLD_IMAGES")
    indexes = {g["IndexName"] for g in table.get("GlobalSecondaryIndexes", [])}
    for name in ("actor-time", "corr"):
        if name not in indexes:
            problems.append(f"index {name} is missing")
    if not table.get("DeletionProtectionEnabled"):
        problems.append("deletion protection is off")
    pitr = (backups.get("ContinuousBackupsDescription", {}).get("PointInTimeRecoveryDescription", {}))
    if pitr.get("PointInTimeRecoveryStatus") != "ENABLED":
        problems.append("point-in-time recovery is off")
    return problems


def iam_simulation_problems(results: List[Dict[str, Any]]) -> List[str]:
    """``results`` are EvaluationResults from iam:SimulatePrincipalPolicy for the agent role on the audit table."""
    decisions = {r["EvalActionName"]: r["EvalDecision"] for r in results}
    problems = [f"{a} is not explicitly denied ({decisions.get(a, 'not evaluated')})" for a in DENIED_AUDIT_ACTIONS
                if decisions.get(a) != "explicitDeny"]
    problems += [f"{a} is not allowed ({decisions.get(a, 'not evaluated')})" for a in ALLOWED_AUDIT_ACTIONS
                 if decisions.get(a) != "allowed"]
    return problems


def object_lock_problems(head: Dict[str, Any], default_retention: Dict[str, Any], now: Optional[datetime] = None) -> List[str]:
    now = now or datetime.now(timezone.utc)
    problems = []
    if head.get("ObjectLockMode") not in ("GOVERNANCE", "COMPLIANCE"):
        problems.append("archive object has no Object Lock retention mode")
    retain_until = head.get("ObjectLockRetainUntilDate")
    if not retain_until or retain_until <= now:
        problems.append("archive object retention date is missing or in the past")
    rule = (default_retention.get("ObjectLockConfiguration") or {}).get("Rule", {}).get("DefaultRetention", {})
    if default_retention.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") != "Enabled":
        problems.append("bucket Object Lock is not enabled")
    if not (rule.get("Days") or rule.get("Years")):
        problems.append("bucket has no default retention period")
    return problems


def guardrail_problems(guardrail: Dict[str, Any]) -> List[str]:
    problems = []
    if guardrail.get("version") in (None, "DRAFT"):
        problems.append("the agent uses the DRAFT guardrail, not a published version")
    filters = {f["type"]: f for f in guardrail.get("contentPolicy", {}).get("filters", [])}
    attack = filters.get("PROMPT_ATTACK")
    if not attack:
        problems.append("PROMPT_ATTACK filter is missing")
    elif attack.get("inputStrength") in (None, "NONE"):
        problems.append("PROMPT_ATTACK input strength is NONE")
    return problems


def log_group_problems(group: Dict[str, Any]) -> List[str]:
    name = group.get("logGroupName", "?")
    problems = []
    if not group.get("retentionInDays"):
        problems.append(f"{name}: no retention (logs never expire)")
    if not group.get("kmsKeyId"):
        problems.append(f"{name}: not encrypted with a customer managed key")
    return problems


def cors_problems(headers: Dict[str, str], origin: str) -> List[str]:
    """``headers`` have lower-case names. A 401 from API Gateway must still let the browser read it."""
    problems = []
    allowed = headers.get("access-control-allow-origin")
    if allowed != origin:
        problems.append(f"Access-Control-Allow-Origin is {allowed!r}, expected {origin!r}")
    if "x-correlation-id" not in headers.get("access-control-expose-headers", "").lower():
        problems.append("Access-Control-Expose-Headers does not expose X-Correlation-Id")
    return problems


def coverage_verdict(status: int, elapsed_s: float, body: Any, limit_s: float = 25.0) -> Optional[str]:
    """None when a catalog-wide pipeline is acceptable: fast, or partial with a clear message."""
    if status != 200 or not isinstance(body, dict):
        return f"pipeline over the default catalog returned HTTP {status}"
    if elapsed_s <= limit_s:
        return None
    message = str(body.get("message") or body.get("warning") or "")
    partial = body.get("partial") is True or str(body.get("status", "")).lower() == "partial"
    if partial and message:
        return None
    return f"took {elapsed_s:.1f}s (limit {limit_s:.0f}s) and did not report a partial result with a message"
