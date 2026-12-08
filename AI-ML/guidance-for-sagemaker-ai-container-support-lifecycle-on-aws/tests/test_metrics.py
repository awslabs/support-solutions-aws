# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from datetime import datetime, timezone

import pytest

from src.collector.config import Settings
from src.collector.metrics import emit_metrics

RUN = datetime(2026, 11, 3, tzinfo=timezone.utc)

RECORDS = [
    {"band": "PAST_EOL", "days_to_eol": -10, "framework": "pytorch-inference",
     "target_account": "111", "target_region": "us-east-1", "source_name": "ep1"},
    {"band": "RUNWAY", "days_to_eol": 30, "framework": "djl-inference",
     "target_account": "111", "target_region": "us-east-1", "source_name": "ep2"},
    {"band": "SUPPORTED", "days_to_eol": 300, "framework": "djl-inference",
     "target_account": "222", "target_region": "us-west-2", "source_name": "ep3"},
    {"band": "UNKNOWN", "days_to_eol": None, "framework": None,
     "target_account": "222", "target_region": "us-west-2", "source_name": "ep4"},
]


def _settings(strategy):
    return Settings(
        regions=("us-east-1",),
        spoke_role_arns=(),
        external_id=None,
        allowed_spoke_role_arn_pattern="",
        scan_self=True,
        metric_namespace="SageMaker/ContainerEOL",
        metric_strategy=strategy,
        alert_lead_days=90,
        metadata_max_age_days=30,
        alert_topic_arn=None,
        max_retry_attempts=5,
        retry_mode="standard",
    )


class FakeCloudWatch:
    def __init__(self):
        self.batches = []

    def put_metric_data(self, Namespace, MetricData):
        self.batches.append((Namespace, MetricData))


def test_emf_emits_band_lines_and_summary():
    lines = []
    count = emit_metrics(RECORDS, _settings("emf"), run_time=RUN, failed_targets=2, emf_sink=lines.append)
    assert count == 5  # 4 bands + 1 summary line
    parsed = [json.loads(line) for line in lines]
    bands = {p["Band"]: p["ImageCount"] for p in parsed if "Band" in p}
    assert bands == {"PAST_EOL": 1, "RUNWAY": 1, "SUPPORTED": 1, "UNKNOWN": 1}
    summary = next(p for p in parsed if "ImagesScanned" in p)
    assert summary["ImagesScanned"] == 4
    assert summary["FailedTargets"] == 2
    # idempotent timestamp derived from run_time
    assert parsed[0]["_aws"]["Timestamp"] == int(RUN.timestamp() * 1000)


def test_aggregate_puts_band_and_framework_counts():
    cw = FakeCloudWatch()
    count = emit_metrics(RECORDS, _settings("aggregate"), run_time=RUN, failed_targets=1, cloudwatch=cw)
    data = [d for _, md in cw.batches for d in md]
    names = [d["MetricName"] for d in data]
    assert names.count("ImageCount") >= 4
    assert "ImagesScanned" in names and "FailedTargets" in names
    assert all(d["Timestamp"] == RUN for d in data)  # idempotent
    assert count == len(data)


def test_per_endpoint_one_datapoint_per_numeric_record():
    cw = FakeCloudWatch()
    emit_metrics(RECORDS, _settings("per-endpoint"), run_time=RUN, failed_targets=0, cloudwatch=cw)
    data = [d for _, md in cw.batches for d in md]
    days_points = [d for d in data if d["MetricName"] == "DaysToEOL"]
    assert len(days_points) == 3  # UNKNOWN (days None) skipped
    assert {x["Name"] for x in days_points[0]["Dimensions"]} == {
        "Account", "Region", "Framework", "Source"
    }


def test_unknown_strategy_raises():
    with pytest.raises(ValueError):
        emit_metrics(RECORDS, _settings("bogus"), run_time=RUN)


def test_per_endpoint_batches_over_1000():
    cw = FakeCloudWatch()
    many = [
        {
            "band": "SUPPORTED",
            "days_to_eol": 100,
            "framework": "djl-inference",
            "target_account": "1",
            "target_region": "us-east-1",
            "source_name": f"ep{i}",
        }
        for i in range(1500)
    ]
    emit_metrics(many, _settings("per-endpoint"), run_time=RUN, cloudwatch=cw)
    # 1500 DaysToEOL + 1 FailedTargets = 1501 -> two batches
    assert len(cw.batches) == 2
    assert len(cw.batches[0][1]) == 1000
    assert len(cw.batches[1][1]) == 501
