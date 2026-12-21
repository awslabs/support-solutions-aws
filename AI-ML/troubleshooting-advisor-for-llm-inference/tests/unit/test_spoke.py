# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Spoke runtime: discovery (auto, tags, opt-out, static), alarm planning, reconciliation against moto CloudWatch, inventory, CloudFormation hooks."""
import json

import re

import pytest

from tal_advisor.spoke import handler as spoke_handler
from tal_advisor.spoke.discovery import discover
from tal_advisor.spoke.model import MANAGED, Thresholds, Workload, composite_for, parse_marker, slug, specs_for
from tal_advisor.spoke.reconcile import desired_alarms, existing_alarms, reconcile

# account ids built from digits so no real-looking account id appears in the source
SP, A2, A3, A4, A5 = ("9" * 12, "2" * 12, "3" * 12, "4" * 12, "5" * 12)

R = "us-east-1"
TH = Thresholds()


class FakeCW:
    """Only list_metrics, as the discovery code uses it."""
    def __init__(self, model_ids): self.model_ids = model_ids
    def get_paginator(self, name):
        assert name == "list_metrics"
        outer = self
        class P:
            def paginate(self, **kw):
                assert kw["Namespace"] == "AWS/Bedrock"
                yield {"Metrics": [{"Namespace": "AWS/Bedrock", "MetricName": "Invocations", "Dimensions": [{"Name": "ModelId", "Value": m}]} for m in outer.model_ids]
                       + [{"Namespace": "AWS/Bedrock", "MetricName": "Invocations", "Dimensions": [{"Name": "ModelId", "Value": "ignored"}, {"Name": "Extra", "Value": "x"}]}]}
        return P()


class FakeBedrock:
    def __init__(self, profiles=(), fail=False): self.profiles, self.fail = list(profiles), fail
    def get_paginator(self, name):
        assert name == "list_inference_profiles"
        outer = self
        class P:
            def paginate(self, **kw):
                if outer.fail:
                    raise PermissionError("denied")
                yield {"inferenceProfileSummaries": [{"inferenceProfileId": p["id"], "inferenceProfileArn": p["arn"], "inferenceProfileName": p.get("name", "")} for p in outer.profiles]}
        return P()
    def list_tags_for_resource(self, resourceARN):
        p = next(p for p in self.profiles if p["arn"] == resourceARN)
        return {"tags": [{"key": k, "value": v} for k, v in p.get("tags", {}).items()]}


def prof(pid, **tags):
    return {"id": pid, "arn": f"arn:aws:bedrock:{R}:123456789012:application-inference-profile/{pid}", "name": f"name-{pid}", "tags": tags}


# ------------------------------------------------------------------ discovery
def test_auto_discovery_watches_every_model_with_traffic():
    d = discover(FakeCW(["m1", "m2"]), FakeBedrock())
    assert [(w.name, w.source) for w in d.workloads] == [("m1", "discovered"), ("m2", "discovered")] and not d.notes


def test_tags_name_the_workload_and_set_owner_and_tier():
    p = prof("abc123", **{"tal:workload": "chat", "tal:owner": "team-a", "tal:tier": "dev"})
    d = discover(FakeCW([p["arn"], "m2"]), FakeBedrock([p]))
    chat = next(w for w in d.workloads if w.name == "chat")
    assert (chat.owner, chat.tier, chat.source, chat.model_id) == ("team-a", "dev", "tag", p["arn"])


def test_a_profile_is_matched_by_id_or_arn_suffix():
    p = prof("abc123", **{"tal:workload": "chat"})
    assert [w.name for w in discover(FakeCW(["abc123"]), FakeBedrock([p])).workloads] == ["chat"]


def test_watch_false_opts_a_profile_out():
    p = prof("abc123", **{"tal:watch": "false"})
    assert discover(FakeCW(["abc123"]), FakeBedrock([p])).workloads == []


