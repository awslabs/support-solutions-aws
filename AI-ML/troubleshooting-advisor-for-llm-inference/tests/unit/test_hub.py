# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Hub side of hub and spoke: remote accounts and Regions, inventories, workload state, fleet tools."""
import datetime as dt
import json

import pytest

from tal_advisor.classifier import Quotas
from tal_advisor.fleet import Fleet
from tal_advisor.handlers.incident_handler import process
from tal_advisor.mcp_server.toolbox import ToolBox
from tal_advisor.config import Config
from tal_advisor.scope import RemoteAccess, Target, partition_of, target_from_event
from tests.unit.test_handler import FakeAdapter, T0, alarm_event, env  # noqa: F401  (env fixture)

# account ids built from digits so no real-looking account id appears in the source
SP, A2, A3, A4, A5 = ("9" * 12, "2" * 12, "3" * 12, "4" * 12, "5" * 12)

HUB, SPOKE = "123456789012", f"{SP}"


class FakeSts:
    def __init__(self): self.calls = []
    def assume_role(self, RoleArn, RoleSessionName, DurationSeconds):
        self.calls.append(RoleArn)
        return {"Credentials": {"AccessKeyId": "a", "SecretAccessKey": "s", "SessionToken": "t", "Expiration": T0 + dt.timedelta(hours=1)}}


@pytest.fixture
def hub(env):  # noqa: F811
    d, state, clock, sent, ddb = env
    d.cfg.account, d.cfg.reader_role = HUB, "p-reader"
    d.fleet = Fleet(ddb, "t")
    sts, built = FakeSts(), []
    d.remote = RemoteAccess(d.cfg, sts, lambda creds, region: (built.append((creds["AccessKeyId"], region)) or ("cw-remote", "sq-remote")), now=lambda: clock["now"])
    d.adapter_builder = lambda cw, model: FakeAdapter(f"remote:{model}", state)
    d.quotas_builder = lambda sq, model: Quotas()
    return d, state, clock, sent, sts, built


def remote_event(name, state_, model="model-x", account=SPOKE, region="eu-west-1", **marker):
    e = alarm_event(name, state_, model)
    desc = json.loads(e["detail"]["configuration"]["description"]) | marker
    e["detail"]["configuration"]["description"] = json.dumps(desc)
    return e | {"account": account, "region": region}


# ------------------------------------------------------------------ targets
def test_events_from_this_account_and_region_are_local(hub):
    d = hub[0]
    assert target_from_event({"account": HUB, "region": d.cfg.region}, {"model_id": "m"}, d.cfg).local
    assert target_from_event({}, {"model_id": "m"}, d.cfg).local                          # events from older versions carry no account
    t = target_from_event({"account": SPOKE, "region": "eu-west-1"}, {"model_id": "m", "workload": "chat", "owner": "a"}, d.cfg)
    assert not t.local and t.key == f"m ({SPOKE}/eu-west-1)" and t.extra()["workload"] == "chat"
    assert not target_from_event({"account": HUB, "region": "eu-west-1"}, {"model_id": "m"}, d.cfg).local     # same account, other Region


def test_local_keys_stay_the_bare_model_id():
    assert Target("m").key == "m"


# ------------------------------------------------------------------ incidents from a spoke
def test_incident_from_another_account_reads_that_accounts_metrics_and_keeps_its_own_key(hub):
    d, state, clock, sent, sts, built = hub
    state["cur"] = {"throttles": 30, "requests": 400}
    out = process(remote_event("p-m-throttles", "ALARM", workload="chat", owner="team-a"), d)
    assert out["action"] == "opened" and sts.calls == [f"arn:aws:iam::{SPOKE}:role/p-reader-eu-west-1"] and built == [("a", "eu-west-1")]
    inc = d.store.get(out["incident_id"])
    assert inc["subject"] == f"model-x ({SPOKE}/eu-west-1)" and (inc["workload"], inc["owner"], inc["account"], inc["region"]) == ("chat", "team-a", SPOKE, "eu-west-1")
    assert f"({SPOKE}/eu-west-1)" in sent[0]["Content"]["Simple"]["Subject"]["Data"]
    assert d.store.get_open("model-x") is None            # a local incident for the same model id is separate


def test_same_model_in_two_accounts_gives_two_incidents_and_recovers_independently(hub):
    d, state, clock, sent, *_ = hub
    state["cur"] = {"throttles": 30, "requests": 400}
    a = process(remote_event("p-m-throttles", "ALARM", account=f"{A2}"), d)
    b = process(remote_event("p-m-throttles", "ALARM", account=f"{A3}"), d)
    assert a["incident_id"] != b["incident_id"] and len(sent) == 2
    state["cur"] = {}
    clock["now"] = T0 + dt.timedelta(minutes=10)
    assert process(remote_event("p-m-throttles", "OK", account=f"{A2}"), d)["action"] == "recovered"
    assert d.store.get(b["incident_id"])["status"] == "OPEN"


