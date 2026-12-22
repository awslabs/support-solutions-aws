# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Adapter protocol and a paginated GetMetricData helper."""
from __future__ import annotations

import datetime as dt
from typing import Protocol

from ..signals import Series, minute

SUM_PERIOD = 60


class MetricAdapter(Protocol):
    subject: str  # what is being watched (model id, workload name)

    def fetch(self, start: dt.datetime, end: dt.datetime) -> Series: ...


def metric_query(qid: str, namespace: str, name: str, dims: dict[str, str], stat: str) -> dict:
    return {"Id": qid, "MetricStat": {"Metric": {"Namespace": namespace, "MetricName": name,
                                                 "Dimensions": [{"Name": k, "Value": v} for k, v in dims.items()]},
                                      "Period": SUM_PERIOD, "Stat": stat}, "ReturnData": True}


def get_series(cw, queries: list[dict], start: dt.datetime, end: dt.datetime, keymap: dict[str, str],
               fill_zero: set[str]) -> Series:
    """Run queries (<=500) and return {key: {minute: value}}. Keys in ``fill_zero`` get 0 for silent minutes."""
    out: Series = {}
    for i in range(0, len(queries), 500):
        kwargs = dict(MetricDataQueries=queries[i:i + 500], StartTime=start, EndTime=end, ScanBy="TimestampAscending")
        while True:
            r = cw.get_metric_data(**kwargs)
            for res in r["MetricDataResults"]:
                key = keymap[res["Id"]]
                bucket = out.setdefault(key, {})
                for ts, v in zip(res["Timestamps"], res["Values"]):
                    bucket[minute(ts.timestamp())] = float(v)
            if not r.get("NextToken"):
                break
            kwargs["NextToken"] = r["NextToken"]
    lo, hi = minute(start.timestamp()), minute(end.timestamp())
    for key in fill_zero:
        if key in out or key in keymap.values():
            b = out.setdefault(key, {})
            for m in range(lo, hi):
                b.setdefault(m, 0.0)
    return out
