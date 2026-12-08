# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build the inventory record for one discovered image.

The collector and the offline sample report both build records here, so what a
demo shows is exactly what the Lambda produces, and the two cannot drift apart.
"""

from __future__ import annotations

from typing import Any

from .discovery import ImageSource

# Dual-import shim: the deployed Lambda loads the package as ``eol`` (CodeUri
# src/), while tests load it as ``src.eol``.
try:  # pragma: no cover - exercised via one of the two import paths
    from eol.scanner import scan_image
except ImportError:  # pragma: no cover
    from src.eol.scanner import scan_image


def build_record(
    source: ImageSource,
    *,
    now: Any,
    metadata: Any,
    target_region: str,
    target_account: str | None,
    runway_days: int,
    metadata_max_age_days: int,
) -> dict[str, Any]:
    """The verdict for an image, plus where it was found and which target it belongs to."""
    record = scan_image(
        source.image_uri,
        now,
        metadata,
        runway_days=runway_days,
        metadata_max_age_days=metadata_max_age_days,
    )
    record["source_type"] = source.source_type
    record["source_name"] = source.source_name
    record["model_name"] = source.model_name
    record["found_via"] = source.found_via
    record["detail"] = source.detail
    record["target_region"] = target_region
    record["target_account"] = target_account
    return record
