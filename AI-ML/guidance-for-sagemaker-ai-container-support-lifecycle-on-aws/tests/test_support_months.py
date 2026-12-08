# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A framework can state its support window in months, and a published date still wins.

DJL-LMI is not in the published support policy table. Its owning team supports each release for 6
months, and a patch rebuild does not restart that clock, so the clock starts at the first release.
"""
import copy
from datetime import date

import pytest

from src.eol import remote_data as RD
from src.eol.metadata import Metadata, load_raw, metadata_from_dict
from src.eol.resolver import add_months, compute_eol, days_to_eol
from src.eol.scanner import scan_image

AWS = "763104351884"
NOW = date(2026, 11, 20)


def _md(months=6, published=None):
    entry = {
        "latest_supported_version": "0.40.0",
        "latest_supported_lmi": "0.40.0-lmi31.0.0",
        "releases": {"0.36.0": "2026-03-12"},
        "lmi_releases": {"18.0.0": "2025-12-17", "26.0.0": "2026-06-17", "31.0.0": "2026-11-20"},
    }
    if months is not None:
        entry["support_months"] = months
    if published:
        entry["published_support"] = published
    return Metadata(date(2026, 11, 20), "test", {"djl-inference": entry}, {"us-east-1": AWS})


def _uri(tag):
    return f"{AWS}.dkr.ecr.us-east-1.amazonaws.com/djl-inference:{tag}"


class TestAddMonths:
    def test_adds_whole_calendar_months(self):
        assert add_months(date(2026, 6, 17), 6) == date(2026, 12, 17)

    def test_rolls_over_the_year(self):
        assert add_months(date(2025, 12, 17), 6) == date(2026, 6, 17)

    def test_clamps_to_the_last_day_of_a_shorter_month(self):
        assert add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)
        assert add_months(date(2027, 8, 31), 6) == date(2028, 2, 29)

    def test_compute_eol_defaults_to_365_days(self):
        assert compute_eol(date(2026, 1, 1)) == date(2027, 1, 1)
        assert compute_eol(date(2026, 1, 1), 6) == date(2026, 7, 1)

    def test_days_to_eol_accepts_months(self):
        assert days_to_eol(date(2026, 6, 17), date(2026, 11, 20), months=6) == 27


class TestScanner:
    def test_an_lmi_image_is_dated_six_months_after_its_release(self):
        rec = scan_image(_uri("0.36.0-lmi18.0.0-cu128"), NOW, _md())
        assert rec["eol_date"] == "2026-06-17"
        assert rec["eol_source"] == "release+6mo"
        assert rec["band"] == "PAST_EOL"

    def test_the_runway_follows_the_shorter_window(self):
        rec = scan_image(_uri("0.36.0-lmi26.0.0-cu130"), NOW, _md())
        assert rec["eol_date"] == "2026-12-17"
        assert rec["band"] == "RUNWAY"
        assert rec["days_to_eol"] == 27

    def test_the_newest_release_is_supported(self):
        rec = scan_image(_uri("0.40.0-lmi31.0.0-cu130"), NOW, _md())
        assert rec["eol_date"] == "2027-05-20"
        assert rec["band"] == "SUPPORTED"

    def test_without_months_the_estimate_is_365_days(self):
        rec = scan_image(_uri("0.36.0-lmi18.0.0-cu128"), NOW, _md(months=None))
        assert rec["eol_date"] == "2026-12-17"
        assert rec["eol_source"] == "release+365"

    def test_a_published_date_wins_over_the_months(self):
        published = {"0.36": {"ga": "2026-03-12", "eol": "2027-03-12"}}
        rec = scan_image(_uri("0.36.0-lmi18.0.0-cu128"), NOW, _md(published=published))
        assert rec["eol_date"] == "2027-03-12"
        assert rec["eol_source"] == "published-eol"

    @pytest.mark.parametrize("bad", [0, -1, True, "6", 6.5])
    def test_a_malformed_value_falls_back_to_the_365_day_estimate(self, bad):
        assert _md(months=bad).support_months("djl-inference") is None


class TestBundledData:
    def test_djl_inference_states_six_months(self):
        assert metadata_from_dict(load_raw()).support_months("djl-inference") == 6

    def test_other_frameworks_have_no_months(self):
        md = metadata_from_dict(load_raw())
        assert md.support_months("pytorch") is None
        assert md.support_months("tensorflow-inference") is None
        assert md.support_months(None) is None


class TestRemoteDataValidation:
    BUNDLED = load_raw()
    TODAY = date.fromisoformat(BUNDLED["snapshot_date"])

    def _file(self, months):
        raw = copy.deepcopy(self.BUNDLED)
        if months is None:
            raw["frameworks"]["djl-inference"].pop("support_months", None)
        else:
            raw["frameworks"]["djl-inference"]["support_months"] = months
        return raw

    def test_the_same_window_is_accepted(self):
        RD.validate(self._file(6), self.BUNDLED, self.TODAY)

    def test_a_shorter_window_is_accepted(self):
        RD.validate(self._file(3), self.BUNDLED, self.TODAY)

    def test_a_longer_window_is_rejected(self):
        with pytest.raises(RD.DataRejected, match="drops or grows"):
            RD.validate(self._file(12), self.BUNDLED, self.TODAY)

    def test_dropping_the_window_is_rejected(self):
        with pytest.raises(RD.DataRejected, match="drops or grows"):
            RD.validate(self._file(None), self.BUNDLED, self.TODAY)

    @pytest.mark.parametrize("bad", [0, 61, True, "6", 2.5])
    def test_a_malformed_window_is_rejected(self, bad):
        with pytest.raises(RD.DataRejected, match="whole number"):
            RD.validate(self._file(bad), self.BUNDLED, self.TODAY)
