# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import date

from src.eol.metadata import Metadata
from src.eol.scanner import scan_image

MD = Metadata(
    snapshot_date=date(2025, 1, 1),
    source="t",
    registry={"us-east-1": "763104351884"},
    frameworks={
        "djl-inference": {
            "latest_supported_version": "0.31.0",
            "releases": {
                "0.27.0": "2023-06-01",  # EOL 2024-05-31 -> past
                "0.29.0": "2024-02-01",  # EOL ~2025-01-31 -> within runway
                "0.31.0": "2024-12-01",  # EOL 2025-12-01 -> supported
            },
        }
    },
)
NOW = date(2025, 1, 1)
BASE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:"


def test_supported_image_full_record():
    rec = scan_image(BASE + "0.31.0-lmi", NOW, MD)
    assert rec["band"] == "SUPPORTED"
    assert rec["days_to_eol"] == 334
    assert rec["account"] == "763104351884"
    assert rec["region"] == "us-east-1"
    assert rec["framework"] == "djl-inference"
    assert rec["version"] == "0.31.0"
    assert rec["tag"] == "0.31.0-lmi"
    assert rec["release_date"] == "2024-12-01"
    assert rec["eol_date"] == "2025-12-01"
    assert rec["metadata_snapshot_date"] == "2025-01-01"
    assert rec["recommended_target"] == "0.31.0"


def test_runway_image():
    rec = scan_image(BASE + "0.29.0-lmi", NOW, MD)
    assert rec["band"] == "RUNWAY"
    assert 0 <= rec["days_to_eol"] <= 90


def test_past_eol_image():
    rec = scan_image(BASE + "0.27.0-lmi", NOW, MD)
    assert rec["band"] == "PAST_EOL"
    assert rec["days_to_eol"] < 0


def test_unrecognized_uri_is_unknown():
    rec = scan_image("my-registry.example.com/custom:latest", NOW, MD)
    assert rec["band"] == "UNKNOWN"
    assert rec["days_to_eol"] is None
    assert rec["framework"] is None
    assert rec["account"] is None
    assert rec["release_date"] is None
    assert rec["eol_date"] is None
    assert rec["recommended_target"] is None


def test_known_uri_unknown_framework_is_unknown():
    # Valid ECR DLC URI, but this framework is not in the metadata snapshot.
    uri = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.3.0-gpu"
    rec = scan_image(uri, NOW, MD)
    assert rec["band"] == "UNKNOWN"
    assert rec["framework"] == "pytorch-inference"  # parsed, but not resolved
    assert rec["version"] == "2.3.0"
    assert rec["release_date"] is None
    assert rec["recommended_target"] is None


def test_stale_metadata_is_unknown_not_supported():
    stale = Metadata(
        snapshot_date=date(2024, 1, 1),  # ~517 days before NOW below
        source="t",
        frameworks=MD.frameworks,
        registry=MD.registry,
    )
    rec = scan_image(BASE + "0.31.0-lmi", date(2025, 6, 1), stale)
    # Even though the release date is known, a stale snapshot must not yield a
    # confident "supported".
    assert rec["band"] == "UNKNOWN"
    assert rec["days_to_eol"] is None
