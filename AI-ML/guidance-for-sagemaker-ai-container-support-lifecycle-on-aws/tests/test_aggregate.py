# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import io
import json

import src.orchestrator.aggregate as A


class _Paginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **kwargs):
        yield from self._pages


class FakeS3:
    def __init__(self, objs):
        self._objs = objs

    def get_paginator(self, op):
        assert op == "list_objects_v2"
        return _Paginator([{"Contents": [{"Key": k} for k in self._objs]}])

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self._objs[Key])}


class FakeBoto:
    def __init__(self, s3):
        self._s3 = s3

    def client(self, name, **kwargs):
        return self._s3


def test_aggregate_reads_results_and_emits(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")  # metric_strategy defaults to emf
    r1 = json.dumps({"ok": True, "summary": {}, "records": [{"band": "PAST_EOL"}]}).encode()
    r2 = json.dumps({"ok": False, "summary": {}, "records": []}).encode()
    s3 = FakeS3(
        {
            "runs/run-1/results/111_us-east-1.json": r1,
            "runs/run-1/results/222_us-east-1.json": r2,
        }
    )
    monkeypatch.setattr(A, "boto3", FakeBoto(s3))

    captured = {}

    def fake_emit(records, settings, *, run_time, failed_targets, cloudwatch):
        captured["records"] = records
        captured["failed"] = failed_targets

    monkeypatch.setattr(A, "emit_metrics", fake_emit)

    out = A.handler({"run_id": "run-1", "bucket": "eol-results", "run_time": "2026-11-12T00:00:00Z"}, None)

    assert out["targets_ok"] == 1
    assert out["targets_failed"] == 1
    assert out["images"] == 1
    assert captured["failed"] == 1
    assert len(captured["records"]) == 1


def test_aggregate_emits_alerts_and_inventory(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    monkeypatch.setenv("METRIC_STRATEGY", "aggregate")  # builds a CloudWatch client
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:us-east-1:111111111111:eol")
    monkeypatch.setenv("STATE_TABLE_NAME", "eol-state")
    monkeypatch.setenv("INVENTORY_BUCKET", "eol-inv")
    r1 = json.dumps({"ok": True, "records": [{"band": "RUNWAY"}]}).encode()
    s3 = FakeS3({"runs/run-2/results/111_us-east-1.json": r1})
    monkeypatch.setattr(A, "boto3", FakeBoto(s3))

    calls = {}
    monkeypatch.setattr(A, "emit_metrics", lambda *a, **k: calls.setdefault("emit", True))
    monkeypatch.setattr(A, "DynamoStateStore", lambda *a, **k: "store")
    monkeypatch.setattr(A, "process_alerts", lambda *a, **k: calls.setdefault("alerts", True))
    monkeypatch.setattr(A, "write_reports", lambda *a, **k: calls.setdefault("inv", True))

    out = A.handler({"run_id": "run-2", "run_time": "2026-11-12T00:00:00Z"}, None)
    assert out["images"] == 1
    assert calls == {"emit": True, "alerts": True, "inv": True}


class PrefixedS3(FakeS3):
    """FakeS3 that honors the list prefix and raises for a missing object."""

    def get_paginator(self, op):
        objs = self._objs

        class _P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in objs if k.startswith(Prefix)]}

        return _P()

    def get_object(self, Bucket, Key):
        if Key not in self._objs:
            raise KeyError(Key)
        return super().get_object(Bucket, Key)


def _run(monkeypatch, objs, event):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    monkeypatch.setattr(A, "boto3", FakeBoto(PrefixedS3(objs)))
    captured = {}
    monkeypatch.setattr(
        A, "emit_metrics", lambda records, settings, **kw: captured.update(failed=kw["failed_targets"])
    )
    out = A.handler(event, None)
    return out, captured


def test_targets_without_a_result_count_as_failed(monkeypatch):
    # Three targets, but the worker for 333 crashed and wrote nothing.
    targets = [
        {"account_id": "111", "region": "us-east-1", "role_arn": "r1"},
        {"account_id": "222", "region": "us-east-1", "role_arn": "r2"},
        {"account_id": "333", "region": "us-east-1", "role_arn": "r3"},
    ]
    ok = json.dumps({"ok": True, "records": [{"band": "SUPPORTED"}]}).encode()
    objs = {
        "runs/run-3/targets.json": json.dumps(targets).encode(),
        "runs/run-3/results/111_us-east-1.json": ok,
        "runs/run-3/results/222_us-east-1.json": json.dumps({"ok": False, "records": []}).encode(),
    }
    event = {"run_id": "run-3", "run_time": "2026-11-12T00:00:00Z", "targets_key": "runs/run-3/targets.json"}
    out, captured = _run(monkeypatch, objs, event)
    assert out["targets_ok"] == 1
    assert out["targets_failed"] == 2  # 222 reported failure, 333 left no result
    assert captured["failed"] == 2


def test_hub_account_target_without_account_id_is_matched(monkeypatch):
    targets = [{"account_id": None, "region": "us-west-2", "role_arn": None}]
    objs = {
        "runs/run-4/targets.json": json.dumps(targets).encode(),
        "runs/run-4/results/self_us-west-2.json": json.dumps({"ok": True, "records": []}).encode(),
    }
    event = {"run_id": "run-4", "run_time": "2026-11-12T00:00:00Z", "targets_key": "runs/run-4/targets.json"}
    out, _ = _run(monkeypatch, objs, event)
    assert out["targets_failed"] == 0


def test_unreadable_target_list_does_not_break_the_run(monkeypatch):
    objs = {"runs/run-5/results/111_us-east-1.json": json.dumps({"ok": True, "records": []}).encode()}
    event = {"run_id": "run-5", "run_time": "2026-11-12T00:00:00Z", "targets_key": "runs/run-5/targets.json"}
    out, captured = _run(monkeypatch, objs, event)
    assert out["targets_ok"] == 1
    assert out["targets_failed"] == 0
    assert captured["failed"] == 0
