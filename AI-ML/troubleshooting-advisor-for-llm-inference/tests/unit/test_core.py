# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Unit tests for signals, classifier, quotas and the engine. No AWS calls."""
import datetime as dt

from tal_advisor import classifier as C
from tal_advisor.classifier import Quotas, classify
from tal_advisor.engine import diagnose
from tal_advisor.quotas import lookup_quotas, model_tokens
from tal_advisor.signals import summarize

NOW = dt.datetime(2030, 1, 1, 12, 0, tzinfo=dt.timezone.utc)
HI = int(NOW.timestamp() // 60)


def build(cur: dict, base: dict, win=10, base_len=180, gap=2):
    """cur/base: per-minute values per key. Builds a Series with 0 fill for sums."""
    series: dict = {}
    for lo, hi, vals in ((HI - win, HI, cur), (HI - win - gap - base_len, HI - win - gap, base)):
        for k, v in vals.items():
            for m in range(lo, hi):
                series.setdefault(k, {})[m] = v
    return series


BASE = dict(requests=100, input_tokens=20000, output_tokens=20000, p50=800, p95=1500, throttles=0, server_errors=0, client_errors=0)


def run(cur_over: dict, base_over: dict | None = None, quotas: Quotas | None = None):
    cur = {**BASE, **cur_over}
    series = build(cur, {**BASE, **(base_over or {})})

    class A:  # adapter stub
        subject = "model-x"
        def fetch(self, s, e): return series
    return diagnose(A(), NOW, quotas)


def test_healthy_when_nothing_changes():
    assert run({}).diagnosis.cls == C.HEALTHY


def test_rpm_throttle_with_quota():
    r = run({"throttles": 40, "requests": 100, "tpm_usage": 30000}, quotas=Quotas(rpm=150, tpm=1_000_000, rpm_name="rpm quota", tpm_name="tpm quota"))
    assert r.diagnosis.cls == C.RPM_THROTTLE and r.diagnosis.confidence >= 0.8
    assert "request quota" in r.diagnosis.summary


def test_tpm_throttle_with_quota():
    r = run({"throttles": 30, "tpm_usage": 950_000, "output_tokens": 90000}, quotas=Quotas(rpm=10000, tpm=1_000_000))
    assert r.diagnosis.cls == C.TPM_THROTTLE


def test_throttle_without_quota_uses_traffic_shape_and_warns():
    r = run({"throttles": 30, "output_tokens": 120000, "input_tokens": 60000})
    assert r.diagnosis.cls == C.TPM_THROTTLE and r.diagnosis.confidence < 0.7
    assert any("Quotas could not be matched" in c for c in r.diagnosis.caveats)
    r2 = run({"throttles": 30, "requests": 400})
    assert r2.diagnosis.cls == C.RPM_THROTTLE


def test_capacity_5xx():
    r = run({"server_errors": 30})
    assert r.diagnosis.cls == C.CAPACITY_5XX
    assert any("Not a quota issue" in x for x in r.diagnosis.ruled_out)


def test_cold_start_needs_explicit_signal():
    assert run({"p95": 9000}).diagnosis.cls == C.LATENCY_REGRESSION            # no cold-start signal -> generic latency
    r = run({"p95": 9000, "cold_starts": 1})
    assert r.diagnosis.cls == C.COLD_START


def test_guardrail_false_positive_requires_quiet_errors():
    r = run({"guardrail_checks": 100, "guardrail_blocks": 60}, {"guardrail_checks": 100, "guardrail_blocks": 1})
    assert r.diagnosis.cls == C.GUARDRAIL_FP and r.diagnosis.confidence >= 0.9
    noisy = run({"guardrail_checks": 100, "guardrail_blocks": 60, "throttles": 40}, {"guardrail_checks": 100, "guardrail_blocks": 1})
    assert noisy.diagnosis.cls != C.GUARDRAIL_FP or noisy.diagnosis.confidence < 0.9


def test_low_traffic_is_flagged():
    r = run({"requests": 0.1, "throttles": 0.1})
    assert any("little traffic" in c for c in r.diagnosis.caveats) or r.diagnosis.cls == C.HEALTHY


def test_every_class_has_a_plan_and_recommended_option():
    from tal_advisor.remediation import PLANS
    for cls, plan in PLANS.items():
        if cls != C.HEALTHY:
            assert plan.options and any(o.recommended for o in plan.options) or cls in (C.RPM_THROTTLE, C.CAPACITY_5XX)
            assert plan.obvious_fix_fails


def test_summarize_percentiles_median_is_weighted_and_p95_is_the_recent_busy_peak():
    s = {"requests": {1: 1.0, 2: 99.0}, "p50": {1: 1000.0, 2: 100.0}, "p95": {1: 1000.0, 2: 100.0}}
    w = summarize(s, 0, 3)
    assert abs(w.p50_ms - 109.0) < 1e-6          # p50 stays request-weighted
    assert w.p95_ms == 100.0                      # minute 1 had a single request, below the volume floor, so it is ignored
    s2 = {"requests": {1: 50.0, 2: 50.0}, "p95": {1: 1000.0, 2: 100.0}}
    assert summarize(s2, 0, 3).p95_ms == 1000.0   # both busy: the worst of them


def test_model_tokens():
    assert model_tokens("global.anthropic.claude-sonnet-4-6")[0] == ["claude", "sonnet", "4", "6"]
    t, cross, glob = model_tokens("us.amazon.nova-2-lite-v1:0")
    assert t == ["nova", "2", "lite"] and cross and not glob


class _SQ:
    def __init__(self, quotas): self.q = quotas
    def get_paginator(self, _):
        q = self.q
        class P:
            def paginate(self, **_k): return [{"Quotas": q}]
        return P()


def test_lookup_prefers_matching_profile_quota():
    sq = _SQ([
        {"QuotaName": "Cross-Region model inference requests per minute for Anthropic Claude Sonnet 4.6", "Value": 200},
        {"QuotaName": "Global cross-Region model inference requests per minute for Anthropic Claude Sonnet 4.6", "Value": 400},
        {"QuotaName": "Global cross-Region model inference tokens per minute for Anthropic Claude Sonnet 4.6", "Value": 900000},
        {"QuotaName": "On-demand model inference requests per minute for Anthropic Claude Haiku 4.5", "Value": 999},
    ])
    q = lookup_quotas(sq, "global.anthropic.claude-sonnet-4-6")
    assert q.rpm == 400 and q.tpm == 900000


def test_lookup_never_raises():
    class Bad:
        def get_paginator(self, _): raise RuntimeError("denied")
    assert lookup_quotas(Bad(), "anything").rpm is None


def test_each_plan_has_exactly_one_recommended_option():
    from tal_advisor.remediation import PLANS
    for cls, plan in PLANS.items():
        if cls != C.HEALTHY:
            assert sum(1 for o in plan.options if o.recommended) == 1, cls


def test_region_resolution_accepts_aws_region_and_default(monkeypatch):
    from tal_advisor.config import resolve_region
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert resolve_region() == "eu-west-1"
    monkeypatch.setenv("AWS_REGION", "us-east-1")          # boto3 alone would ignore this
    assert resolve_region() == "us-east-1"
    assert resolve_region("ap-south-1") == "ap-south-1"


class _StubCW:
    """Returns one datapoint per requested query id (value = index), to check query construction and key mapping."""
    def __init__(self): self.queries = []
    def get_metric_data(self, **kw):
        import datetime as _dt
        self.queries += kw["MetricDataQueries"]
        ts = _dt.datetime(2030, 1, 1, 12, 0, tzinfo=_dt.timezone.utc)
        return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": [ts], "Values": [float(i + 1)]} for i, q in enumerate(kw["MetricDataQueries"])]}


def test_build_adapter_default_is_bedrock_with_matching_guardrails():
    from tal_advisor.adapters import BedrockAdapter, build_adapter
    from tal_advisor.config import Config
    cfg = Config(prefix="p", region="r", table="t", bucket="b", sender="s@example.com", recipients_param="/p/r",
                 guardrails=[["m1", "arn:g1", "1"], ["m2", "arn:g2", "2"]])
    a = build_adapter(_StubCW(), cfg, "m1")
    assert isinstance(a, BedrockAdapter) and a.guardrails == [("arn:g1", "1")]
    cw = _StubCW(); a.fetch(NOW - dt.timedelta(minutes=5), NOW)
    names = {q["MetricStat"]["Metric"]["MetricName"] for q in cw.queries} or {q["MetricStat"]["Metric"]["MetricName"] for q in a.cw.queries}
    assert {"Invocations", "InvocationThrottles", "InvocationServerErrors", "InvocationLatency", "InvocationsIntervened"} <= names


def test_build_adapter_namespace_maps_keys_and_extra_dimensions():
    from tal_advisor.adapters import NamespaceAdapter, build_adapter
    from tal_advisor.config import Config
    adapter = {"type": "namespace", "namespace": "MyApp/Inference", "dimensions": {"Workload": "chat"},
               "mapping": {"requests": ["Requests", "Sum"], "p95": ["Latency", "p95"], "server_errors": ["Errors", "Sum", {"ErrorKind": "capacity_503"}]}}
    cfg = Config(prefix="p", region="r", table="t", bucket="b", sender="s@example.com", recipients_param="/p/r", adapter=adapter)
    cw = _StubCW()
    a = build_adapter(cw, cfg, "chat-workload")
    assert isinstance(a, NamespaceAdapter) and a.subject == "chat-workload"
    series = a.fetch(NOW - dt.timedelta(minutes=5), NOW)
    assert set(series) >= {"requests", "p95", "server_errors"}
    err = next(q for q in cw.queries if q["MetricStat"]["Metric"]["MetricName"] == "Errors")
    assert {"Name": "ErrorKind", "Value": "capacity_503"} in err["MetricStat"]["Metric"]["Dimensions"]
    assert err["MetricStat"]["Metric"]["Namespace"] == "MyApp/Inference"


def test_static_quotas_in_adapter_config_win_over_lookup():
    from tal_advisor.config import Config
    from tal_advisor.quotas import resolve_quotas
    class Boom:
        def get_paginator(self, _): raise AssertionError("must not call Service Quotas")
    cfg = Config(prefix="p", region="r", table="t", bucket="b", sender="s@example.com", recipients_param="/p/r",
                 adapter={"type": "namespace", "namespace": "N", "mapping": {}, "quotas": {"rpm": 60, "tpm": 40000}})
    q = resolve_quotas(cfg, Boom(), "anything")
    assert (q.rpm, q.tpm) == (60, 40000)
    plain = Config(prefix="p", region="r", table="t", bucket="b", sender="s@example.com", recipients_param="/p/r")
    assert resolve_quotas(plain, _SQ([]), "model-x").rpm is None


# ---- bursty traffic, polluted baselines, throttle-kind hints
def series_with(minutes: dict, lo_cur=None):
    """minutes: {offset_from_now(1=latest minute): {key: value}} -> Series."""
    s: dict = {}
    for off, vals in minutes.items():
        for k, v in vals.items():
            s.setdefault(k, {})[HI - off] = v
    return s


def _run_series(series, quotas=None):
    class A:
        subject = "m"
        def fetch(self, s, e): return series
    return diagnose(A(), NOW, quotas)


def test_throttle_kind_hints_are_decisive():
    base = {o: {**BASE} for o in range(13, 190)}
    cur = {o: {**BASE, "throttles": 12, "throttles_tpm": 11, "throttles_rpm": 1} for o in range(1, 6)}
    r = _run_series(series_with({**base, **cur}))
    assert r.diagnosis.cls == C.TPM_THROTTLE and r.diagnosis.confidence >= 0.9 and "token-rate throttles" in r.diagnosis.summary
    cur = {o: {**BASE, "throttles": 12, "throttles_rpm": 12, "throttles_tpm": 0} for o in range(1, 6)}
    assert _run_series(series_with({**base, **cur})).diagnosis.cls == C.RPM_THROTTLE


def test_similar_rpm_and_tpm_throttles_fall_back_to_shape_and_say_so():
    base = {o: {**BASE} for o in range(13, 190)}
    cur = {o: {**BASE, "throttles": 12, "throttles_tpm": 6, "throttles_rpm": 6} for o in range(1, 6)}
    r = _run_series(series_with({**base, **cur}))
    assert any("similar numbers" in c for c in r.diagnosis.caveats)


def test_bursty_traffic_is_not_diluted_by_idle_minutes():
    base = {o: {**BASE} for o in range(13, 190)}
    burst = {o: {**BASE, "requests": 100, "throttles": 60} for o in (1, 2, 3)}      # 3 busy minutes in a 10 minute window
    r = _run_series(series_with({**base, **burst}), Quotas(rpm=150, tpm=10_000_000))
    assert r.current.minutes == 3 and round(r.current.requests_per_min) == 160
    assert r.diagnosis.cls == C.RPM_THROTTLE                                         # 160/min vs a 150/min quota


def test_earlier_incidents_do_not_pollute_the_baseline():
    base = {o: {**BASE} for o in range(13, 190)}
    base.update({o: {**BASE, "throttles": 80, "requests": 20} for o in range(100, 125)})   # an old, unrelated incident in the baseline
    cur = {o: {**BASE, "throttles": 30} for o in range(1, 6)}
    r = _run_series(series_with({**base, **cur}))
    assert r.baseline.throttles == 0 and r.diagnosis.cls in (C.RPM_THROTTLE, C.TPM_THROTTLE)


def test_namespace_adapter_removes_only_throttles_from_the_request_count():
    from tal_advisor.adapters import NamespaceAdapter
    class CW:
        def get_metric_data(self, **kw):
            ts = dt.datetime(2030, 1, 1, 11, 59, tzinfo=dt.timezone.utc)
            vals = {"m0": 100.0, "m1": 30.0, "m2": 50.0}           # requests (including failures), throttles, server errors
            return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": [ts], "Values": [vals[q["Id"]]]} for q in kw["MetricDataQueries"]]}
    a = NamespaceAdapter(CW(), "x", "N", {}, {"requests": ("Requests", "Sum", {}), "throttles": ("Throttles", "Sum", {}), "server_errors": ("Errors", "Sum", {})},
                         requests_include_throttles=True)
    s = a.fetch(NOW - dt.timedelta(minutes=5), NOW)
    assert list(s["requests"].values())[0] == 70.0                    # 100 - 30 throttled; the 50 server errors stay in the request count
    assert list(s["throttles"].values())[0] == 30.0
    from tal_advisor.signals import summarize
    w = summarize(s, int((NOW - dt.timedelta(minutes=5)).timestamp() // 60), HI)
    assert w.attempts == 100.0 and w.error_rate == 0.8 and w.server_error_rate <= 1.0   # never above 100% of attempts


def test_cold_start_burst_after_healthy_minutes_is_detected_from_real_numbers():
    """Numbers from a real run: a healthy baseline around 2.5 s, then two healthy minutes, then cold-start minutes at 13 s.
    A request-weighted window average diluted this to 1.87x baseline and missed it."""
    base = {o: {**BASE, "requests": 60, "p95": 2500, "cold_starts": 0} for o in range(14, 190)}
    cur = {4: {"requests": 48, "p95": 3493, "cold_starts": 2}, 3: {"requests": 66, "p95": 2650, "cold_starts": 2},
           2: {"requests": 22, "p95": 13098, "cold_starts": 15}, 1: {"requests": 11, "p95": 13969, "cold_starts": 10}}
    cur = {o: {**{k: 0 for k in ("throttles", "server_errors", "client_errors")}, "input_tokens": 100000, "output_tokens": 3000, **v} for o, v in cur.items()}
    r = _run_series(series_with({**base, **cur}))
    assert r.diagnosis.cls == C.COLD_START, r.diagnosis.summary
    # the first alarm can fire after only one bad minute: still caught
    r1 = _run_series(series_with({**base, **{k: v for k, v in cur.items() if k >= 2}}))
    assert r1.diagnosis.cls == C.COLD_START


def test_a_single_stray_slow_request_does_not_count_as_a_latency_peak():
    base = {o: {**BASE, "requests": 60, "p95": 2500} for o in range(14, 190)}
    cur = {o: {**BASE, "requests": 60, "p95": 2500} for o in range(2, 6)} | {1: {**BASE, "requests": 1, "p95": 20000}}
    assert _run_series(series_with({**base, **cur})).diagnosis.cls == C.HEALTHY


def test_an_earlier_incident_does_not_outvote_a_new_one():
    """Real sequence: capacity errors ended 8 minutes ago, then a cold-start burst. A longer window mixed them and called it capacity."""
    base = {o: {**BASE, "requests": 60, "p95": 2500} for o in range(14, 190)}
    old = {o: {**BASE, "requests": 150, "server_errors": 120, "p95": 700} for o in (9, 8, 7)}                 # ended 7+ minutes ago
    new = {o: {**BASE, "requests": 40, "p95": 12000, "cold_starts": 8} for o in (2, 1)}
    r = _run_series(series_with({**base, **old, **new}))
    assert r.diagnosis.cls == C.COLD_START, r.diagnosis.summary


# ---- a failure that already stopped must not outvote the one happening now (real sequence from the demo: token throttling, then capacity errors)
def _mixed(old_offsets, new_offsets, old: dict, new: dict):
    base = {o: {**BASE, "requests": 60, "p95": 2500} for o in range(14, 190)}
    return series_with({**base, **{o: {**BASE, "requests": 60, **old} for o in old_offsets}, **{o: {**BASE, "requests": 60, **new} for o in new_offsets}})


def test_capacity_errors_now_win_over_throttling_that_just_stopped():
    s = _mixed((5, 4, 3), (2, 1), {"throttles": 48, "throttles_tpm": 48}, {"server_errors": 69})     # 144 throttles earlier, 138 5xx now
    full = _run_series(s)
    assert full.diagnosis.cls == C.CAPACITY_5XX, full.diagnosis.summary
    assert any("has stopped" in c for c in full.diagnosis.caveats)


def test_throttling_now_wins_over_capacity_errors_that_just_stopped():
    s = _mixed((5, 4, 3), (2, 1), {"server_errors": 69}, {"throttles": 48, "throttles_tpm": 48})
    assert _run_series(s).diagnosis.cls == C.TPM_THROTTLE


def test_a_failure_that_is_still_going_is_not_demoted():
    s = _mixed((5, 4, 3, 2, 1), (), {"throttles": 48, "throttles_tpm": 48}, {})
    r = _run_series(s)
    assert r.diagnosis.cls == C.TPM_THROTTLE and not any("has stopped" in c for c in r.diagnosis.caveats)


def test_quiet_last_minutes_keep_the_diagnosis_of_the_window():
    s = _mixed((5, 4, 3), (), {"throttles": 48, "throttles_tpm": 48}, {})     # nothing at all in the latest two minutes
    assert _run_series(s).diagnosis.cls == C.TPM_THROTTLE


def test_both_failures_active_at_once_keep_the_larger_one():
    s = _mixed((5, 4, 3, 2, 1), (), {"throttles": 48, "throttles_tpm": 48, "server_errors": 20}, {})
    assert _run_series(s).diagnosis.cls == C.TPM_THROTTLE