def test_auto_discovery_off_watches_only_tagged_profiles_and_static_models():
    tagged, untagged = prof("t1", **{"tal:workload": "chat"}), prof("u1")
    d = discover(FakeCW(["t1", "u1", "plain"]), FakeBedrock([tagged, untagged]), static_models=["static-model"], auto=False)
    assert sorted((w.name, w.source) for w in d.workloads) == [("chat", "tag"), ("static-model", "static")]


def test_watch_true_opts_in_when_auto_discovery_is_off():
    p = prof("p1", **{"tal:watch": "true"})
    assert [w.model_id for w in discover(FakeCW(["p1"]), FakeBedrock([p]), auto=False).workloads] == ["p1"]


def test_tagged_profile_without_traffic_is_watched_from_the_start():
    p = prof("quiet", **{"tal:workload": "batch"})
    d = discover(FakeCW([]), FakeBedrock([p]), auto=False)
    assert [(w.name, w.model_id) for w in d.workloads] == [("batch", "quiet")]


def test_static_models_are_always_watched_and_not_duplicated():
    d = discover(FakeCW(["m1"]), FakeBedrock(), static_models=["m1", "m9"], guardrails=[["m9", "arn:g", "1"]])
    assert {w.model_id for w in d.workloads} == {"m1", "m9"} and next(w for w in d.workloads if w.model_id == "m9").guardrails == (("arn:g", "1"),)


def test_discovery_survives_a_missing_permission_and_says_so():
    d = discover(FakeCW(["m1"]), FakeBedrock(fail=True))
    assert [w.model_id for w in d.workloads] == ["m1"] and "inference profile" in d.notes[0]


def test_bad_tier_falls_back_to_prod():
    p = prof("p1", **{"tal:workload": "x", "tal:tier": "nonsense"})
    assert discover(FakeCW(["p1"]), FakeBedrock([p])).workloads[0].tier == "prod"


# ------------------------------------------------------------------ alarm specs
def test_prod_gets_three_alarms_dev_gets_two_and_guardrail_adds_one():
    assert [s.kind for s in specs_for("p", Workload("w", "m"), TH)] == ["throttles", "server-errors", "latency"]
    assert [s.kind for s in specs_for("p", Workload("w", "m", tier="dev"), TH)] == ["throttles", "server-errors"]
    assert [s.kind for s in specs_for("p", Workload("w", "m", guardrails=(("arn:g", "1"),)), Thresholds(latency=False))] == ["throttles", "server-errors", "guardrail"]


def test_marker_round_trips_and_stays_within_the_cloudwatch_limit():
    long_id = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/" + "x" * 300
    for s in specs_for("p", Workload("w", long_id, owner="o"), TH):
        d = s.description()
        assert len(d) <= 1024 and parse_marker(d)["managed"] == MANAGED and parse_marker(d)["fp"] == s.fingerprint()


def test_names_are_stable_and_bounded():
    assert slug("us.anthropic.claude-sonnet-4-6") == "us-anthropic-claude-sonnet-4-6"
    assert len(slug("x" * 500)) <= 80 and slug("x" * 500) != slug("x" * 499 + "y")


def test_composite_covers_every_alarm_of_a_workload_even_across_models():
    ws = [Workload("chat", "m1"), Workload("chat", "m2")]
    comps = [s for s in desired_alarms("p", ws, TH) if s.is_composite]
    assert len(comps) == 1 and comps[0].name == "p-wl-chat" and comps[0].kwargs["AlarmRule"].count("ALARM(") == 6


def test_fingerprint_changes_with_thresholds_and_tier_only():
    a = specs_for("p", Workload("w", "m"), Thresholds(throttle=5))[0]
    assert a.fingerprint() == specs_for("p", Workload("w", "m"), Thresholds(throttle=5))[0].fingerprint()
    assert a.fingerprint() != specs_for("p", Workload("w", "m"), Thresholds(throttle=9))[0].fingerprint()


