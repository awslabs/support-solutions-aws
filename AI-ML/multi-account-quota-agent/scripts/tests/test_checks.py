# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The checks run against an in-memory fake of the API and moto tables, so their judgement is tested offline."""

import json
from typing import Callable, Dict, Optional

import boto3
import pytest
from moto import mock_aws

from qs_verify import checks_core as core
from qs_verify import checks_tier2 as t2
from qs_verify.cognito import TestUser, TestUsers
from qs_verify.context import Ctx, Settings, pick_spoke_role_arn
from qs_verify.framework import CheckFailed, CheckPending, CheckSkipped
from qs_verify.http import Api, ApiResponse, extract_list

ORIGIN = "https://app.example"
HUB = "111122223333"
ROLE = f"arn:aws:iam::{HUB}:role/MultiAccountQuotaAgentSpokeRole"
OUTPUTS = {"StateTableName": "state", "AuditTableName": "audit", "AgentFunctionName": "fn", "FrontendUrl": ORIGIN}


def reply(status=200, body=None, headers=None):
    return ApiResponse(status, {k.lower(): v for k, v in (headers or {}).items()}, body,
                       json.dumps(body) if body is not None else "", 0.1)


class FakeApi:
    """Routes ``METHOD path`` to a handler(token_role, json_body, params, correlation_id) -> ApiResponse."""

    def __init__(self):
        self.routes: Dict[str, Callable] = {}
        self.calls = []
        self.tokens: Dict[str, str] = {}

    def call(self, method, path, token=None, json_body=None, params=None, correlation_id=None, headers=None):
        role = next((r for r, t in self.tokens.items() if t == token), None)
        self.calls.append((method, path, role, json_body))
        key = f"{method} {path.split('?')[0]}"
        handler = self.routes.get(key) or next((h for k, h in self.routes.items() if key.startswith(k.rstrip('*')) and k.endswith('*')), None)
        if handler is None:
            return reply(404, {"error": "not found"})
        return handler(role, json_body, params or {}, correlation_id)


class FakeAudit:
    def __init__(self):
        self.events: Dict[tuple, dict] = {}
        self.any_correlation: Dict[str, dict] = {}   # action -> fields, answered for every correlation id

    def add(self, correlation_id, action, **fields):
        self.events[(correlation_id, action)] = {"pk": f"REQ#{correlation_id}", "action": action, "event_id": f"e-{action}",
                                                 "ts": "t", "request_id": "r", "source_ip": "198.51.100.1", **fields}

    def wait_for(self, correlation_id, action, timeout_s=5.0):
        if action in self.any_correlation:
            self.add(correlation_id, action, **self.any_correlation[action])
        return self.events.get((correlation_id, action))


def make_ctx(api: Optional[FakeApi] = None, **settings):
    api = api or FakeApi()
    users = TestUsers(None, "pool", "client", "run")
    for role in ("viewer_a", "viewer_b", "approver", "capped"):
        users.users[role] = TestUser(role, f"{role}@example.com", f"sub-{role}", f"token-{role}", [])
        api.tokens[role] = f"token-{role}"
    base = dict(stack="s", region="us-east-1", outputs=dict(OUTPUTS), origin=ORIGIN, hub_account_id=HUB,
                spoke_stack="s-spoke-demo", spoke_role_arn=ROLE)
    ctx = Ctx(settings=Settings(**{**base, **settings}), session=None, api=api, users=users, audit=FakeAudit(), run_id="abc12345")
    return ctx


