# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Emit End-of-Life inventory metrics, honoring the configured MetricStrategy.

Cardinality is the cost lever (custom metrics are billed per unique
metric+dimension combination), so the strategy picks the trade-off:

  * ``emf``          CloudWatch Embedded Metric Format to stdout; one line per
                     band plus a run-summary line. Fixed, low cardinality;
                     CloudWatch extracts the metrics from the Lambda's logs, so
                     there are no PutMetricData calls.
  * ``aggregate``    PutMetricData with counts per band and per (framework,
                     band). Low, bounded cardinality.
  * ``per-endpoint`` PutMetricData with a DaysToEOL datapoint per image/source.
                     High cardinality and cost at fleet scale — opt in
                     deliberately. See the README cost section.

Timestamps use the run time (the EventBridge scheduled time when available) so a
duplicate delivery writes the same datapoints rather than double-counting
(idempotent emission).
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

_BANDS = ("PAST_EOL", "RUNWAY", "SUPPORTED", "UNKNOWN")
_PUT_BATCH = 1000  # PutMetricData accepts up to 1000 datapoints per call.


def emit_metrics(
    records: list[dict[str, Any]],
    settings: Any,
    *,
    run_time: datetime | None = None,
    failed_targets: int = 0,
    cloudwatch: Any | None = None,
    emf_sink: Callable[[str], None] | None = None,
) -> int:
    """Emit inventory metrics for ``records`` per ``settings.metric_strategy``.

    Returns the number of EMF lines (emf) or datapoints (put) emitted. The
    ``cloudwatch`` client and ``emf_sink`` are injectable for tests.
    """
    run_time = run_time or datetime.now(timezone.utc)
    strategy = settings.metric_strategy
    if strategy == "emf":
        return _emit_emf(records, settings, failed_targets, run_time, emf_sink or print)
    if strategy == "aggregate":
        return _emit_aggregate(records, settings, failed_targets, run_time, cloudwatch)
    if strategy == "per-endpoint":
        return _emit_per_endpoint(records, settings, failed_targets, run_time, cloudwatch)
    raise ValueError(f"unknown MetricStrategy: {strategy!r}")


def _band_counts(records: list[dict[str, Any]]) -> Counter:
    return Counter(r.get("band", "UNKNOWN") for r in records)


def _emit_emf(records, settings, failed_targets, run_time, sink) -> int:
    ts = int(run_time.timestamp() * 1000)
    counts = _band_counts(records)
    lines = 0
    for band in _BANDS:
        sink(
            json.dumps(
                {
                    "_aws": {
                        "Timestamp": ts,
                        "CloudWatchMetrics": [
                            {
                                "Namespace": settings.metric_namespace,
                                "Dimensions": [["Band"]],
                                "Metrics": [{"Name": "ImageCount", "Unit": "Count"}],
                            }
                        ],
                    },
                    "Band": band,
                    "ImageCount": counts.get(band, 0),
                }
            )
        )
        lines += 1
    sink(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": ts,
                    "CloudWatchMetrics": [
                        {
                            "Namespace": settings.metric_namespace,
                            "Dimensions": [[]],
                            "Metrics": [
                                {"Name": "ImagesScanned", "Unit": "Count"},
                                {"Name": "FailedTargets", "Unit": "Count"},
                            ],
                        }
                    ],
                },
                "ImagesScanned": len(records),
                "FailedTargets": failed_targets,
            }
        )
    )
    return lines + 1


def _put_batched(cloudwatch, namespace: str, data: list[dict[str, Any]]) -> None:
    for i in range(0, len(data), _PUT_BATCH):
        cloudwatch.put_metric_data(Namespace=namespace, MetricData=data[i : i + _PUT_BATCH])


def _emit_aggregate(records, settings, failed_targets, run_time, cloudwatch) -> int:
    counts = _band_counts(records)
    data: list[dict[str, Any]] = [
        {
            "MetricName": "ImageCount",
            "Dimensions": [{"Name": "Band", "Value": band}],
            "Timestamp": run_time,
            "Value": counts.get(band, 0),
            "Unit": "Count",
        }
        for band in _BANDS
    ]
    framework_bands = Counter(
        (r.get("framework") or "unknown", r.get("band", "UNKNOWN")) for r in records
    )
    for (framework, band), count in framework_bands.items():
        data.append(
            {
                "MetricName": "ImageCount",
                "Dimensions": [
                    {"Name": "Framework", "Value": framework},
                    {"Name": "Band", "Value": band},
                ],
                "Timestamp": run_time,
                "Value": count,
                "Unit": "Count",
            }
        )
    data.append(
        {"MetricName": "ImagesScanned", "Timestamp": run_time, "Value": len(records), "Unit": "Count"}
    )
    data.append(
        {
            "MetricName": "FailedTargets",
            "Timestamp": run_time,
            "Value": failed_targets,
            "Unit": "Count",
        }
    )
    _put_batched(cloudwatch, settings.metric_namespace, data)
    return len(data)


def _emit_per_endpoint(records, settings, failed_targets, run_time, cloudwatch) -> int:
    data: list[dict[str, Any]] = []
    for record in records:
        days = record.get("days_to_eol")
        if days is None:
            continue
        data.append(
            {
                "MetricName": "DaysToEOL",
                "Dimensions": [
                    {
                        "Name": "Account",
                        "Value": str(record.get("target_account") or "self"),
                    },
                    {"Name": "Region", "Value": str(record.get("target_region") or record.get("region") or "unknown")},
                    {"Name": "Framework", "Value": str(record.get("framework") or "unknown")},
                    {"Name": "Source", "Value": str(record.get("source_name") or "unknown")},
                ],
                "Timestamp": run_time,
                "Value": float(days),
                "Unit": "None",
            }
        )
    data.append(
        {
            "MetricName": "FailedTargets",
            "Timestamp": run_time,
            "Value": failed_targets,
            "Unit": "Count",
        }
    )
    _put_batched(cloudwatch, settings.metric_namespace, data)
    return len(data)
