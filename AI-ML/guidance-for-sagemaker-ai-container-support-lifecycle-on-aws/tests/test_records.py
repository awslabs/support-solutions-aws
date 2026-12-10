# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
from datetime import date

from src.collector.discovery import ImageSource
from src.collector.records import build_record
from src.eol.metadata import load_metadata

URI = "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124"


def _build(source, account="123456789012"):
    return build_record(
        source,
        now=date(2026, 11, 20),
        metadata=load_metadata(),
        target_region="us-east-1",
        target_account=account,
        runway_days=90,
        metadata_max_age_days=30,
    )


def test_a_record_carries_the_verdict_and_where_it_was_found():
    record = _build(ImageSource(URI, "endpoint", "ep1", "m1", "both"))
    assert record["band"] == "PAST_EOL"
    assert (record["source_type"], record["source_name"], record["model_name"], record["found_via"]) == (
        "endpoint",
        "ep1",
        "m1",
        "both",
    )
    assert (record["target_account"], record["target_region"]) == ("123456789012", "us-east-1")


def test_a_source_found_one_way_only_has_no_cross_check_marker_unless_it_was_set():
    assert _build(ImageSource(URI, "cluster", "c1"))["found_via"] is None


def test_the_target_account_is_never_the_account_that_owns_the_image_registry():
    # 763104351884 owns the Deep Learning Containers registry. It is not the account that was scanned.
    assert _build(ImageSource(URI, "cluster", "c1"), account=None)["target_account"] is None
    assert _build(ImageSource(URI, "cluster", "c1"), account=None)["account"] == "763104351884"


def test_a_record_carries_the_detail_and_has_no_image_when_the_source_has_none():
    record = _build(ImageSource(None, "inference-component", "ic1", detail="component status: Creating"))
    assert record["image_uri"] is None
    assert (record["band"], record["reason"]) == ("UNKNOWN", "no-image-found")
    assert record["detail"] == "component status: Creating"
