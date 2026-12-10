# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Collector Lambda entry point.

Invoked on an Amazon EventBridge schedule. For each target account/Region it
enumerates live container images (read-only), classifies each against the
bundled End-of-Life metadata, emits inventory metrics per the configured
MetricStrategy, and returns a per-target summary.

Targets are scanned in parallel on a bounded thread pool
(``MAX_CONCURRENT_TARGETS``), so a large multi-account fan-out fits within the
Lambda timeout. Results keep the target order, so output is deterministic.

Partial-failure tolerance: a target that fails is captured in ``failed`` and the
run continues, so one bad account/Region never sinks the whole run. Only an
unexpected, whole-run error propagates — Lambda's configured dead-letter queue
captures that event for investigation.

Idempotency: the run timestamp comes from the EventBridge scheduled time when
present, so a duplicate delivery writes the same metric datapoints rather than
double-counting.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import boto3

from .alerts import process_alerts
from .config import Settings
from .discovery import enumerate_images
from .inventory import write_reports
from .metrics import emit_metrics
from .records import build_record
from .state import DynamoStateStore
from .targets import resolve_targets, retry_config, sagemaker_client_for

# Dual-import shim: the deployed Lambda loads the package as ``eol`` (CodeUri
# src/), while tests load it as ``src.eol``.
try:  # pragma: no cover - exercised via one of the two import paths
    from eol.remote_data import load_current_metadata
except ImportError:  # pragma: no cover
    from src.eol.remote_data import load_current_metadata

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def _run_time(event: Any) -> datetime:
    """Use the EventBridge scheduled time for idempotency; fall back to now."""
    scheduled = event.get("time") if isinstance(event, dict) else None
    if scheduled:
        try:
            return datetime.fromisoformat(scheduled.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _own_account(settings: Settings) -> str | None:
    """The account this function runs in.

    A single-account scan has no spoke role to read the account from, and the record's own ``account`` is the
    account that owns the image registry, not the account being scanned. So the account is read from AWS STS,
    which needs no permission.
    """
    try:
        return boto3.client("sts", config=retry_config(settings)).get_caller_identity()["Account"]
    except Exception as exc:  # noqa: BLE001 - a missing account id must not stop the scan
        logger.warning("could not read the account id: %s", exc)
        return None
def _scan_target(
    target: Any, settings: Settings, metadata: Any, now: Any
) -> tuple[bool, dict[str, Any], list[dict[str, Any]]]:
    """Scan one (account, Region) target. Never raises: a failure is returned.

    Returns ``(ok, summary_or_error, records)``. Runs on a worker thread, so it
    builds its own clients (see ``sagemaker_client_for``) and shares no mutable
    state with other targets.
    """
    try:
        sm = sagemaker_client_for(target, settings)
        result = enumerate_images(sm)
        records: list[dict[str, Any]] = []
        for source in result["images"]:
            record = build_record(
                source,
                now=now,
                metadata=metadata,
                target_region=target.region,
                target_account=target.account_id,
                runway_days=settings.alert_lead_days,
                metadata_max_age_days=settings.metadata_max_age_days,
            )
            records.append(record)
        summary = {
            "account": target.account_id,
            "region": target.region,
            "image_count": len(result["images"]),
            "resource_errors": result["errors"],
        }
        return True, summary, records
    except Exception as exc:  # noqa: BLE001 - per-target partial-failure tolerance
        logger.warning(
            "target scan failed: %s",
            json.dumps({"account": target.account_id, "region": target.region, "error": str(exc)}),
        )
        return False, {"account": target.account_id, "region": target.region, "error": str(exc)}, []


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """EventBridge-scheduled entry point.

    Returns ``{"succeeded": [...], "failed": [...], "records": [...]}`` so a
    partial failure is observable rather than silent.
    """
    settings = Settings.from_env()
    metadata = load_current_metadata(settings.data_bucket)
    run_time = _run_time(event)
    now = run_time.date()

    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []

    targets = resolve_targets(settings)
    if any(t.role_arn is None and t.account_id is None for t in targets):
        own_account = _own_account(settings)
        targets = [
            replace(t, account_id=own_account) if t.role_arn is None and t.account_id is None else t
            for t in targets
        ]
    if targets:
        workers = max(1, min(settings.max_concurrent_targets, len(targets)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(
                pool.map(lambda t: _scan_target(t, settings, metadata, now), targets)
            )
        for ok, entry, target_records in results:
            (succeeded if ok else failed).append(entry)
            records.extend(target_records)

    cloudwatch = None
    if settings.metric_strategy != "emf":
        cloudwatch = boto3.client("cloudwatch", config=retry_config(settings))
    emit_metrics(
        records,
        settings,
        run_time=run_time,
        failed_targets=len(failed),
        cloudwatch=cloudwatch,
    )

    # Alert only on band transitions (needs durable state + a topic).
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

    # Write the private HTML and CSV inventory reports (not served anywhere).
    if settings.inventory_bucket:
        write_reports(
            records,
            run_time,
            settings.inventory_bucket,
            boto3.client("s3", config=retry_config(settings)),
        )

    logger.info(
        "collection complete: %s",
        json.dumps(
            {"targets_ok": len(succeeded), "targets_failed": len(failed), "images": len(records)}
        ),
    )
    return {"succeeded": succeeded, "failed": failed, "records": records}