def state_table():
    dynamodb = boto3.client("dynamodb", region_name="us-east-1")
    dynamodb.create_table(TableName="state", BillingMode="PAY_PER_REQUEST",
                          AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
                          KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
    return dynamodb


# --- API surface ---------------------------------------------------------------------------------

def cors_headers(origin=ORIGIN):
    return {"Access-Control-Allow-Origin": origin, "Access-Control-Expose-Headers": "X-Correlation-Id"}


def test_cors_on_401_passes_when_headers_are_present_and_fails_when_missing():
    ctx = make_ctx()
    ctx.api.routes["GET /pipeline/runs"] = lambda *a: reply(401, {"message": "Unauthorized"}, cors_headers())
    assert "401" in core.cors_on_401(ctx)["detail"]
    ctx.api.routes["GET /pipeline/runs"] = lambda *a: reply(401, {"message": "Unauthorized"})
    with pytest.raises(CheckFailed, match="Access-Control-Allow-Origin"):
        core.cors_on_401(ctx)


def test_cors_on_401_is_skipped_without_a_frontend_origin():
    with pytest.raises(CheckSkipped):
        core.cors_on_401(make_ctx(origin=""))


def echo_correlation(role, body, params, cid):
    return reply(200, {"runs": [], "correlation_id": cid}, {"X-Correlation-Id": cid})


def test_correlation_id_is_echoed_and_invalid_ids_are_replaced():
    ctx = make_ctx()

    def handler(role, body, params, cid):
        used = cid if cid != "bad id!" else "generated-0000-1111"
        return reply(200, {"correlation_id": used}, {"X-Correlation-Id": used})

    ctx.api.routes["GET /pipeline/runs"] = handler
    assert core.correlation_id(ctx)["detail"]


def test_correlation_id_fails_when_the_body_lacks_it():
    ctx = make_ctx()
    ctx.api.routes["GET /pipeline/runs"] = lambda role, body, params, cid: reply(200, {}, {"X-Correlation-Id": cid})
    with pytest.raises(CheckFailed, match="not echoed"):
        core.correlation_id(ctx)


# --- Session isolation -------------------------------------------------------------------------

class SessionBackend:
    """A fake agent: remembers a codeword per (sub, session) and mirrors the session item into DynamoDB."""

    def __init__(self, dynamodb, leaky=False, forgetful=False, keeps_after_clear=False):
        self.dynamodb, self.leaky, self.forgetful, self.keeps = dynamodb, leaky, forgetful, keeps_after_clear
        self.memory: Dict[tuple, str] = {}

    def key(self, role, sid):
        return {"pk": {"S": f"USER#sub-{role}"}, "sk": {"S": f"SESSION#{sid}"}}

    def query(self, role, body, params, cid):
        sid, message = body["session_id"], body["message"]
        owner = "viewer_a" if self.leaky else role
        if "project code name is" in message:
            self.memory[(role, sid)] = message.split("code name is ")[1].split(".")[0]
        self.dynamodb.put_item(TableName="state", Item={**self.key(role, sid), "messages": {"S": "[]"}})
        known = None if self.forgetful else self.memory.get((owner, sid))
        return reply(200, {"response": known or "NONE", "correlation_id": cid})

    def clear(self, role, body, params, cid):
        sid = params.get("sid")
        if not self.keeps:
            self.dynamodb.delete_item(TableName="state", Key=self.key(role, sid))
        self.memory.pop((role, sid), None)
        return reply(204)


def wire_sessions(ctx, backend):
    ctx.api.routes["POST /query"] = backend.query
    ctx.api.routes["DELETE /session/*"] = lambda role, body, params, cid: backend.clear(
        role, body, {"sid": f"qs-verify-{ctx.run_id}-session"}, cid)
    ctx._clients["dynamodb"] = backend.dynamodb


@mock_aws
def test_session_isolation_passes_for_an_isolated_backend():
    ctx = make_ctx()
    wire_sessions(ctx, SessionBackend(state_table()))
    assert "forgot" in core.session_isolation(ctx)["detail"]
    assert ctx.state["codeword"] == "MANGO-ABC12345"


@mock_aws
def test_session_isolation_fails_when_user_b_reads_user_a():
    ctx = make_ctx()
    wire_sessions(ctx, SessionBackend(state_table(), leaky=True))
    with pytest.raises(CheckFailed, match="user B received"):
        core.session_isolation(ctx)


@mock_aws
def test_session_isolation_fails_when_clear_chat_leaves_the_server_item():
    ctx = make_ctx()
    wire_sessions(ctx, SessionBackend(state_table(), keeps_after_clear=True))
    with pytest.raises(CheckFailed, match="left the server session item"):
        core.session_isolation(ctx)


@mock_aws
def test_session_isolation_rejects_a_run_whose_positive_control_failed():
    ctx = make_ctx()
    wire_sessions(ctx, SessionBackend(state_table(), forgetful=True))
    with pytest.raises(CheckFailed, match="control failed"):
        core.session_isolation(ctx)


# --- Audit and caps ------------------------------------------------------------------------------

def test_assert_events_checks_presence_and_identity():
    ctx = make_ctx()
    ctx.audit.add("c-1", "pipeline.started", outcome="success", actor_sub="sub-viewer_a")
    record = {"correlation_id": "c-1", "sub": "sub-viewer_a"}
    assert "pipeline.started" in core.assert_events(ctx, record, {"pipeline.started": "success"})["detail"]
    with pytest.raises(CheckFailed, match="no pipeline.completed"):
        core.assert_events(ctx, record, {"pipeline.completed": "success"})
    ctx.audit.add("c-1", "pipeline.completed", outcome="success", actor_sub="someone-else")
    with pytest.raises(CheckFailed, match="actor_sub"):
        core.assert_events(ctx, record, {"pipeline.completed": "success"})
    assert ctx.state["event_ids"] == ["e-pipeline.started"]


@mock_aws
def test_daily_cap_sets_and_removes_the_usage_item_and_expects_a_429():
    dynamodb = state_table()
    ctx = make_ctx()
    ctx._clients["dynamodb"] = dynamodb

    def query(role, body, params, cid):
        usage = dynamodb.scan(TableName="state")["Items"]
        assert usage and usage[0]["pk"]["S"] == "USAGE#sub-capped"
        ctx.audit.add(cid, "limits.rate_limited", outcome="rate_limited", actor_sub="sub-capped")
        return reply(429, {"error": "daily_limit", "limit": 200, "used": 1000000, "resets_at": "2026-10-10T00:00:00Z",
                           "correlation_id": cid})

    ctx.api.routes["POST /query"] = query
    assert "429" in core.daily_cap(ctx)["detail"]
    assert dynamodb.scan(TableName="state")["Items"] == []


@mock_aws
def test_daily_cap_fails_and_still_cleans_up_when_the_api_answers_200():
    dynamodb = state_table()
    ctx = make_ctx()
    ctx._clients["dynamodb"] = dynamodb
    ctx.api.routes["POST /query"] = lambda role, body, params, cid: reply(200, {"response": "OK"})
    with pytest.raises(CheckFailed, match="HTTP 200"):
        core.daily_cap(ctx)
    assert dynamodb.scan(TableName="state")["Items"] == []


def test_pipeline_run_checks_ownership_of_listing_and_status():
    ctx = make_ctx()
    run = {"pipeline_id": "p-1234567890"}

    def pipeline(role, body, params, cid):
        return reply(200, {**run, "correlation_id": cid})

    def runs(role, body, params, cid):
        return reply(200, {"runs": [run] if role == "viewer_a" else [], "correlation_id": cid})

    def status(role, body, params, cid):
        return reply(200, {"steps": [1]}) if role in ("viewer_a", "approver") else reply(404, {"error": "not found"})

    ctx.api.routes.update({"POST /pipeline": pipeline, "GET /pipeline/runs": runs, "GET /pipeline/status": status})
    assert core.pipeline_run(ctx)["pipeline_id"] == "p-1234567890"
    ctx.api.routes["GET /pipeline/runs"] = lambda role, *a: reply(200, {"runs": [run]})
    with pytest.raises(CheckFailed, match="another user's /pipeline/runs"):
        core.pipeline_run(ctx)


def test_events_authorization_denies_other_users():
    ctx = make_ctx()
    ctx.state["pipeline"] = {"correlation_id": "owner-cid-1234", "pipeline_id": "p", "sub": "sub-viewer_a"}

    def events(role, body, params, cid):
        if role == "viewer_b":
            return reply(403, {"error": "forbidden"})
        return reply(200, {"events": [{"action": "pipeline.started"}]})

    ctx.api.routes["GET /audit/events"] = events
    ctx.audit.any_correlation["audit.read"] = {"outcome": "success", "actor_sub": "sub-viewer_a"}
    assert "audit.read" in core.events_authorization(ctx)["detail"]
    ctx.api.routes["GET /audit/events"] = lambda role, *a: reply(200, {"events": [{"action": "x"}]})
    with pytest.raises(CheckFailed, match="another user can read"):
        core.events_authorization(ctx)


# --- Multi-account -------------------------------------------------------------------------------

class AccountsBackend:
    def __init__(self, verify_ok=True):
        self.registered: Optional[dict] = None
        self.verify_ok = verify_ok

    def accounts(self, role, body, params, cid):
        hub = [{"account_id": "self", "alias": "This account", "is_hub": True}]   # the API addresses the hub as "self"
        visible = self.registered and (role == "approver")
        return reply(200, {"accounts": hub + ([self.registered] if visible else [])})

    def put(self, role, body, params, cid):
        if role != "approver":
            return reply(403, {"error": "forbidden"})
        self.registered = {"account_id": HUB, "alias": body["alias"], "is_hub": False}
        self.last_registration = body
        return reply(200, {"external_id": body.get("external_id", "ext-1"), "deploy_command": "aws cloudformation deploy ...",
                           "verify": {"status": "active" if self.verify_ok else "error"}})

    def verify(self, role, body, params, cid):
        if not self.registered:
            return reply(404, {"error": "not found"})
        return reply(200, {"status": "active"})

    def delete(self, role, body, params, cid):
        self.registered = None
        return reply(204)


def wire_accounts(ctx, backend):
    ctx.api.routes.update({"GET /accounts": backend.accounts, "PUT /accounts/*": backend.put,
                           "POST /accounts/*": backend.verify, "DELETE /accounts/*": backend.delete})


def test_register_visibility_and_remove_flow():
    ctx = make_ctx()
    backend = AccountsBackend()
    wire_accounts(ctx, backend)
    assert "verified" in t2.register_and_verify(ctx)["detail"]
    assert ctx.state["registered"]["alias"] == "verify-abc12345"
    ctx.api.routes["POST /pipeline"] = lambda role, body, params, cid: (
        reply(404, {"error": "unknown account"}) if body["accounts"] == [t2.UNREGISTERED_ACCOUNT_ID] else reply(200, {"status": "completed"}))
    assert "approver only" in t2.visibility(ctx)["detail"]
    assert t2.pipeline_and_compare(ctx)["detail"]

    class FakeSsm:
        def get_parameter(self, Name):
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "ParameterNotFound", "Message": "x"}}, "GetParameter")

    ctx._clients["ssm"] = FakeSsm()
    ctx.state["lambda_config"] = {"Environment": {"Variables": {"SSM_PREFIX": "/multi-account-quota-agent/s"}}}
    assert "secret deleted" in t2.remove_revokes(ctx)["detail"]
    assert "registered" not in ctx.state


