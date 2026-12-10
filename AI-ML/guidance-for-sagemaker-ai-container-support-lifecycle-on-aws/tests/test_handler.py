# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import src.collector.handler as H
from src.collector.discovery import ImageSource
from src.collector.handler import _run_time
from src.collector.targets import Target

IMG = "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.36.0-lmi"


def test_run_time_uses_event_time_and_falls_back():
    assert _run_time({"time": "2026-11-03T00:00:00Z"}).year == 2026
    assert _run_time({"time": "not-a-date"}) is not None  # bad string -> now, no raise
    assert _run_time({}) is not None  # no time -> now
    assert _run_time("not-a-dict") is not None  # non-dict -> now


def test_handler_wires_targets_enumeration_scan_and_metrics(monkeypatch):
    monkeypatch.setenv("SCAN_REGIONS", "us-east-1")

    targets = [
        Target("us-east-1", None, "123456789012"),
        Target("us-east-1", "arn:aws:iam::333333333333:role/eol-spoke", "333333333333"),
    ]
    monkeypatch.setattr(H, "resolve_targets", lambda s: targets)

    def fake_client(target, settings):
        if target.account_id == "333333333333":
            raise RuntimeError("assume failed")
        return "SM"

    monkeypatch.setattr(H, "sagemaker_client_for", fake_client)
    monkeypatch.setattr(
        H,
        "enumerate_images",
        lambda sm: {"images": [ImageSource(IMG, "endpoint", "ep1", "m1")], "errors": []},
    )

    captured = {}

    def fake_emit(records, settings, *, run_time=None, failed_targets=0, cloudwatch=None):
        captured["records"] = records
        captured["failed_targets"] = failed_targets
        captured["run_time"] = run_time
        return 0

    monkeypatch.setattr(H, "emit_metrics", fake_emit)

    out = H.handler({"time": "2026-11-03T00:00:00Z"}, None)

    assert len(out["succeeded"]) == 1
    assert out["succeeded"][0]["image_count"] == 1
    assert len(out["failed"]) == 1
    assert out["failed"][0]["error"] == "assume failed"
    assert len(out["records"]) == 1

    record = out["records"][0]
    assert record["source_type"] == "endpoint"
    assert record["source_name"] == "ep1"
    assert record["target_region"] == "us-east-1"
    assert "band" in record

    # metrics received the records and the failed-target count
    assert captured["failed_targets"] == 1
    assert len(captured["records"]) == 1
    # idempotent run time taken from the EventBridge scheduled time
    assert captured["run_time"].year == 2026
    assert captured["run_time"].month == 11
    assert captured["run_time"].day == 3


def test_handler_builds_cloudwatch_for_put_strategy(monkeypatch):
    monkeypatch.setenv("METRIC_STRATEGY", "aggregate")
    monkeypatch.setattr(H, "resolve_targets", lambda s: [])

    created = {}

    class FakeBoto:
        def client(self, name, **kwargs):
            created["name"] = name
            return "CW"

    monkeypatch.setattr(H, "boto3", FakeBoto())

    def fake_emit(records, settings, *, run_time=None, failed_targets=0, cloudwatch=None):
        created["cloudwatch"] = cloudwatch
        return 0

    monkeypatch.setattr(H, "emit_metrics", fake_emit)

    out = H.handler({}, None)
    assert created["name"] == "cloudwatch"
    assert created["cloudwatch"] == "CW"
    assert out["records"] == []


def test_handler_runs_alerts_and_inventory(monkeypatch):
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:us-east-1:111:eol")
    monkeypatch.setenv("STATE_TABLE_NAME", "eol-state")
    monkeypatch.setenv("INVENTORY_BUCKET", "eol-bucket")

    monkeypatch.setattr(H, "resolve_targets", lambda s: [Target("us-east-1", None, "111")])
    monkeypatch.setattr(H, "sagemaker_client_for", lambda t, s: "SM")
    monkeypatch.setattr(
        H,
        "enumerate_images",
        lambda sm: {"images": [ImageSource(IMG, "endpoint", "ep1", "m1")], "errors": []},
    )
    monkeypatch.setattr(H, "emit_metrics", lambda *a, **k: 0)

    class FakeBoto:
        def client(self, name, **kwargs):
            return f"{name}-client"

    monkeypatch.setattr(H, "boto3", FakeBoto())

    captured = {}

    def fake_process(records, settings, *, run_time, state_store, sns_client):
        captured["sns"] = sns_client
        captured["records"] = len(records)
        return records

    def fake_write(records, run_time, bucket, s3):
        captured["bucket"] = bucket
        captured["s3"] = s3
        return []

    monkeypatch.setattr(H, "process_alerts", fake_process)
    monkeypatch.setattr(H, "write_reports", fake_write)

    out = H.handler({"time": "2026-11-03T00:00:00Z"}, None)

    assert captured["sns"] == "sns-client"  # SNS client built and passed
    assert captured["records"] == 1
    assert captured["bucket"] == "eol-bucket"
    assert captured["s3"] == "s3-client"  # S3 client built for the report
    assert len(out["records"]) == 1