# ------------------------------------------------------------------ reconcile against moto
class FakeAlarms:
    """In-memory CloudWatch alarms with the two rules the reconciler must respect: a composite needs its children to exist,
    and an alarm a composite uses cannot be deleted (moto does not implement composite alarms)."""

    def __init__(self): self.metric, self.composite, self.data = {}, {}, set()

    def put_metric_data(self, Namespace, MetricData):
        for m in MetricData:
            self.data.add(m["Dimensions"][0]["Value"])

    def put_metric_alarm(self, **kw):
        assert len(kw["AlarmDescription"]) <= 1024 and ("Metrics" in kw or "MetricName" in kw)
        self.metric[kw["AlarmName"]] = {**kw, "Threshold": kw.get("Threshold")}

    def put_composite_alarm(self, **kw):
        for child in re.findall(r'ALARM\("([^"]+)"\)', kw["AlarmRule"]):
            if child not in self.metric:
                raise RuntimeError(f"composite {kw['AlarmName']} references missing alarm {child}")
        self.composite[kw["AlarmName"]] = kw

    def delete_alarms(self, AlarmNames):
        if sum(n in self.composite for n in AlarmNames) > 1:
            raise RuntimeError("only one composite alarm delete is allowed in single request")        # real CloudWatch behaviour
        for n in AlarmNames:
            if n in self.metric:
                users = [c for c, v in self.composite.items() if f'"{n}"' in v["AlarmRule"] and c not in AlarmNames]
                if users:
                    raise RuntimeError(f"alarm {n} is used by composite {users[0]}")
        for n in AlarmNames:
            self.metric.pop(n, None)
            self.composite.pop(n, None)

    def describe_alarms(self, AlarmNames=(), AlarmTypes=None, **kw):
        pick = lambda d: [v for k, v in d.items() if not AlarmNames or k in AlarmNames]  # noqa: E731
        return {"MetricAlarms": pick(self.metric), "CompositeAlarms": pick(self.composite)}

    def get_paginator(self, name):
        outer = self
        class P:
            def paginate(self, **kw):
                if name == "describe_alarms":
                    prefix = kw.get("AlarmNamePrefix", "")
                    r = outer.describe_alarms()
                    yield {"MetricAlarms": [a for a in r["MetricAlarms"] if a["AlarmName"].startswith(prefix)], "CompositeAlarms": [a for a in r["CompositeAlarms"] if a["AlarmName"].startswith(prefix)]}
                else:
                    yield {"Metrics": [{"Namespace": "AWS/Bedrock", "MetricName": "Invocations", "Dimensions": [{"Name": "ModelId", "Value": m}]} for m in sorted(outer.data)]}
        return P()


@pytest.fixture
def cw():
    return FakeAlarms()


def names(cw):
    return sorted(existing_alarms(cw, "p"))


def test_reconcile_creates_everything_then_is_a_no_op(cw):
    ws = [Workload("chat", "m1", owner="a"), Workload("batch", "m2", tier="dev")]
    p1 = reconcile(cw, "p", ws, TH)
    assert len(p1.create) == 3 + 2 + 2 and not p1.update and not p1.delete
    assert "p-wl-chat" in names(cw) and "p-m2-latency" not in names(cw)
    p2 = reconcile(cw, "p", ws, TH)
    assert not p2.create and not p2.update and not p2.delete and p2.unchanged == 7


def test_composite_alarm_is_created_with_the_rule(cw):
    reconcile(cw, "p", [Workload("chat", "m1")], TH)
    comp = cw.composite["p-wl-chat"]
    assert 'ALARM("p-m1-throttles")' in comp["AlarmRule"] and parse_marker(comp["AlarmDescription"])["kind"] == "composite"


def test_threshold_change_updates_in_place(cw):
    ws = [Workload("chat", "m1")]
    reconcile(cw, "p", ws, Thresholds(throttle=5))
    p = reconcile(cw, "p", ws, Thresholds(throttle=20))
    assert [s.kind for s in p.update] == ["throttles"] and cw.metric["p-m1-throttles"]["Threshold"] == 20


def test_a_workload_that_disappears_loses_its_alarms_composite_first(cw):
    reconcile(cw, "p", [Workload("chat", "m1"), Workload("batch", "m2")], TH)
    p = reconcile(cw, "p", [Workload("chat", "m1")], TH)
    assert "p-wl-batch" in p.delete and len(p.delete) == 4
    assert all("m2" not in n and "batch" not in n for n in names(cw))