def test_register_sends_the_external_id_the_spoke_stack_was_deployed_with():
    ctx = make_ctx(spoke_external_id="0123456789abcdef0123456789abcdef")
    backend = AccountsBackend()
    wire_accounts(ctx, backend)
    t2.register_and_verify(ctx)
    assert backend.last_registration["external_id"] == "0123456789abcdef0123456789abcdef"
    assert backend.last_registration["role_arn"] == ROLE


def test_register_leaves_the_external_id_to_the_hub_when_none_is_given():
    ctx = make_ctx()
    backend = AccountsBackend()
    wire_accounts(ctx, backend)
    t2.register_and_verify(ctx)
    assert "external_id" not in backend.last_registration


def test_register_updates_the_spoke_stack_when_verification_fails_at_first():
    ctx = make_ctx()
    backend = AccountsBackend(verify_ok=False)
    wire_accounts(ctx, backend)
    updates = []

    class FakeCloudFormation:
        def describe_stacks(self, StackName):
            return {"Stacks": [{"Parameters": [{"ParameterKey": "ExternalId"}, {"ParameterKey": "HubAccountId"}]}]}

        def update_stack(self, **kwargs):
            updates.append(kwargs["Parameters"])

        def get_waiter(self, name):
            return type("W", (), {"wait": staticmethod(lambda **kw: None)})

    ctx._clients["cloudformation"] = FakeCloudFormation()
    t2.register_and_verify(ctx)
    assert updates == [[{"ParameterKey": "ExternalId", "ParameterValue": "ext-1"},
                        {"ParameterKey": "HubAccountId", "UsePreviousValue": True}]]


