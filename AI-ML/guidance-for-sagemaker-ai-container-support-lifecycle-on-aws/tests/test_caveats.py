# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Support notices: images the policy says AWS cannot fully patch carry a note, and the band is unchanged."""
import copy
from datetime import date, datetime, timezone

import pytest

from src.collector.alerts import format_alert
from src.collector.inventory import render_csv, render_html
from src.eol import remote_data as RD
from src.eol.metadata import load_metadata, load_raw
from src.eol.scanner import scan_image

NOW = date(2026, 11, 25)
BASE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:"
UBUNTU = BASE + "2.10.0-gpu-py312-cu130-ubuntu22.04-sagemaker"
AL2023 = BASE + "2.10.0-gpu-py312-cu130-amzn2023-sagemaker"
RUN = datetime(2026, 11, 25, tzinfo=timezone.utc)
MD = load_metadata()


def test_an_ubuntu_pytorch_image_in_the_listed_range_carries_the_note_and_keeps_its_band():
    record = scan_image(UBUNTU, NOW, MD)
    assert record["band"] == "RUNWAY" and record["eol_source"] == "published-eol"
    assert "Ubuntu Pro" in record["caveat"]


def test_the_same_version_on_amazon_linux_has_no_note():
    assert scan_image(AL2023, NOW, MD)["caveat"] is None


def test_a_version_outside_the_listed_range_has_no_note():
    assert scan_image(BASE + "2.11.0-gpu-py312-cu130-ubuntu22.04-sagemaker", NOW, MD)["caveat"] is None


def test_an_image_that_gets_no_verdict_has_no_note():
    other = "123456789012.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.10.0-ubuntu22.04"
    assert scan_image(other, NOW, MD)["caveat"] is None
    assert scan_image(None, NOW, MD)["caveat"] is None


def test_the_note_reaches_the_email_the_csv_and_the_html_report():
    record = {**scan_image(UBUNTU, NOW, MD), "source_type": "endpoint", "source_name": "ep1", "target_account": "123456789012", "target_region": "us-east-1"}
    _, body = format_alert([record], RUN, [record])
    assert "NOTE: AWS cannot fully patch" in body
    assert "AWS cannot fully patch" in render_csv([record])
    assert "AWS cannot fully patch" in render_html([record], RUN)


def test_a_data_file_with_a_malformed_note_is_rejected():
    bundled = load_raw()
    for bad in ("text", [{"framework": "pytorch"}], [{"framework": "p", "tag_contains": "u", "message": "m", "versions": "2.8"}], ["x"]):
        raw = copy.deepcopy(bundled)
        raw["caveats"] = bad
        with pytest.raises(RD.DataRejected, match="caveats"):
            RD.validate(raw, bundled, date.fromisoformat(bundled["snapshot_date"]))


def test_a_data_file_without_notes_is_accepted():
    bundled = load_raw()
    raw = copy.deepcopy(bundled)
    raw.pop("caveats", None)
    assert RD.validate(raw, bundled, date.fromisoformat(bundled["snapshot_date"])).caveats == ()


def test_a_missing_framework_version_or_tag_has_no_note():
    assert MD.lookup_caveat(None, "2.10.0", "x-ubuntu") is None
    assert MD.lookup_caveat("pytorch-inference", None, "x-ubuntu") is None
    assert MD.lookup_caveat("pytorch-inference", "2.10.0", None) is None
