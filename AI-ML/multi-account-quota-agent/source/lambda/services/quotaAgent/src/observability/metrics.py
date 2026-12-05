# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudWatch metrics in Embedded Metric Format (EMF).

The Lambda prints one JSON line and CloudWatch extracts the metric from the log
stream, so there is no PutMetricData call or latency on the request path.
"""

import json
import time
from contextlib import contextmanager
from typing import Dict, Optional

DEFAULT_NAMESPACE = 'QuotaMonitor/Agent'


def emit_metric(name: str, value: float, unit: str = 'None',
                dimensions: Optional[Dict[str, str]] = None, namespace: str = DEFAULT_NAMESPACE) -> None:
    """Emit one metric data point. Never raises: telemetry must not fail a request."""
    try:
        dims = dimensions or {}
        record = {
            '_aws': {
                'Timestamp': int(time.time() * 1000),
                'CloudWatchMetrics': [{
                    'Namespace': namespace,
                    'Dimensions': [list(dims.keys())],
                    'Metrics': [{'Name': name, 'Unit': unit}],
                }],
            },
            name: value,
            **dims,
        }
        print(json.dumps(record, default=str))
    except Exception:  # noqa: BLE001 - see docstring
        pass


@contextmanager
def ToolTimer(tool_name: str, dimensions: Optional[Dict[str, str]] = None):
    """Time a tool call and emit ToolLatency, ToolInvocation and (on failure) ToolError."""
    start = time.monotonic()
    dims = {**(dimensions or {}), 'ToolName': tool_name}
    try:
        yield
    except Exception as exc:
        emit_metric('ToolError', 1, 'Count', {**dims, 'ExceptionClass': type(exc).__name__})
        raise
    finally:
        emit_metric('ToolLatency', (time.monotonic() - start) * 1000, 'Milliseconds', dims)
        emit_metric('ToolInvocation', 1, 'Count', dims)