def test_register_does_not_touch_the_stack_with_no_update_spoke():
    ctx = make_ctx(update_spoke=False)
    wire_accounts(ctx, AccountsBackend(verify_ok=False))
    with pytest.raises(CheckFailed, match="--no-update-spoke"):
        t2.register_and_verify(ctx)


def test_register_refuses_to_clobber_an_existing_registration():
    ctx = make_ctx()
    backend = AccountsBackend()
    backend.registered = {"account_id": HUB, "alias": "demo", "is_hub": False}
    wire_accounts(ctx, backend)
    with pytest.raises(CheckFailed, match="already registered"):
        t2.register_and_verify(ctx)


def test_multi_account_checks_skip_without_a_spoke_role():
    with pytest.raises(CheckSkipped, match="spoke demo role"):
        t2.register_and_verify(make_ctx(spoke_role_arn=""))


def test_a_spoke_role_in_another_account_is_skipped_and_nothing_is_registered():
    """The checks register the hub account itself, and the API refuses a role of another account, so the check says so and calls nothing."""
    for role in ("arn:aws:iam::444455556666:role/MultiAccountQuotaAgentSpokeRole", "MultiAccountQuotaAgentSpokeRole"):
        ctx = make_ctx(spoke_role_arn=role)
        with pytest.raises(CheckSkipped, match="not in the hub account"):
            t2.register_and_verify(ctx)
        assert not ctx.api.calls


