# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DJL Large Model Inference (LMI) images are dated by their LMI release."""

from datetime import date

from src.eol.metadata import Metadata, load_metadata
from src.eol.resolver import parse_image_uri
from src.eol.scanner import scan_image

BASE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:"

MD = Metadata(
    snapshot_date=date(2026, 11, 1),
    source="t",
    registry={"us-east-1": "763104351884"},
    frameworks={
        "djl-inference": {
            "latest_supported_version": "0.38.0",
            "latest_supported_lmi": "0.38.0-lmi30.0.0",
            # The DJL date is LATER than the LMI 18 release on the same DJL
            # version, which is exactly why the DJL date must not be used.
            "releases": {"0.36.0": "2026-03-12"},
            "lmi_releases": {"18.0.0": "2025-12-17", "24.0.0": "2026-04-11"},
        }
    },
)
NOW = date(2026, 11, 4)


def test_parse_extracts_lmi_version():
    ref = parse_image_uri(BASE + "0.36.0-lmi22.0.0-cu129")
    assert ref.version == "0.36.0"
    assert ref.lmi_version == "22.0.0"
    assert parse_image_uri(BASE + "0.36.0-lmi30.0.0").lmi_version == "30.0.0"
    assert parse_image_uri(BASE + "0.36.0-cpu-full").lmi_version is None
    assert parse_image_uri(BASE + "0.31.0-lmi").lmi_version is None  # legacy short tag


def test_same_djl_version_different_lmi_dates():
    old = scan_image(BASE + "0.36.0-lmi18.0.0-cu128", NOW, MD)
    new = scan_image(BASE + "0.36.0-lmi24.0.0-cu129", NOW, MD)
    assert old["lmi_version"] == "18.0.0"
    assert old["release_date"] == "2025-12-17"
    assert old["eol_date"] == "2026-12-17"
    assert old["band"] == "RUNWAY"
    assert new["release_date"] == "2026-04-11"
    assert new["band"] == "SUPPORTED"
    assert old["recommended_target"] == "0.38.0-lmi30.0.0"


def test_unknown_lmi_version_is_unknown_not_djl_date():
    rec = scan_image(BASE + "0.36.0-lmi99.0.0-cu130", NOW, MD)
    assert rec["release_date"] is None
    assert rec["band"] == "UNKNOWN"


def test_non_lmi_djl_image_still_uses_djl_date():
    rec = scan_image(BASE + "0.36.0-cpu-full", NOW, MD)
    assert rec["release_date"] == "2026-03-12"
    assert rec["recommended_target"] == "0.38.0"


def test_bundled_snapshot_covers_lmi_10_to_31():
    md = load_metadata()
    entry = md.frameworks["djl-inference"]
    assert set(entry["lmi_releases"]) == {f"{v}.0.0" for v in range(10, 32)}
    assert md.lookup_release_date("djl-inference", "0.36.0", "22.0.0") == date(2026, 3, 11)
