# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Incident lifecycle tests against moto-backed DynamoDB, S3, SES and SSM."""
import datetime as dt
import json

import boto3
import pytest
from moto import mock_aws

from tal_advisor import notify
from tal_advisor.classifier import Quotas
from tal_advisor.config import Config
from tal_advisor.handlers.incident_handler import Deps, process
from tal_advisor.store import Store
from tests.unit.test_core import BASE, build

R = "us-east-1"
SENDER, TO = "tal@example.com", "ops@example.com"
MODEL = "model-x"
T0 = dt.datetime(2030, 1, 1, 12, 0, tzinfo=dt.timezone.utc)


def alarm_event(name: str, state: str, model: str = MODEL, marker: bool = True) -> dict:
    desc = json.dumps({"tal": 1, "model_id": model, "kind": "x"}) if marker else "not ours"
    return {"source": "aws.cloudwatch", "detail": {"alarmName": name, "state": {"value": state}, "configuration": {"description": desc}}}


class FakeAdapter:
    def __init__(self, subject, state): self.subject, self.state = subject, state
    def fetch(self, s, e):
        from tal_advisor.signals import minute
        hi = minute(e.timestamp())
        import tests.unit.test_core as tc
        old = tc.HI
        tc.HI = hi
        try:
            return build({**BASE, **self.state["cur"]}, BASE)
        finally:
            tc.HI = old


@pytest.fixture
def env():
    with mock_aws():
        ddb, s3, ssm, ses = (boto3.client(n, region_name=R) for n in ("dynamodb", "s3", "ssm", "sesv2"))
        ddb.create_table(TableName="t", BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in ("PK", "SK", "GSI1PK", "GSI1SK")],
                         KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}, {"AttributeName": "SK", "KeyType": "RANGE"}],
                         GlobalSecondaryIndexes=[{"IndexName": "GSI1", "KeySchema": [{"AttributeName": "GSI1PK", "KeyType": "HASH"}, {"AttributeName": "GSI1SK", "KeyType": "RANGE"}],
                                                  "Projection": {"ProjectionType": "ALL"}}])
        s3.create_bucket(Bucket="tal-test-bucket")
        for a in (SENDER, TO):
            ses.create_email_identity(EmailIdentity=a)
        cfg = Config(prefix="p", region=R, table="t", bucket="tal-test-bucket", sender=SENDER, recipients_param="/p/recipients",
                     dashboards={"overview": "o", "investigation": "i"}, handler_log_group="/aws/lambda/h")
        notify.set_recipients(ssm, cfg.recipients_param, [TO])
        state = {"cur": {}}
        clock = {"now": T0}
        sent = []
        real_send = ses.send_email
        ses.send_email = lambda **kw: (sent.append(kw), real_send(**kw))[1]
        d = Deps(cfg, Store(ddb, s3, "t", "tal-test-bucket"), ssm, ses, lambda s: FakeAdapter(s, state), lambda s: Quotas(), now=lambda: clock["now"])
        yield d, state, clock, sent, ddb


