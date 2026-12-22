# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Orchestrates one diagnosis: fetch series, summarise current vs baseline, classify, attach remediation."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

from .classifier import Diagnosis, Quotas, Thresholds, classify
from .remediation import Plan, plan_for
from .signals import Series, Window, minute, summarize

RECENT_MIN = 2          # the latest minutes, used to tell a failure that is happening now from one that already stopped inside the window
WINDOW_MIN = 5          # short on purpose: an alarm fires after about two bad minutes, and older incidents should not outvote the current one
BASELINE_MIN = 180
GAP_MIN = 2          # leave a gap so the incident's own ramp does not pollute the baseline


@dataclass
class Result:
    subject: str
    at: dt.datetime
    current: Window
    baseline: Window
    diagnosis: Diagnosis
    plan: Plan
    quotas: Quotas = field(default_factory=Quotas)

    def to_dict(self) -> dict:
        return {"subject": self.subject, "at": self.at.isoformat(), "current": self.current.to_dict(),
                "baseline": self.baseline.to_dict(), "diagnosis": self.diagnosis.to_dict(), "plan": self.plan.to_dict(),
                "quotas": {"rpm": self.quotas.rpm, "tpm": self.quotas.tpm, "rpm_name": self.quotas.rpm_name, "tpm_name": self.quotas.tpm_name}}


def diagnose(adapter, now: Optional[dt.datetime] = None, quotas: Optional[Quotas] = None, window_min: int = WINDOW_MIN,
             baseline_min: int = BASELINE_MIN, th: Optional[Thresholds] = None) -> Result:
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(second=0, microsecond=0)
    start = now - dt.timedelta(minutes=window_min + GAP_MIN + baseline_min)
    series: Series = adapter.fetch(start, now)
    hi = minute(now.timestamp())
    cur = summarize(series, hi - window_min, hi)
    base = summarize(series, hi - window_min - GAP_MIN - baseline_min, hi - window_min - GAP_MIN, robust=True)
    recent = summarize(series, hi - RECENT_MIN, hi) if window_min > RECENT_MIN else None
    diag = classify(cur, base, quotas, th, recent)
    return Result(adapter.subject, now, cur, base, diag, plan_for(diag.cls), quotas or Quotas())
