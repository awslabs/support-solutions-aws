# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
import json

import src.orchestrator.worker as W
from src.orchestrator.keys import expected_result_keys, result_key, results_prefix


def test_result_key_layout():
    assert result_key("run-1", "111", "us-east-1") == "runs/run-1/results/111_us-east-1.json"
    assert result_key("run-1", None, "us-east-1") == "runs/run-1/results/self_us-east-1.json"
    assert result_key("run-1", "111", "us-east-1").startswith(results_prefix("run-1"))


def test_expected_keys_collapse_duplicate_targets():
    targets = [
        {"account_id": "111", "region": "us-east-1", "role_arn": "a"},
        {"account_id": "111", "region": "us-east-1", "role_arn": "b"},
        {"account_id": None, "region": "us-east-1", "role_arn": None},
    ]
    assert expected_result_keys("run-1", targets) == {
        "runs/run-1/results/111_us-east-1.json",
        "runs/run-1/results/self_us-east-1.json",
    }


def test_worker_writes_exactly_the_key_the_aggregator_expects(monkeypatch):
    """The two modules must agree on the key, or every target would look missing."""

    class _S3:
        puts: list = []

        def put_object(self, **kw):
            self.puts.append(kw)

    class _Boto:
        def __init__(self, s3):
            self._s3 = s3

        def client(self, name, **kw):
            return self._s3

    s3 = _S3()
    s3.puts = []
    monkeypatch.setenv("RESULTS_BUCKET", "b")
    monkeypatch.setattr(W, "boto3", _Boto(s3))
    monkeypatch.setattr(W, "load_current_metadata", lambda bucket: object())
    monkeypatch.setattr(W, "_scan_target", lambda *a: (True, {}, []))
    target = {"account_id": "222", "region": "eu-west-1", "role_arn": None}
    W.handler({"run_id": "r9", "run_time": "2026-11-12T00:00:00Z", "target": target}, None)
    assert {p["Key"] for p in s3.puts} == expected_result_keys("r9", [target])
    assert json.loads(s3.puts[0]["Body"])["ok"] is True
