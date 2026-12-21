# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Generic adapter for a custom CloudWatch namespace (for example EMF metrics emitted by your own application)."""
from __future__ import annotations

import datetime as dt

from ..signals import Series
from .base import get_series, metric_query
from .bedrock import ZERO_FILL


class NamespaceAdapter:
    """``mapping`` maps a normalised key (see ``signals.SUM_KEYS`` / ``PCT_KEYS``) to (metric name, statistic, extra dimensions).

    Example::

        NamespaceAdapter(cw, "my-workload", "MyApp/Inference", {"Workload": "chat"},
                         {"requests": ("Requests", "Sum", {}), "p95": ("Latency", "p95", {}),
                          "server_errors": ("Errors", "Sum", {"ErrorKind": "capacity_503"})})
    """

    def __init__(self, cw, subject: str, namespace: str, dimensions: dict[str, str],
                 mapping: dict[str, tuple[str, str, dict[str, str]]], requests_include_throttles: bool = False):
        self.cw, self.subject, self.namespace, self.dimensions, self.mapping = cw, subject, namespace, dimensions, mapping
        self.requests_include_throttles = requests_include_throttles   # True if your request count already includes throttled calls

    def fetch(self, start: dt.datetime, end: dt.datetime) -> Series:
        queries, keymap = [], {}
        for i, (key, (name, stat, extra)) in enumerate(self.mapping.items()):
            qid = f"m{i}"
            keymap[qid] = key
            queries.append(metric_query(qid, self.namespace, name, {**self.dimensions, **extra}, stat))
        series = get_series(self.cw, queries, start, end, keymap, ZERO_FILL & set(self.mapping))
        if self.requests_include_throttles and "requests" in series:
            # The advisor counts throttled calls separately from requests (as Amazon Bedrock does), so take them out of the request count.
            # Other failures stay in the request count: they are attempts that reached the service.
            thr = series.get("throttles", {})
            series["requests"] = {m: max(0.0, v - thr.get(m, 0.0)) for m, v in series["requests"].items()}
        return series