def test_several_workloads_removed_at_once_delete_their_composites_one_per_request(cw):
    reconcile(cw, "p", [Workload(f"w{i}", f"m{i}") for i in range(4)], TH)
    reconcile(cw, "p", [], TH)
    assert names(cw) == []


def test_dropping_a_model_from_a_workload_updates_the_composite_before_deleting_the_alarm(cw):
    reconcile(cw, "p", [Workload("chat", "m1"), Workload("chat", "m2")], TH)
    reconcile(cw, "p", [Workload("chat", "m1")], TH)       # must not fail: the composite referenced m2's alarms
    comp = cw.composite["p-wl-chat"]
    assert "m2" not in comp["AlarmRule"] and "p-m2-throttles" not in names(cw)


def test_alarms_you_made_yourself_are_never_touched(cw):
    cw.put_metric_alarm(AlarmName="p-mine", MetricName="x", Namespace="N", AlarmDescription=json.dumps({"tal": 1, "model_id": "custom"}))
    cw.put_metric_alarm(AlarmName="p-m1-throttles", MetricName="x", Namespace="N", AlarmDescription=json.dumps({"tal": 1, "model_id": "m1"}))   # same name, not managed
    p = reconcile(cw, "p", [Workload("chat", "m1")], TH)
    assert "p-m1-throttles" in p.skipped and "p-mine" not in p.delete
    reconcile(cw, "p", [], TH)
    assert names(cw) == ["p-m1-throttles", "p-mine"]
    assert cw.metric["p-m1-throttles"]["Namespace"] == "N"


def test_dry_run_changes_nothing(cw):
    p = reconcile(cw, "p", [Workload("chat", "m1")], TH, dry_run=True)
    assert len(p.create) == 4 and names(cw) == []


def test_two_deployments_in_one_account_do_not_collide(cw):
    reconcile(cw, "p", [Workload("chat", "m1")], TH)
    reconcile(cw, "pp", [Workload("chat", "m1")], TH)       # "pp-" does not start with "p-": the prefix match includes the dash
    reconcile(cw, "pp", [], TH)
    assert "p-m1-throttles" in names(cw) and "pp-m1-throttles" not in cw.metric


# ------------------------------------------------------------------ handler
class FakeEvents:
    def __init__(self, fail=False): self.entries, self.fail = [], fail
    def put_events(self, Entries):
        self.entries += Entries
        return {"FailedEntryCount": 1 if self.fail else 0, "Entries": [{"ErrorMessage": "denied"}] if self.fail else [{}]}


ENV = {"TAL_PREFIX": "p", "HUB_BUS_ARN": "arn:aws:events:us-east-1:123456789012:event-bus/p-hub", "AUTO_DISCOVER": "true"}


def test_run_reconciles_and_reports_the_inventory_to_the_hub(cw):
    ev = FakeEvents()
    out = spoke_handler.run(cw=cw, bedrock=FakeBedrock(), events=ev, account=f"{SP}", region=R, env=ENV)
    assert out["inventory_sent"] is True
    assert out["workloads"] == [] and ev.entries[0]["Source"] == "tal.advisor" and ev.entries[0]["EventBusName"] == ENV["HUB_BUS_ARN"]
    d = json.loads(ev.entries[0]["Detail"])
    assert d["account"] == f"{SP}" and d["region"] == R and d["auto_discover"] is True


def test_run_with_discovered_models_creates_alarms_and_lists_them(cw):
    cw.data.add("m1")
    ev = FakeEvents()
    out = spoke_handler.run(cw=cw, bedrock=FakeBedrock(), events=ev, account="123456789012", region=R, env=ENV)
    assert [w["model_id"] for w in out["workloads"]] == ["m1"] and "p-m1-throttles" in names(cw) and out["inventory_sent"]
    assert json.loads(ev.entries[0]["Detail"])["workloads"][0]["name"] == "m1"


