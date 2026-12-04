# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import pytest

from qs_verify import framework as fw


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_poll_returns_the_first_truthy_value():
    clock, calls = Clock(), []

    def fn():
        calls.append(clock.now)
        return "found" if len(calls) == 3 else None

    assert fw.poll(fn, 10, 1, clock=clock, sleep=clock.sleep) == "found"
    assert calls == [0.0, 1.0, 2.0]


def test_poll_gives_up_at_the_timeout_and_returns_the_last_value():
    clock = Clock()
    assert fw.poll(lambda: None, 3, 1, clock=clock, sleep=clock.sleep) is None
    assert clock.now == 3


def spec(check_id, group, fn, spends_model=False):
    return fw.CheckSpec(check_id, group, check_id, fn, spends_model)


def test_run_checks_maps_each_outcome_to_a_status():
    def ok(ctx):
        return {"detail": "fine", "n": 1}

    def failed(ctx):
        raise fw.CheckFailed("broken", {"why": "x"})

    def skipped(ctx):
        raise fw.CheckSkipped("not applicable")

    def pending(ctx):
        raise fw.CheckPending("later")

    def crashed(ctx):
        raise KeyError("boom")

    specs = [spec("a", "g", ok), spec("b", "g", failed), spec("c", "g", skipped), spec("d", "g", pending),
             spec("e", "g", crashed)]
    results = fw.run_checks(specs, None)
    assert [r.status for r in results] == [fw.PASS, fw.FAIL, fw.SKIP, fw.PENDING, fw.FAIL]
    assert results[0].detail == "fine" and results[0].evidence == {"n": 1}
    assert results[1].evidence == {"why": "x"}
    assert "KeyError" in results[4].detail


def test_model_checks_are_skipped_when_model_calls_are_off():
    ran = []
    specs = [spec("m", "g", lambda ctx: ran.append(1), spends_model=True), spec("n", "g", lambda ctx: ran.append(2))]
    results = fw.run_checks(specs, None, allow_model=False)
    assert ran == [2]
    assert results[0].status == fw.SKIP and "model calls disabled" in results[0].detail


def test_select_filters_by_group_or_id_and_rejects_typos():
    specs = [spec("a", "g1", None), spec("b", "g1", None), spec("c", "g2", None)]
    assert [s.id for s in fw.select(specs, only=["g1"])] == ["a", "b"]
    assert [s.id for s in fw.select(specs, only=["g1"], skip=["b"])] == ["a"]
    assert [s.id for s in fw.select(specs, skip=["g2"])] == ["a", "b"]
    with pytest.raises(ValueError, match="Unknown check or group: nope"):
        fw.select(specs, only=["nope"])


def results_with(*statuses):
    return [fw.CheckResult(str(i), "g", "t", s) for i, s in enumerate(statuses)]


def test_report_counts_and_exit_code():
    report = fw.build_report(results_with(fw.PASS, fw.SKIP, fw.PENDING), {"stack": "s"})
    assert report["summary"] == {"pass": 1, "fail": 0, "skip": 1, "pending": 1, "total": 3, "ok": True}  # nosec B105 - test value, not a credential
    assert report["stack"] == "s" and len(report["checks"]) == 3
    assert fw.exit_code(report) == 0
    assert fw.exit_code(report, strict=True) == 1


def test_any_failure_makes_the_exit_code_non_zero():
    report = fw.build_report(results_with(fw.PASS, fw.FAIL), {})
    assert report["summary"]["ok"] is False
    assert fw.exit_code(report) == 1


def test_registry_ids_are_unique_and_every_check_has_a_group():
    from qs_verify import checks_core, checks_tier2  # noqa: F401

    ids = [s.id for s in fw.REGISTRY]
    assert len(ids) == len(set(ids))
    assert all(s.group for s in fw.REGISTRY)
    assert {"multi_account", "plugins", "fleet", "coverage", "isolation", "audit", "limits", "increase", "infra",
            "archive", "api"} <= {s.group for s in fw.REGISTRY}
