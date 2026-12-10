# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Aggregator Lambda for the org-wide fan-out (v2).

Runs after the Distributed Map. It reads every per-target result for a run from
the results bucket, then produces the same surface the single-Lambda collector
does over the combined records: inventory metrics, band-transition alerts, and
the optional private HTML inventory.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import boto3

try:  # pragma: no cover - exercised via one of the two import paths
    from collector.alerts import process_alerts
    from collector.config import Settings
    from collector.inventory import write_reports
    from collector.metrics import emit_metrics
    from collector.state import DynamoStateStore
    from collector.targets import retry_config
    from orchestrator.keys import expected_result_keys, results_prefix
except ImportError:  # pragma: no cover
    from src.collector.alerts import process_alerts
    from src.collector.config import Settings
    from src.collector.inventory import write_reports
    from src.collector.metrics import emit_metrics
    from src.collector.state import DynamoStateStore
    from src.collector.targets import retry_config
    from src.orchestrator.keys import expected_result_keys, results_prefix

logger = logging.getLogger(__name__)


def _read_results(
    s3: Any, bucket: str, run_id: str
) -> tuple[list[dict[str, Any]], int, int, set[str]]:
    """Read every result file. Returns records, ok count, failed count, and the keys seen."""
    records: list[dict[str, Any]] = []
    succeeded = failed = 0
    seen: set[str] = set()
    prefix = results_prefix(run_id)
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            seen.add(obj["Key"])
            body = s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
            data = json.loads(body)
            records.extend(data.get("records", []))
            if data.get("ok"):
                succeeded += 1
            else:
                failed += 1
    return records, succeeded, failed, seen


def _count_missing(
    s3: Any, bucket: str, run_id: str, targets_key: str | None, seen: set[str]
) -> int:
    """Count targets that produced no result file.

    A worker that crashes, times out, or is skipped after retries never writes
    its result, so without this the failed-target metric would undercount.
    Returns 0 when the target list is not provided or cannot be read; the run
    then reports only the failures the workers themselves recorded.
    """
    if not targets_key:
        return 0
    try:
        body = s3.get_object(Bucket=bucket, Key=targets_key)["Body"].read()
        targets = json.loads(body)
        missing = expected_result_keys(run_id, targets) - seen
    except Exception as exc:  # noqa: BLE001 - accounting must not break the run
        logger.warning("could not read target list for failure accounting: %s", exc)
        return 0
    if missing:
        logger.warning("targets without a result: %s", json.dumps(sorted(missing)))
    return len(missing)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Aggregate all per-target results for the run and emit the surface."""
    settings = Settings.from_env()
    run_id = event["run_id"]
    bucket = event.get("bucket") or settings.results_bucket
    run_time_raw = event.get("run_time")
    run_time = (
        datetime.fromisoformat(run_time_raw.replace("Z", "+00:00"))
        if run_time_raw
        else datetime.now(timezone.utc)
    )

    s3 = boto3.client("s3", config=retry_config(settings))
    records, succeeded, failed, seen = _read_results(s3, bucket, run_id)
    failed += _count_missing(s3, bucket, run_id, event.get("targets_key"), seen)

    cloudwatch = None
    if settings.metric_strategy != "emf":
        cloudwatch = boto3.client("cloudwatch", config=retry_config(settings))
    emit_metrics(records, settings, run_time=run_time, failed_targets=failed, cloudwatch=cloudwatch)

    if settings.alert_topic_arn and settings.state_table_name:
        state_store = DynamoStateStore(
            settings.state_table_name, boto3.client("dynamodb", config=retry_config(settings))
        )
        process_alerts(
            records,
            settings,
            run_time=run_time,
            state_store=state_store,
            sns_client=boto3.client("sns", config=retry_config(settings)),
        )

    if settings.inventory_bucket:
        write_reports(records, run_time, settings.inventory_bucket, s3)

    return {"run_id": run_id, "targets_ok": succeeded, "targets_failed": failed, "images": len(records)}
