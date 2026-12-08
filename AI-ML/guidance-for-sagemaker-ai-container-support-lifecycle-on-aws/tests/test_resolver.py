# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import date

from src.eol.resolver import compute_eol, days_to_eol, parse_image_uri


def test_parse_djl_lmi_uri():
    ref = parse_image_uri(
        "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi"
    )
    assert ref is not None
    assert ref.framework == "djl-inference"
    assert ref.version == "0.29.0"
    assert ref.region == "us-east-1"


def test_parse_pytorch_uri_version():
    ref = parse_image_uri(
        "763104351884.dkr.ecr.eu-west-1.amazonaws.com/pytorch-inference:2.3.0-gpu-py311"
    )
    assert ref is not None
    assert ref.framework == "pytorch-inference"
    assert ref.version == "2.3.0"


def test_parse_non_dlc_uri_returns_none():
    assert parse_image_uri("my-registry.example.com/custom:latest") is None
    assert parse_image_uri("") is None
    assert parse_image_uri("not a uri") is None


def test_compute_eol_is_release_plus_365():
    assert compute_eol(date(2025, 1, 1)) == date(2026, 1, 1)


def test_days_to_eol_positive_and_negative():
    now = date(2026, 1, 1)
    # Released 2025-06-01 -> EOL 2026-06-01 -> 151 days out.
    assert days_to_eol(date(2025, 6, 1), now) == 151
    # Released 2024-06-01 -> EOL 2025-06-01 -> already past.
    assert days_to_eol(date(2024, 6, 1), now) < 0


def test_days_to_eol_unknown_when_release_missing():
    assert days_to_eol(None, date(2026, 1, 1)) is None


def test_days_to_eol_unknown_when_metadata_stale():
    now = date(2026, 1, 1)
    # Snapshot 60 days old, max age 30 -> stale -> unknown, not a confident number.
    assert (
        days_to_eol(
            date(2025, 6, 1),
            now,
            metadata_snapshot_date=date(2025, 11, 2),
            metadata_max_age_days=30,
        )
        is None
    )
    # Fresh snapshot -> real number.
    assert (
        days_to_eol(
            date(2025, 6, 1),
            now,
            metadata_snapshot_date=date(2025, 12, 20),
            metadata_max_age_days=30,
        )
        == 151
    )
