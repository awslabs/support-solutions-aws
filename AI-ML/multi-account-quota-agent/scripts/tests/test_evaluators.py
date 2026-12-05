# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from datetime import datetime, timedelta, timezone

from qs_verify import evaluators as ev

NOW = datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc)
SUB = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
ROLE = "arn:aws:iam::111122223333:role/MultiAccountQuotaAgentSpokeRole"


def test_session_prefix_is_qs_plus_twenty_sanitized_characters():
    assert ev.expected_session_prefix(SUB) == "qs-a1b2c3d4-e5f6-7890-a"
    assert ev.expected_session_prefix("user:name/x") == "qs-user-name-x"


def record(session_name, role=ROLE):
    return {"CloudTrailEvent": json.dumps({"requestParameters": {"roleArn": role, "roleSessionName": session_name}})}


def test_cloudtrail_match_needs_both_role_and_session_name():
    assert ev.cloudtrail_assume_role_matches(record("qs-a1b2c3d4-e5f6-7890-a"), SUB, ROLE)
    assert not ev.cloudtrail_assume_role_matches(record("qs-someone-else"), SUB, ROLE)
    assert not ev.cloudtrail_assume_role_matches(record("qs-a1b2c3d4-e5f6-7890-a", "arn:aws:iam::1:role/Other"), SUB, ROLE)
    assert not ev.cloudtrail_assume_role_matches({"CloudTrailEvent": "{}"}, SUB, ROLE)


def good_event(**overrides):
    event = {"pk": "REQ#corr-12345678", "action": "chat.query", "outcome": "success", "actor_sub": SUB,
             "event_id": "e1", "ts": "2026-10-09T12:00:00Z", "request_id": "r1", "source_ip": "198.51.100.7"}
    return {**event, **overrides}


def test_a_complete_event_has_no_problems():
    assert ev.event_problems(good_event(), sub=SUB, correlation_id="corr-12345678", action="chat.query", outcome="success") == []


def test_event_problems_name_each_defect():
    bad = good_event(action="other", outcome="error", actor_sub="x", pk="REQ#different", prompt="hello", source_ip="")
    problems = ev.event_problems(bad, sub=SUB, correlation_id="corr-12345678", action="chat.query", outcome="success")
    text = " | ".join(problems)
    for expected in ("action is", "outcome is", "actor_sub", "different correlation id", "missing source_ip", "raw prompt"):
        assert expected in text


def table(**overrides):
    base = {"StreamSpecification": {"StreamEnabled": True, "StreamViewType": "NEW_AND_OLD_IMAGES"},
            "GlobalSecondaryIndexes": [{"IndexName": "actor-time"}, {"IndexName": "corr"}],
            "DeletionProtectionEnabled": True}
    return {**base, **overrides}


PITR_ON = {"ContinuousBackupsDescription": {"PointInTimeRecoveryDescription": {"PointInTimeRecoveryStatus": "ENABLED"}}}


def test_audit_table_good_and_bad():
    assert ev.audit_table_problems(table(), PITR_ON) == []
    problems = ev.audit_table_problems(table(StreamSpecification={}, GlobalSecondaryIndexes=[], DeletionProtectionEnabled=False), {})
    assert len(problems) == 5


def simulation(**decisions):
    base = {"dynamodb:PutItem": "allowed", "dynamodb:Query": "allowed", "dynamodb:GetItem": "allowed",
            "dynamodb:UpdateItem": "explicitDeny", "dynamodb:DeleteItem": "explicitDeny", "dynamodb:BatchWriteItem": "explicitDeny"}
    return [{"EvalActionName": k, "EvalDecision": v} for k, v in {**base, **decisions}.items()]


def test_iam_simulation_requires_an_explicit_deny_not_just_a_missing_allow():
    assert ev.iam_simulation_problems(simulation()) == []
    implicit = ev.iam_simulation_problems(simulation(**{"dynamodb:UpdateItem": "implicitDeny"}))
    assert implicit == ["dynamodb:UpdateItem is not explicitly denied (implicitDeny)"]
    assert ev.iam_simulation_problems(simulation(**{"dynamodb:PutItem": "implicitDeny"}))[0].startswith("dynamodb:PutItem is not allowed")


def test_object_lock_good_and_bad():
    head = {"ObjectLockMode": "GOVERNANCE", "ObjectLockRetainUntilDate": NOW + timedelta(days=400)}
    config = {"ObjectLockConfiguration": {"ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 400}}}}
    assert ev.object_lock_problems(head, config, NOW) == []
    problems = ev.object_lock_problems({"ObjectLockRetainUntilDate": NOW - timedelta(days=1)}, {}, NOW)
    assert len(problems) == 4


def test_guardrail_must_be_published_with_prompt_attack_input():
    ok = {"version": "3", "contentPolicy": {"filters": [{"type": "PROMPT_ATTACK", "inputStrength": "HIGH", "outputStrength": "NONE"}]}}
    assert ev.guardrail_problems(ok) == []
    assert "DRAFT" in ev.guardrail_problems({**ok, "version": "DRAFT"})[0]
    assert "missing" in ev.guardrail_problems({"version": "1", "contentPolicy": {"filters": []}})[0]
    weak = {"version": "1", "contentPolicy": {"filters": [{"type": "PROMPT_ATTACK", "inputStrength": "NONE"}]}}
    assert "NONE" in ev.guardrail_problems(weak)[0]


def test_log_group_needs_retention_and_a_key():
    assert ev.log_group_problems({"logGroupName": "g", "retentionInDays": 30, "kmsKeyId": "arn"}) == []
    assert len(ev.log_group_problems({"logGroupName": "g"})) == 2


def test_cors_problems():
    good = {"access-control-allow-origin": "https://app.example", "access-control-expose-headers": "X-Correlation-Id"}
    assert ev.cors_problems(good, "https://app.example") == []
    assert len(ev.cors_problems({"access-control-allow-origin": "*"}, "https://app.example")) == 2


def test_coverage_verdict():
    assert ev.coverage_verdict(200, 12.0, {}) is None
    assert ev.coverage_verdict(200, 29.0, {"partial": True, "message": "stopped early"}) is None
    assert "partial" in ev.coverage_verdict(200, 29.0, {"partial": True})
    assert "partial" in ev.coverage_verdict(200, 29.0, {"status": "completed"})
    assert "HTTP 504" in ev.coverage_verdict(504, 29.0, None)