def test_handler_scans_targets_in_parallel_and_keeps_order(monkeypatch):
    import threading

    monkeypatch.setenv("MAX_CONCURRENT_TARGETS", "3")
    targets = [Target(f"us-east-{i}", None, f"11112222333{i}") for i in range(1, 4)]
    monkeypatch.setattr(H, "resolve_targets", lambda s: targets)
    monkeypatch.setattr(H, "sagemaker_client_for", lambda t, s: t)

    # All three scans must be in flight at once to pass the barrier; a
    # sequential loop would time out here and report every target as failed.
    barrier = threading.Barrier(3, timeout=5)

    def fake_enumerate(sm):
        barrier.wait()
        return {"images": [ImageSource(IMG, "endpoint", sm.region, "m")], "errors": []}

    monkeypatch.setattr(H, "enumerate_images", fake_enumerate)
    monkeypatch.setattr(H, "emit_metrics", lambda *a, **k: 0)

    out = H.handler({"time": "2026-11-03T00:00:00Z"}, None)

    assert out["failed"] == []
    assert [s["region"] for s in out["succeeded"]] == ["us-east-1", "us-east-2", "us-east-3"]
    assert [r["source_name"] for r in out["records"]] == ["us-east-1", "us-east-2", "us-east-3"]

class _Sts:
    def __init__(self, account=None, error=None):
        self.account, self.error, self.calls = account, error, 0

    def get_caller_identity(self):
        self.calls += 1
        if self.error:
            raise self.error
        return {"Account": self.account}


class _BotoWithSts:
    def __init__(self, sts):
        self.sts = sts

    def client(self, name, **kwargs):
        return self.sts if name == "sts" else f"{name}-client"


def _scan_with(monkeypatch, targets, sts):
    monkeypatch.setattr(H, "resolve_targets", lambda s: targets)
    monkeypatch.setattr(H, "boto3", _BotoWithSts(sts))
    monkeypatch.setattr(H, "sagemaker_client_for", lambda t, s: "SM")
    monkeypatch.setattr(
        H, "enumerate_images", lambda sm: {"images": [ImageSource(IMG, "endpoint", "ep1", "m1")], "errors": []}
    )
    monkeypatch.setattr(H, "emit_metrics", lambda *a, **k: 0)
    return H.handler({"time": "2026-11-03T00:00:00Z"}, None)


def test_a_single_account_scan_is_named_by_the_account_it_ran_in_not_the_image_registry(monkeypatch):
    sts = _Sts("123456789012")
    out = _scan_with(monkeypatch, [Target("us-east-1", None, None)], sts)
    record = out["records"][0]
    assert record["target_account"] == "123456789012"
    assert record["account"] == "763104351884"  # the registry that owns the image, kept as it was
    assert out["succeeded"][0]["account"] == "123456789012"


def test_a_failed_account_lookup_does_not_stop_the_scan_or_borrow_the_registry_account(monkeypatch):
    sts = _Sts(error=RuntimeError("no network"))
    out = _scan_with(monkeypatch, [Target("us-east-1", None, None)], sts)
    assert len(out["records"]) == 1 and out["failed"] == []
    assert out["records"][0]["target_account"] is None


def test_spoke_targets_keep_their_own_account_and_do_not_call_sts_for_the_hub(monkeypatch):
    sts = _Sts("123456789012")
    spoke = Target("us-east-1", "arn:aws:iam::111111111111:role/eol-spoke", "111111111111")
    out = _scan_with(monkeypatch, [spoke], sts)
    assert out["records"][0]["target_account"] == "111111111111"
    assert sts.calls == 0


def test_the_account_is_read_once_for_all_regions_of_the_hub(monkeypatch):
    sts = _Sts("123456789012")
    out = _scan_with(monkeypatch, [Target("us-east-1", None, None), Target("us-west-2", None, None)], sts)
    assert sts.calls == 1
    assert {r["target_account"] for r in out["records"]} == {"123456789012"}
