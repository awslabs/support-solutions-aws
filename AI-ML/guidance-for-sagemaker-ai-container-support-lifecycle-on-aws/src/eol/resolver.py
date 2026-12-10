# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Parse DLC image URIs and compute End-of-Life (EOL) dates.

Pure functions only — no network, no clock reads except the ``now`` passed in.
EOL rule: a published End of Life date wins. Without one, the date is an estimate: the release date plus
365 days, or plus the number of months that the data gives for a framework (DJL-LMI uses 6).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
import calendar
from datetime import date, timedelta

# Example: 763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi
_URI_RE = re.compile(
    r"^(?P<account>\d{12})\.dkr\.ecr\.(?P<region>[a-z0-9-]+)\.amazonaws\.com/"
    r"(?P<repo>[a-z0-9-]+):(?P<tag>.+)$"
)

# Leading semantic version in a tag, e.g. "0.29.0-lmi" -> "0.29.0",
# "2.3.0-gpu-py311" -> "2.3.0".
_VERSION_RE = re.compile(r"^(?P<version>\d+\.\d+(?:\.\d+)?)")

# Engine version inside a DJL Large Model Inference tag, e.g.
# "0.36.0-lmi22.0.0-cu129" -> "22.0.0". Several LMI releases ship on the same
# DJL Serving version, so the LMI release is what dates the image.
_LMI_RE = re.compile(r"-lmi(?P<lmi>\d+\.\d+\.\d+)(?:-|$)")

_EOL_WINDOW_DAYS = 365


@dataclass(frozen=True)
class ImageRef:
    """A resolved DLC image reference."""

    account: str
    region: str
    framework: str  # the ECR repo name, e.g. "djl-inference", "pytorch-inference"
    version: str | None  # leading semver parsed from the tag, or None
    tag: str
    lmi_version: str | None = None  # LMI engine version for DJL-LMI tags, or None


def parse_image_uri(uri: str) -> ImageRef | None:
    """Parse an ECR DLC image URI into an :class:`ImageRef`.

    Returns ``None`` for anything that is not a recognizable ECR DLC URI
    (custom images, malformed strings). Callers treat ``None`` as "unknown".
    """
    if not uri:
        return None
    m = _URI_RE.match(uri.strip())
    if not m:
        return None
    tag = m.group("tag")
    vmatch = _VERSION_RE.match(tag)
    lmatch = _LMI_RE.search(tag)
    return ImageRef(
        account=m.group("account"),
        region=m.group("region"),
        framework=m.group("repo"),
        version=vmatch.group("version") if vmatch else None,
        tag=tag,
        lmi_version=lmatch.group("lmi") if lmatch else None,
    )


def add_months(start: date, months: int) -> date:
    """``start`` plus whole calendar months, clamped to the last day of a shorter month."""
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
def compute_eol(release_date: date, months: int | None = None) -> date:
    """Estimated EOL date: ``months`` calendar months after release, or 365 days when no months are given."""
    if months:
        return add_months(release_date, months)
    return release_date + timedelta(days=_EOL_WINDOW_DAYS)


def days_until_eol_date(
    eol_date: date | None,
    now: date,
    *,
    metadata_snapshot_date: date | None = None,
    metadata_max_age_days: int = 30,
) -> int | None:
    """Days until a known EOL date (negative if already past).

    Returns ``None`` -- meaning "unknown / verify" -- when the date is missing
    OR the bundled metadata snapshot is stale. A stale snapshot must never
    yield a confident "supported": classify as unknown instead.
    """
    if eol_date is None:
        return None
    if metadata_snapshot_date is not None:
        age = (now - metadata_snapshot_date).days
        if age > metadata_max_age_days:
            return None
    return (eol_date - now).days


def days_to_eol(
    release_date: date | None,
    now: date,
    *,
    metadata_snapshot_date: date | None = None,
    metadata_max_age_days: int = 30,
    months: int | None = None,
) -> int | None:
    """Days until the estimated EOL for a release date (see :func:`compute_eol`)."""
    return days_until_eol_date(
        compute_eol(release_date, months) if release_date else None,
        now,
        metadata_snapshot_date=metadata_snapshot_date,
        metadata_max_age_days=metadata_max_age_days,
    )
