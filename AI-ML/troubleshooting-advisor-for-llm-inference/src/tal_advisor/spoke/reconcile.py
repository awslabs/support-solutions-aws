# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Make the alarms in this account and Region match the workloads: create, update, delete.

Only alarms that carry this solution's marker with ``"managed": "spoke"`` are touched. Alarms you create yourself (even with the
advisor marker) are left alone, and a name that is already taken by one of them is skipped and reported."""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import MANAGED, AlarmSpec, Thresholds, Workload, composite_for, parse_marker, specs_for


@dataclass
class Plan:
    create: list[AlarmSpec] = field(default_factory=list)
    update: list[AlarmSpec] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"create": [s.name for s in self.create], "update": [s.name for s in self.update], "delete": sorted(self.delete),
                "unchanged": self.unchanged, "skipped": self.skipped}


def desired_alarms(prefix: str, workloads: list[Workload], th: Thresholds) -> list[AlarmSpec]:
    metric, groups = [], {}
    for w in workloads:
        specs = specs_for(prefix, w, th)
        metric += specs
        groups.setdefault(w.name, []).extend(specs)
    return metric + [composite_for(prefix, name, members) for name, members in groups.items()]


def existing_alarms(cw, prefix: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for page in cw.get_paginator("describe_alarms").paginate(AlarmNamePrefix=f"{prefix}-", AlarmTypes=["MetricAlarm", "CompositeAlarm"]):
        for a in page.get("MetricAlarms", []) + page.get("CompositeAlarms", []):
            out[a["AlarmName"]] = a
    return out


def plan(desired: list[AlarmSpec], existing: dict[str, dict]) -> Plan:
    p, want = Plan(), {s.name: s for s in desired}
    for s in desired:
        cur = existing.get(s.name)
        marker = parse_marker(cur.get("AlarmDescription")) if cur else None
        if cur is None:
            p.create.append(s)
        elif not marker or marker.get("managed") != MANAGED:
            p.skipped.append(s.name)
        elif marker.get("fp") == s.fingerprint():
            p.unchanged += 1
        else:
            p.update.append(s)
    for name, a in existing.items():
        marker = parse_marker(a.get("AlarmDescription"))
        if name not in want and marker and marker.get("managed") == MANAGED:
            p.delete.append(name)
    return p


def _put(cw, s: AlarmSpec) -> None:
    (cw.put_composite_alarm if s.is_composite else cw.put_metric_alarm)(**s.put_args())


def apply(cw, p: Plan, existing: dict[str, dict]) -> None:
    """Order matters: composites reference metric alarms, and an alarm that a composite uses cannot be deleted."""
    changed = p.create + p.update
    for s in (s for s in changed if not s.is_composite):
        _put(cw, s)
    for s in (s for s in changed if s.is_composite):
        _put(cw, s)
    comps = [n for n in p.delete if "AlarmRule" in existing[n]]
    for n in comps:                                           # CloudWatch deletes one composite alarm per request
        cw.delete_alarms(AlarmNames=[n])
    plain = [n for n in p.delete if n not in comps]
    for i in range(0, len(plain), 100):
        cw.delete_alarms(AlarmNames=plain[i:i + 100])


def reconcile(cw, prefix: str, workloads: list[Workload], th: Thresholds, dry_run: bool = False) -> Plan:
    existing = existing_alarms(cw, prefix)
    p = plan(desired_alarms(prefix, workloads, th), existing)
    if not dry_run:
        apply(cw, p, existing)
    return p