def test_pick_spoke_role_arn():
    assert pick_spoke_role_arn({"RoleArn": ROLE, "Other": "x"}) == ROLE
    assert pick_spoke_role_arn({"A": ROLE, "B": ROLE.replace("Spoke", "Other")}) is None
    assert pick_spoke_role_arn({}, "arn:aws:iam::1:role/x") == "arn:aws:iam::1:role/x"


# --- Plug-ins, coverage ------------------------------------------------------------------------

def test_plugin_listing_requires_bedrock_usage_and_hides_secrets():
    ctx = make_ctx()
    entry = {"id": "bedrock_usage", "version": "1", "enabled": True, "healthy": True}
    ctx.api.routes["GET /plugins"] = lambda *a: reply(200, {"plugins": [entry]})
    assert "1 plug-ins" in t2.plugins_listing(ctx)["detail"]
    ctx.api.routes["GET /plugins"] = lambda *a: reply(200, {"plugins": [{**entry, "settings": {"url": "https://hooks.slack.com/services/T/B/x"}}]})
    with pytest.raises(CheckFailed, match="webhook"):
        t2.plugins_listing(ctx)
    ctx.api.routes["GET /plugins"] = lambda *a: reply(200, {"plugins": [{"id": "sns_notifier", "version": "1", "enabled": True, "healthy": True}]})
    with pytest.raises(CheckFailed, match="bedrock_usage is not listed"):
        t2.plugins_listing(ctx)


def test_bedrock_usage_report_must_carry_the_plugin_source():
    ctx = make_ctx()
    ctx.api.routes["POST /pipeline"] = lambda *a: reply(200, {"steps": {"detect": {"quotas": [{"usage_source": "bedrock_cloudwatch"}]}}})
    assert t2.bedrock_usage(ctx)["detail"]
    ctx.api.routes["POST /pipeline"] = lambda *a: reply(200, {"steps": {"detect": {"quotas": []}}})
    with pytest.raises(CheckFailed, match="no Bedrock quota carries usage"):
        t2.bedrock_usage(ctx)


def test_catalog_pipeline_needs_twenty_defaults_and_a_timely_or_partial_answer():
    ctx = make_ctx()
    services = [{"code": f"s{i}", "default": True} for i in range(20)]
    ctx.api.routes["GET /catalog"] = lambda *a: reply(200, {"services": services})
    ctx.api.routes["POST /pipeline"] = lambda *a: reply(200, {"status": "completed"})
    assert "20 default services" in t2.catalog_pipeline(ctx)["detail"]
    ctx.api.routes["GET /catalog"] = lambda *a: reply(200, {"services": services[:5]})
    with pytest.raises(CheckFailed, match="only 5 default services"):
        t2.catalog_pipeline(ctx)


# --- HTTP helpers ------------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status, text, headers):
        self.status_code, self.text, self.headers = status, text, headers

    def json(self):
        return json.loads(self.text)


class FakeSession:
    def __init__(self, response):
        self.response, self.sent = response, None

    def request(self, method, url, **kwargs):
        self.sent = (method, url, kwargs)
        return self.response


def test_api_call_sends_token_origin_and_correlation_id_and_lowercases_headers():
    session = FakeSession(FakeResponse(200, '{"correlation_id": "c1"}', {"X-Correlation-Id": "c1"}))
    api = Api("https://api.example/prod/", ORIGIN, session)
    response = api.call("GET", "/x", "tok", correlation_id="c1")
    method, url, kwargs = session.sent
    assert (method, url) == ("GET", "https://api.example/prod/x")
    assert kwargs["headers"]["Authorization"] == "tok" and kwargs["headers"]["Origin"] == ORIGIN
    assert kwargs["headers"]["X-Correlation-Id"] == "c1"
    assert response.correlation_header == "c1" and response.correlation_body == "c1"


def test_api_call_tolerates_a_non_json_body():
    response = Api("https://api.example", session=FakeSession(FakeResponse(502, "<html>", {}))).call("GET", "/x")
    assert response.status == 502 and response.body is None