def test_credentials_are_cached_per_account_and_region(hub):
    d, state, clock, _, sts, _ = hub
    state["cur"] = {"throttles": 30, "requests": 400}
    process(remote_event("p-a-throttles", "ALARM", model="m1"), d)
    process(remote_event("p-b-throttles", "ALARM", model="m2"), d)
    assert len(sts.calls) == 1
    process(remote_event("p-c-throttles", "ALARM", model="m3", region="us-west-2"), d)
    assert len(sts.calls) == 2


def test_credentials_are_refreshed_before_they_expire(hub):
    d, state, clock, _, sts, _ = hub
    state["cur"] = {"throttles": 30, "requests": 400}
    process(remote_event("p-a-throttles", "ALARM", model="m1"), d)
    clock["now"] = T0 + dt.timedelta(minutes=58)
    process(remote_event("p-b-throttles", "ALARM", model="m2"), d)
    assert len(sts.calls) == 2


def test_alarm_from_elsewhere_is_ignored_when_there_is_no_reader_role(env):  # noqa: F811
    d = env[0]
    d.cfg.account = HUB
    out = process(remote_event("p-m-throttles", "ALARM"), d)
    assert out["action"] == "ignored" and "reader role" in out["reason"]


# ------------------------------------------------------------------ inventory and state
def inventory(account=SPOKE, region="eu-west-1", at="2030-01-01T12:00:00+00:00", workloads=None, sender=None, part=1, parts=1):
    wl = workloads if workloads is not None else [{"name": "chat", "model_id": "m1", "owner": "a", "tier": "prod", "source": "tag"}]
    return {"source": "tal.advisor", "detail-type": "WorkloadInventory", "account": sender or account, "region": region,
            "detail": {"account": account, "region": region, "at": at, "workloads": wl, "part": part, "parts": parts, "auto_discover": True, "notes": [], "changes": {"create": ["x"]}}}


def test_inventory_is_stored_and_listed(hub):
    d = hub[0]
    assert process(inventory(), d)["action"] == "inventory_stored"
    spokes = d.fleet.list_spokes(T0)
    assert spokes[0]["account"] == SPOKE and spokes[0]["workloads"][0]["name"] == "chat" and spokes[0]["changes"] == {"create": ["x"]} and not spokes[0]["stale"]


def test_an_inventory_cannot_claim_another_account(hub):
    d = hub[0]
    out = process(inventory(account=SPOKE, sender=f"{A4}"), d)
    assert out["action"] == "ignored" and d.fleet.list_spokes(T0) == []


def test_newer_inventory_replaces_older_and_a_silent_spoke_is_marked_stale(hub):
    d = hub[0]
    process(inventory(at="2030-01-01T10:00:00+00:00", workloads=[{"name": "old", "model_id": "m0"}]), d)
    process(inventory(at="2030-01-01T11:00:00+00:00", workloads=[{"name": "new", "model_id": "m1"}]), d)
    s = d.fleet.list_spokes(dt.datetime(2030, 1, 1, 11, 30, tzinfo=dt.timezone.utc))[0]
    assert [w["name"] for w in s["workloads"]] == ["new"] and not s["stale"]
    assert d.fleet.list_spokes(dt.datetime(2030, 1, 1, 14, 0, tzinfo=dt.timezone.utc))[0]["stale"]


def test_multi_part_inventories_are_merged(hub):
    d = hub[0]
    process(inventory(workloads=[{"name": "a", "model_id": "1"}], part=1, parts=2), d)
    process(inventory(workloads=[{"name": "b", "model_id": "2"}], part=2, parts=2), d)
    assert sorted(w["name"] for w in d.fleet.list_spokes(T0)[0]["workloads"]) == ["a", "b"]


def test_composite_events_record_state_and_never_open_an_incident(hub):
    d = hub[0]
    process(inventory(), d)
    out = process(remote_event("p-wl-chat", "ALARM", model="m1", kind="composite", workload="chat", owner="a"), d)
    assert out == {"action": "state_recorded", "workload": "chat", "state": "ALARM"} and d.store.list() == []
    wl = d.fleet.list_workloads(T0)[0]
    assert (wl["name"], wl["state"], wl["account"], wl["region"]) == ("chat", "ALARM", SPOKE, "eu-west-1")
    process(remote_event("p-wl-chat", "OK", model="m1", kind="composite", workload="chat"), d)
    assert d.fleet.list_workloads(T0)[0]["state"] == "OK"


def test_a_workload_with_no_state_yet_is_unknown(hub):
    d = hub[0]
    process(inventory(), d)
    assert d.fleet.list_workloads(T0)[0]["state"] == "UNKNOWN"


