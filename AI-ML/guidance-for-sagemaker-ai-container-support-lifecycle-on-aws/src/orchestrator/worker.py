# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Per-target worker Lambda for the org-wide fan-out (v2).

The Step Functions Distributed Map invokes this once per target. It scans one
(account, Region) read-only, writes that target's per-image records to the
results bucket, and returns a compact summary. The scan itself reuses the
collector's own per-target routine, so classification stays identical to the
single-Lambda path.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

import boto3

try:  # pragma: no cover - exercised via one of the two import paths
    from collector.config import Settings
    from collector.handler import _scan_target
    from collector.targets import Target
    from eol.remote_data import load_current_metadata
    from orchestrator.keys import result_key
except ImportError:  # pragma: no cover
    from src.collector.config import Settings
    from src.collector.handler import _scan_target
    from src.collector.targets import Target
    from src.eol.remote_data import load_current_metadata
    from src.orchestrator.keys import result_key


def _now(run_time: str | None) -> date:
    if run_time:
        try:
            return datetime.fromisoformat(run_time.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return datetime.now().date()


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Scan one target and persist its records. ``event`` carries the target + run manifest."""
    settings = Settings.from_env()
    metadata = load_current_metadata(settings.data_bucket)

    run_id = event["run_id"]
    bucket = event.get("bucket") or settings.results_bucket
    now = _now(event.get("run_time"))

    item = event["target"]
    target = Target(
        region=item["region"], role_arn=item.get("role_arn"), account_id=item.get("account_id")
    )
    ok, summary, records = _scan_target(target, settings, metadata, now)

    key = result_key(run_id, target.account_id, target.region)
    boto3.client("s3").put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps({"ok": ok, "summary": summary, "records": records}).encode("utf-8"),
        ContentType="application/json",
    )
    return {
        "ok": ok,
        "account": target.account_id,
        "region": target.region,
        "image_count": len(records),
        "key": key,
    }
