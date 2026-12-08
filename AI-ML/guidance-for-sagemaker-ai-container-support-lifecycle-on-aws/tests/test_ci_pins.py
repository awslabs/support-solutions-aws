# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Development and scanning tools are pinned to exact versions, so a build cannot pick up a different release."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_development_dependency_is_pinned_to_an_exact_version():
    lines = [
        line.strip()
        for line in (ROOT / "requirements-dev.txt").read_text().splitlines()
        if line.strip() and not line.startswith(("#", "-r"))
    ]
    assert lines and all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][^\s]*", line) for line in lines), lines