# ------------------------------------------------------------------ MCP tools over the fleet
@pytest.fixture
def box(hub):
    d, state, clock, sent, sts, built = hub
    class CW:
        def describe_alarms(self, **kw): return {"MetricAlarms": []}
    class SQ:
        def get_paginator(self, _):
            class P:
                def paginate(self, **k): return [{"Quotas": []}]
            return P()
    tb = ToolBox(d.cfg, d.store, CW(), SQ(), d.ssm, d.sesv2, lambda m: FakeAdapter(m, state), now=d.now, fleet=d.fleet, remote=d.remote,
                 adapter_builder=lambda cw, model: FakeAdapter(f"remote:{model}", state))
    process(inventory(workloads=[{"name": "chat", "model_id": "m1", "owner": "team-a", "tier": "prod", "source": "tag"},
                                 {"name": "batch", "model_id": "m2", "owner": "team-b", "tier": "dev", "source": "discovered"}]), d)
    process(inventory(account=HUB, region=d.cfg.region, workloads=[{"name": "local-wl", "model_id": "local-model", "owner": "", "tier": "prod", "source": "discovered"}]), d)
    process(remote_event("p-wl-chat", "ALARM", model="m1", kind="composite", workload="chat", owner="team-a"), d)
    return tb, d, state


def test_list_workloads_sorts_alarms_first_and_filters(box):
    tb, *_ = box
    out = tb.list_workloads()
    assert out["total"] == 3 and out["workloads"][0]["name"] == "chat" and out["workloads"][0]["state"] == "ALARM"
    assert [w["name"] for w in tb.list_workloads(owner="team-b")["workloads"]] == ["batch"]
    assert [w["name"] for w in tb.list_workloads(account=HUB)["workloads"]] == ["local-wl"]
    assert [w["name"] for w in tb.list_workloads(state="alarm")["workloads"]] == ["chat"]
    assert [w["name"] for w in tb.list_workloads(name="BAT")["workloads"]] == ["batch"]
    assert {s["account"] for s in out["spokes"]} == {HUB, SPOKE}


def test_status_summarises_the_fleet(box):
    tb, *_ = box
    st = tb.get_status()
    assert st["fleet"]["workloads"] == 3 and st["fleet"]["workload_states"]["ALARM"] == 1 and st["fleet"]["workloads_in_alarm"] == [f"chat ({SPOKE}/eu-west-1)"]
    assert "local-model" in st["monitored_models"] and "m1" not in st["monitored_models"]


def test_diagnose_a_remote_workload_by_name(box):
    tb, d, state = box
    state["cur"] = {"throttles": 30, "requests": 400}
    out = tb.diagnose_now(workload="chat")
    assert out["subject"] == "remote:m1" and out["diagnosis"]["class"] == "RPM_THROTTLE"


def test_diagnose_unknown_or_ambiguous_workloads_say_so(box):
    tb, d, state = box
    assert "No workload named" in tb.diagnose_now(workload="nope")["error"]
    process(inventory(account=f"{A5}", workloads=[{"name": "chat", "model_id": "m9"}]), d)
    amb = tb.diagnose_now(workload="chat")
    assert "several places" in amb["error"] and len(amb["matches"]) == 2
    assert tb.diagnose_now(workload="chat", account=SPOKE)["subject"] == "remote:m1"


def test_diagnose_a_local_workload_uses_local_clients(box):
    tb, d, state = box
    assert tb.diagnose_now(workload="local-wl")["subject"] == "local-model"


def test_diagnose_reports_a_reader_role_that_does_not_trust_the_caller(box):
    tb, d, state = box
    tb.remote.sts.assume_role = lambda **k: (_ for _ in ()).throw(PermissionError("not authorized"))
    assert "Could not assume the reader role" in tb.diagnose_now(workload="chat")["error"]


def _cfg(region, bus=""):
    return Config(prefix="p", region=region, table="t", bucket="b", sender="s@example.com", recipients_param="/p/r",
                  account=HUB, hub_bus_arn=bus, reader_role="p-reader")


def test_reader_role_arn_uses_the_hubs_partition():
    cn = _cfg("cn-north-1", f"arn:aws-cn:events:cn-north-1:{HUB}:event-bus/p-hub")
    assert RemoteAccess(cn, None, None).role_arn(SPOKE, "cn-northwest-1") == f"arn:aws-cn:iam::{SPOKE}:role/p-reader-cn-northwest-1"
    gov = _cfg("us-gov-west-1", f"arn:aws-us-gov:events:us-gov-west-1:{HUB}:event-bus/p-hub")
    assert RemoteAccess(gov, None, None).role_arn(SPOKE, "us-gov-east-1").startswith("arn:aws-us-gov:iam::")
    assert partition_of(_cfg("us-east-1", f"arn:aws:events:us-east-1:{HUB}:event-bus/p-hub")) == "aws"


def test_partition_falls_back_to_the_region_name_without_a_bus_arn():
    assert (partition_of(_cfg("cn-north-1")), partition_of(_cfg("us-gov-west-1")), partition_of(_cfg("eu-west-1"))) == ("aws-cn", "aws-us-gov", "aws")
