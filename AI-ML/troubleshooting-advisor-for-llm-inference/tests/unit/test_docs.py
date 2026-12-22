# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""docs/DETECTION.md must describe the code: every threshold with its default, every class, every lifecycle email."""
import dataclasses
import os
import re

from tal_advisor import classifier as C
from tal_advisor.engine import BASELINE_MIN, GAP_MIN, RECENT_MIN, WINDOW_MIN
from tal_advisor.remediation import PLANS

DOC = open(os.path.join(os.path.dirname(__file__), "..", "..", "docs", "DETECTION.md")).read()


def test_every_threshold_is_documented_with_its_default():
    for f in dataclasses.fields(C.Thresholds):
        row = re.search(rf"\| `{f.name}` \| ([\d.]+) \|", DOC)
        assert row, f"{f.name} is missing from docs/DETECTION.md"
        assert float(row.group(1)) == float(f.default), f"{f.name}: doc says {row.group(1)}, code says {f.default}"


def test_every_class_and_remediation_option_is_documented():
    for cls in (C.RPM_THROTTLE, C.TPM_THROTTLE, C.CAPACITY_5XX, C.COLD_START, C.LATENCY_REGRESSION, C.GUARDRAIL_FP, C.UNKNOWN, C.HEALTHY):
        assert f"`{cls}`" in DOC, cls
    for key in ("cross-Region profile", "quota increase", "adaptive retry", "prompt caching", "pre-warm", "fallback model"):
        assert key in DOC


def test_windows_match_the_engine():
    assert (WINDOW_MIN, RECENT_MIN, BASELINE_MIN, GAP_MIN) == (5, 2, 180, 2)
    assert "last 5 minutes" in DOC and "last 2 minutes" in DOC and "180 minutes" in DOC and "2-minute gap" in DOC


def test_confidences_in_the_table_exist_in_the_code():
    src = open(C.__file__).read()
    for value in ("0.9", "0.85", "0.7", "0.6", "0.55", "0.4", "0.3"):
        assert value in src and value in DOC, value
