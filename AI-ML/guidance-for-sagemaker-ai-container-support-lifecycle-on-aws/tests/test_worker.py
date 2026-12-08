# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import pytest

import src.orchestrator.worker as W


class FakeS3:
    def __init__(self):
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


class FakeBoto:
    def __init__(self, s3):
        self._s3 = s3

    def client(self, name, **kwargs):
        return self._s3


def test_worker_scans_and_persists(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    record = {"band": "PAST_EOL", "image_uri": "x", "target_account": "111", "target_region": "us-east-1"}

    monkeypatch.setattr(
        W,
        "_scan_target",
        lambda target, settings, metadata, now: (
            True,
            {"account": target.account_id, "region": target.region, "image_count": 1, "resource_errors": []},
            [record],
        ),
    )
    monkeypatch.setattr(W, "load_current_metadata", lambda bucket: object())
    s3 = FakeS3()
    monkeypatch.setattr(W, "boto3", FakeBoto(s3))

    event = {
        "run_id": "run-1",
        "bucket": "eol-results",
        "run_time": "2026-11-12T00:00:00Z",
        "target": {"account_id": "111", "region": "us-east-1", "role_arn": None},
    }
    out = W.handler(event, None)

    assert out["ok"] is True
    assert out["image_count"] == 1
    assert out["key"] == "runs/run-1/results/111_us-east-1.json"
    put = s3.puts[0]
    assert put["Bucket"] == "eol-results"
    body = json.loads(put["Body"])
    assert body["records"][0]["band"] == "PAST_EOL"
    assert body["ok"] is True


def test_worker_failure_is_captured(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    monkeypatch.setattr(
        W,
        "_scan_target",
        lambda target, settings, metadata, now: (
            False,
            {"account": target.account_id, "region": target.region, "error": "assume failed"},
            [],
        ),
    )
    monkeypatch.setattr(W, "load_current_metadata", lambda bucket: object())
    s3 = FakeS3()
    monkeypatch.setattr(W, "boto3", FakeBoto(s3))

    out = W.handler(
        {
            "run_id": "r",
            "run_time": "not-a-date",  # exercises the timestamp fallback
            "target": {"account_id": "999", "region": "us-west-2", "role_arn": "arn:aws:iam::999:role/x"},
        },
        None,
    )
    assert out["ok"] is False
    assert out["image_count"] == 0
    assert json.loads(s3.puts[0]["Body"])["ok"] is False


def test_a_worker_with_invalid_configuration_raises_instead_of_recording_a_failed_target(monkeypatch):
    # The sandbox test plan crashes every worker this way on purpose, to exercise retries and the
    # failure tolerance of the state machine. A recorded failure would not do that.
    monkeypatch.setenv("ALERT_LEAD_DAYS", "abc")
    with pytest.raises(ValueError):
        W.handler({"run_id": "r1", "target": {"account_id": "111", "region": "us-east-1"}}, None)
