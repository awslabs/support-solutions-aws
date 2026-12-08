# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Classify a container's End-of-Life posture into a band.

Pure and deterministic. Bands:

    PAST_EOL   (🔴) days_to_eol < 0
    RUNWAY     (🟠) 0 <= days_to_eol <= runway_days
    SUPPORTED  (🟢) days_to_eol > runway_days
    UNKNOWN    (⚪) days_to_eol is None (unresolved image or stale metadata)
"""

from __future__ import annotations

from typing import Any

DEFAULT_RUNWAY_DAYS = 90

_BAND_META = {
    "PAST_EOL": ("🔴", "Upgrade now — container is past End of Patch; no further CVE fixes."),
    "RUNWAY": ("🟠", "Plan upgrade — End of Patch within the runway window."),
    "SUPPORTED": ("🟢", "Supported — within the patch window."),
    "UNKNOWN": ("⚪", "Verify — image not recognized or metadata stale; cannot confirm posture."),
}


def classify(
    days_to_eol: int | None,
    *,
    runway_days: int = DEFAULT_RUNWAY_DAYS,
    recommended_target: str | None = None,
) -> dict[str, Any]:
    """Return the band, color, days_to_eol, and recommended action.

    ``recommended_target`` (the current-recommended upgrade image/version) is
    passed through for the surface layer; it does not affect the band.
    """
    if days_to_eol is None:
        band = "UNKNOWN"
    elif days_to_eol < 0:
        band = "PAST_EOL"
    elif days_to_eol <= runway_days:
        band = "RUNWAY"
    else:
        band = "SUPPORTED"

    color, action = _BAND_META[band]
    return {
        "band": band,
        "color": color,
        "days_to_eol": days_to_eol,
        "action": action,
        "recommended_target": recommended_target,
    }