def test_dry_run_sends_nothing_and_changes_nothing(cw):
    ev = FakeEvents()
    cw.data.add("m1")
    out = spoke_handler.run(cw=cw, bedrock=FakeBedrock(), events=ev, account="1", region=R, dry_run=True, env=ENV)
    assert out["plan"]["create"] and names(cw) == [] and ev.entries == []


def test_a_hub_that_refuses_the_inventory_is_reported_not_raised(cw):
    out = spoke_handler.run(cw=cw, bedrock=FakeBedrock(), events=FakeEvents(fail=True), account="1", region=R, env=ENV)
    assert out["inventory_sent"] is False and "hub did not accept" in out["notes"][0]


def test_static_models_and_auto_off_come_from_the_environment(cw):
    env = {**ENV, "AUTO_DISCOVER": "false", "STATIC_MODELS": json.dumps(["only-this"])}
    cw.data.add("other")
    out = spoke_handler.run(cw=cw, bedrock=FakeBedrock(), events=FakeEvents(), account="1", region=R, env=env)
    assert [w["model_id"] for w in out["workloads"]] == ["only-this"]


def test_large_inventories_are_split_across_events():
    entries = spoke_handler.inventory_entries("bus", account="1", region=R, prefix="p", workloads=[{"name": str(i)} for i in range(250)], plan={}, notes=[], auto=True,
                                              now=__import__("datetime").datetime(2030, 1, 1))
    assert len(entries) == 3 and all(len(e["Detail"]) < 250_000 for e in entries) and json.loads(entries[2]["Detail"])["part"] == 3


def test_cloudformation_delete_removes_managed_alarms_and_always_answers(cw, monkeypatch):
    reconcile(cw, "p", [Workload("chat", "m1")], TH)
    answers = []
    monkeypatch.setattr(spoke_handler, "_cfn_respond", lambda e, c, ok, reason="": answers.append((ok, reason)))
    monkeypatch.setenv("TAL_PREFIX", "p")
    monkeypatch.setattr("boto3.client", lambda *a, **k: cw)
    spoke_handler._cfn({"RequestType": "Delete", "StackId": "s", "RequestId": "r", "LogicalResourceId": "l", "ResponseURL": "https://x"}, None)
    assert names(cw) == [] and answers == [(True, "")]


def test_cloudformation_failure_is_reported_but_never_blocks_a_delete(monkeypatch):
    answers = []
    monkeypatch.setattr(spoke_handler, "_cfn_respond", lambda e, c, ok, reason="": answers.append(ok))
    monkeypatch.setattr(spoke_handler, "main", lambda e, c: (_ for _ in ()).throw(RuntimeError("boom")))
    spoke_handler._cfn({"RequestType": "Create"}, None)
    monkeypatch.setattr("boto3.client", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    spoke_handler._cfn({"RequestType": "Delete"}, None)
    assert answers == [False, True]


def _cfn_event(url):
    return {"ResponseURL": url, "StackId": "s", "RequestId": "r", "LogicalResourceId": "l"}


@pytest.mark.parametrize("url", ["http://example.com/signed?X-Amz-Signature=abc", "file:///etc/passwd", "ftp://example.com/x", ""])
def test_cfn_respond_refuses_a_response_url_that_is_not_https(monkeypatch, capsys, url):
    calls = []
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: calls.append(a))
    spoke_handler._cfn_respond(_cfn_event(url), None, True)
    out = capsys.readouterr().out
    assert calls == []
    assert "cfn_response_url_rejected" in out and "X-Amz-Signature" not in out


def test_cfn_respond_still_answers_over_https(monkeypatch):
    seen = []

    class Resp:
        def read(self):
            return b""

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=None: seen.append((req.full_url, req.get_method(), timeout)) or Resp())
    spoke_handler._cfn_respond(_cfn_event("https://example.com/signed?X-Amz-Signature=abc"), None, True)
    assert seen == [("https://example.com/signed?X-Amz-Signature=abc", "PUT", 20)]