def test_extract_list_accepts_bare_lists_and_keyed_lists():
    assert extract_list([1], "a") == [1]
    assert extract_list({"items": [2]}, "runs", "items") == [2]
    assert extract_list({"runs": "no"}, "runs") == []
    assert extract_list(None, "runs") == []


# --- alarm_action_succeeds: the alert topic must let CloudWatch publish ---------------------------------------------------------------------

TOPIC = "arn:aws:sns:us-east-1:111122223333:s-alerts"


class AlarmClients:
    """Fake CloudFormation and CloudWatch: one alarm of the stack that notifies the topic, and the action history CloudWatch would write."""

    def __init__(self, history_text, state="OK"):
        self.history_text, self.state, self.set_calls = history_text, state, []

    def get_paginator(self, name):
        assert name == "list_stack_resources"
        return type("P", (), {"paginate": staticmethod(lambda StackName: [{"StackResourceSummaries": [
            {"ResourceType": "AWS::CloudWatch::Alarm", "PhysicalResourceId": "other"},
            {"ResourceType": "AWS::CloudWatch::Alarm", "PhysicalResourceId": "agent-errors"},
            {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": "fn"}]}])})

    def describe_alarms(self, AlarmNames):
        return {"MetricAlarms": [{"AlarmName": "other", "AlarmActions": [], "StateValue": "OK"},
                                 {"AlarmName": "agent-errors", "AlarmActions": [TOPIC], "StateValue": self.state}]}

    def set_alarm_state(self, AlarmName, StateValue, StateReason):
        self.set_calls.append((AlarmName, StateValue))

    def describe_alarm_history(self, AlarmName, HistoryItemType, StartDate):
        return {"AlarmHistoryItems": [{"HistorySummary": self.history_text}] if self.history_text else []}


def alarm_ctx(history_text, enabled=True, state="OK"):
    ctx = make_ctx(outputs={**OUTPUTS, "AlertTopicArn": TOPIC}, test_alarm_notification=enabled)
    fake = AlarmClients(history_text, state)
    ctx._clients["cloudformation"] = fake
    ctx._clients["cloudwatch"] = fake
    return ctx, fake


def test_alarm_action_is_skipped_unless_requested_because_it_notifies_the_subscribers():
    ctx, fake = alarm_ctx("Successfully executed action", enabled=False)
    with pytest.raises(CheckSkipped, match="--test-alarm-notification"):
        core.alarm_action_succeeds(ctx)
    assert fake.set_calls == []


def test_alarm_action_passes_on_a_successful_action_and_puts_the_alarm_back(monkeypatch):
    monkeypatch.setattr(core, "poll", lambda fn, *a, **k: fn())
    ctx, fake = alarm_ctx("Successfully executed action arn:aws:sns:us-east-1:111122223333:s-alerts")
    assert "agent-errors" in core.alarm_action_succeeds(ctx)["detail"]
    assert fake.set_calls == [("agent-errors", "ALARM")]
    for cleanup in ctx.cleanups:
        cleanup()
    assert fake.set_calls[-1] == ("agent-errors", "OK")


def test_alarm_action_fails_when_cloudwatch_could_not_publish(monkeypatch):
    """A defect seen on a real deployment: the topic policy had replaced the SNS default and CloudWatch was not allowed to publish."""
    monkeypatch.setattr(core, "poll", lambda fn, *a, **k: fn())
    ctx, _ = alarm_ctx("Failed to execute action arn:aws:sns:us-east-1:111122223333:s-alerts")
    with pytest.raises(CheckFailed, match="AllowCloudWatchAlarmsToPublish"):
        core.alarm_action_succeeds(ctx)


def test_alarm_action_is_pending_while_cloudwatch_has_written_no_history_and_fails_without_an_alarm_on_the_topic(monkeypatch):
    monkeypatch.setattr(core, "poll", lambda fn, *a, **k: fn())
    ctx, _ = alarm_ctx("")
    with pytest.raises(CheckPending):
        core.alarm_action_succeeds(ctx)
    ctx, fake = alarm_ctx("Successfully executed action")
    fake.describe_alarms = lambda AlarmNames: {"MetricAlarms": [{"AlarmName": "x", "AlarmActions": [], "StateValue": "OK"}]}
    with pytest.raises(CheckFailed, match="alert topic as its alarm action"):
        core.alarm_action_succeeds(ctx)