def test_full_lifecycle(env):
    d, state, clock, sent, _ = env
    state["cur"] = {"throttles": 30, "requests": 400}
    out = process(alarm_event("a-thr", "ALARM"), d)
    assert out["action"] == "opened" and len(sent) == 1
    iid = out["incident_id"]
    assert "Incident:" in sent[0]["Content"]["Simple"]["Subject"]["Data"]
    assert d.store.get_report(iid, "open", "html").startswith("<!doctype html>")
    assert d.store.get(iid)["status"] == "OPEN"

    # a second alarm with the same diagnosis: no new email
    out2 = process(alarm_event("a-lat", "ALARM"), d)
    assert out2["action"] == "alarm_added" and len(sent) == 1
    # duplicate delivery of the first alarm does not open a second incident
    assert process(alarm_event("a-thr", "ALARM"), d)["incident_id"] == iid and len(d.store.list()) == 1

    # diagnosis changes -> update email
    state["cur"] = {"server_errors": 50, "requests": 100}
    assert process(alarm_event("a-5xx", "ALARM"), d)["action"] == "updated" and len(sent) == 2

    # recovery only when the last alarm clears
    state["cur"] = {}
    clock["now"] = T0 + dt.timedelta(minutes=25)
    assert process(alarm_event("a-thr", "OK"), d)["action"] == "alarm_cleared"
    assert process(alarm_event("a-lat", "OK"), d)["action"] == "alarm_cleared"
    rec = process(alarm_event("a-5xx", "OK"), d)
    assert rec["action"] == "recovered" and rec["duration_s"] == 25 * 60 and len(sent) == 3
    assert "Recovered" in sent[2]["Content"]["Simple"]["Subject"]["Data"]
    inc = d.store.get(iid)
    assert inc["status"] == "RECOVERED" and d.store.get_open(MODEL) is None

    # a new alarm after recovery is a new incident
    state["cur"] = {"throttles": 30, "requests": 400}
    assert process(alarm_event("a-thr", "ALARM"), d)["incident_id"] != iid


def test_foreign_alarm_and_insufficient_data_ignored(env):
    d, *_ = env
    assert process(alarm_event("x", "ALARM", marker=False), d)["action"] == "ignored"
    assert process(alarm_event("x", "INSUFFICIENT_DATA"), d)["action"] == "ignored"
    assert process(alarm_event("x", "OK"), d)["action"] == "ignored"      # OK with no open incident


def test_no_recipients_still_records_incident(env):
    d, state, _, sent, _ = env
    notify.set_recipients(d.ssm, d.cfg.recipients_param, [])
    state["cur"] = {"throttles": 30, "requests": 400}
    out = process(alarm_event("a", "ALARM"), d)
    assert out["action"] == "opened" and not sent and d.store.get(out["incident_id"])


def test_email_failure_is_recorded_not_raised(env):
    d, state, _, sent, _ = env
    notify.set_recipients(d.ssm, d.cfg.recipients_param, [TO, "unverified@example.com"])
    d.sesv2.send_email = lambda **kw: (_ for _ in ()).throw(RuntimeError("MessageRejected")) if kw["Destination"]["ToAddresses"][0] == "unverified@example.com" else sent.append(kw)
    state["cur"] = {"throttles": 30, "requests": 400}
    out = process(alarm_event("a", "ALARM"), d)
    assert out["email"]["sent"] == [TO] and "unverified@example.com" in out["email"]["failed"]


def test_test_email_action(env):
    d, _, _, sent, _ = env
    out = process({"action": "test_email"}, d)
    assert out["email"]["sent"] == [TO] and "TEST" in sent[0]["Content"]["Simple"]["Subject"]["Data"]


def test_logs_never_contain_full_recipient_addresses(env, capsys):
    d, state, _, sent, _ = env
    notify.set_recipients(d.ssm, d.cfg.recipients_param, [TO, "unverified@example.com"])
    d.sesv2.send_email = lambda **kw: (_ for _ in ()).throw(RuntimeError(f"MessageRejected: Email address is not verified: {kw['Destination']['ToAddresses'][0]}")) \
        if kw["Destination"]["ToAddresses"][0] == "unverified@example.com" else sent.append(kw)
    state["cur"] = {"throttles": 30, "requests": 400}
    process(alarm_event("a", "ALARM"), d)
    logged = capsys.readouterr().out
    assert TO not in logged and "unverified@example.com" not in logged
    email = next(json.loads(line) for line in logged.splitlines() if '"event": "email"' in line)
    assert email["sent"] == ["o***@example.com"] and list(email["failed"]) == ["u***@example.com"]
    assert "u***@example.com" in email["failed"]["u***@example.com"]       # the SES error text is redacted too


def test_mask_and_redact():
    assert notify.mask("jane.doe@example.com") == "j***@example.com" and notify.mask("not-an-address") == "***"
    assert notify.redact("failed for a@example.com and bb@example.org") == "failed for a***@example.com and b***@example.org"
