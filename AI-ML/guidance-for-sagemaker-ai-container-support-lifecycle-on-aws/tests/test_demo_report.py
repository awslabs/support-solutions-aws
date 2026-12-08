# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The offline sample report: it must stay accurate, synthetic, safe, and offline.

The sample fleet is the first thing a customer or a colleague sees, so these tests tie it to the
bundled data. A data refresh that breaks the sample fails here, not in front of an audience.
"""

import dataclasses
import importlib.util
import json
import socket
from datetime import date
from pathlib import Path

import pytest

from src.collector import handler as collector_handler
from src.collector import records as records_module
from src.eol.metadata import load_metadata

_SPEC = importlib.util.spec_from_file_location(
    "demo_report", Path(__file__).resolve().parent.parent / "scripts" / "demo_report.py"
)
D = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(D)

PLACEHOLDER_ACCOUNTS = {"123456789012", "111111111111", "222222222222"}
UNKNOWN_REASONS = {
    "unparsed-image",
    "not-aws-dlc",
    "registry-unverified",
    "neuron-unverified",
    "framework-not-tracked",
    "version-not-in-snapshot",
    "no-image-found",
}


@pytest.fixture(scope="module")
def loaded():
    return D.load_fleet(D.DEFAULT_FLEET)


@pytest.fixture(scope="module")
def fleet(loaded):
    return loaded[0]


@pytest.fixture(scope="module")
def metadata():
    return load_metadata()


@pytest.fixture(scope="module")
def records(loaded, metadata):
    fleet, fleet_date = loaded
    return D.build_records(
        fleet, as_of=date.fromisoformat(fleet_date), metadata=metadata, runway_days=90, max_age_days=30
    )


class TestTheSampleCoversWhatMatters:
    def test_every_band_appears(self, records):
        assert {r["band"] for r in records} == {"PAST_EOL", "RUNWAY", "SUPPORTED", "UNKNOWN"}

    def test_every_reason_for_unknown_appears(self, records):
        assert {r["reason"] for r in records if r["band"] == "UNKNOWN"} == UNKNOWN_REASONS

    def test_there_are_enough_outdated_examples_across_every_framework(self, records):
        past = [r for r in records if r["band"] == "PAST_EOL"]
        assert len(past) >= 8
        assert {r["framework"] for r in past} == {"djl-inference", "pytorch-inference", "tensorflow-inference"}

    def test_both_ways_of_dating_an_image_appear(self, records):
        assert {r["eol_source"] for r in records if r["eol_source"]} == {"published-eol", "release+6mo"}

    def test_every_source_type_and_found_via_value_appears(self, records):
        assert {r["source_type"] for r in records} == D.SOURCE_TYPES
        assert {r["found_via"] for r in records if r["found_via"]} == {"both", "deployed-image"}

    def test_the_current_pytorch_repository_is_shown_as_supported(self, records):
        current = [r for r in records if r["framework"] == "pytorch"]
        assert current and {r["band"] for r in current} == {"SUPPORTED"}

    def test_every_outdated_or_approaching_image_gets_a_recommendation(self, records):
        for r in records:
            if r["band"] in ("PAST_EOL", "RUNWAY"):
                assert r["recommended_target"], r["image_uri"]

    def test_every_outdated_or_approaching_image_in_the_sample_gets_one_image_to_move_to(self, records):
        for r in records:
            if r["band"] in ("PAST_EOL", "RUNWAY"):
                image = r["recommended_image"]
                assert image and image.startswith(r["image_uri"].split("/")[0] + "/"), r["image_uri"]
                assert image != r["image_uri"]
            else:
                assert r["recommended_image"] is None, r["image_uri"]
    def test_no_recommendation_is_older_than_the_image_it_replaces(self, records):
        def numbers(text):
            return tuple(int(n) for n in __import__("re").findall(r"\d+", text))

        for r in records:
            if r["recommended_target"] and r["band"] != "UNKNOWN":
                assert numbers(r["recommended_target"]) >= numbers(r["version"]), r["image_uri"]

    def test_unjudged_images_get_no_recommendation(self, records):
        assert all(r["recommended_target"] is None for r in records if r["band"] == "UNKNOWN" and r["reason"] != "version-not-in-snapshot")


class TestTheSampleIsSynthetic:
    def test_accounts_are_documentation_placeholders(self, fleet):
        assert {item["account"] for item in fleet} == PLACEHOLDER_ACCOUNTS

    def test_every_name_is_marked_as_a_demo(self, fleet):
        for item in fleet:
            assert item["source_name"].startswith("demo-"), item
            assert item.get("model_name", "demo-").startswith("demo-"), item

    def test_the_only_real_account_in_an_image_is_the_aws_registry(self, fleet):
        import re

        for item in fleet:
            owner = re.match(r"(\d{12})\.dkr\.ecr", item["image_uri"] or "")
            if owner:
                assert owner.group(1) in PLACEHOLDER_ACCOUNTS | {"763104351884"}, item["image_uri"]

    def test_the_file_says_it_is_synthetic(self):
        assert "SYNTHETIC" in json.loads(D.DEFAULT_FLEET.read_text())["_comment"]


class TestTheSampleStaysTheSame:
    """The weekly data refresh moves the snapshot date. The sample must not change when it does."""

    def test_the_sample_file_fixes_its_own_report_date(self, loaded):
        assert loaded[1] == "2026-12-08"

    def test_a_later_snapshot_date_gives_the_same_verdicts(self, loaded, metadata, records):
        refreshed = dataclasses.replace(metadata, snapshot_date=date(2027, 3, 1))
        fleet, fleet_date = loaded
        again = D.build_records(
            fleet, as_of=date.fromisoformat(fleet_date), metadata=refreshed, runway_days=90, max_age_days=30
        )
        assert [(r["band"], r["reason"]) for r in again] == [(r["band"], r["reason"]) for r in records]

    def test_a_report_dated_before_the_snapshot_does_not_warn_of_stale_data(self, tmp_path, capsys):
        D.main(["--output-dir", str(tmp_path)])
        assert "stale" not in capsys.readouterr().err

    def test_the_option_overrides_the_file_date(self, tmp_path, capsys):
        D.main(["--output-dir", str(tmp_path), "--as-of", "2030-01-01"])
        assert "As of 2030-01-01" in capsys.readouterr().out


class TestOutput:
    def test_writes_the_three_files_with_the_sample_notice(self, tmp_path, capsys):
        assert D.main(["--output-dir", str(tmp_path)]) == 0
        assert sorted(p.name for p in tmp_path.iterdir()) == ["alert.txt", "inventory.csv", "inventory.html", "records.json"]
        assert D.BANNER in (tmp_path / "inventory.html").read_text()
        alert = (tmp_path / "alert.txt").read_text()
        assert alert.startswith("Subject: SageMaker AI container EOP: 10 past-EOP, 3 approaching")
        assert D.BANNER in alert
        assert len(json.loads((tmp_path / "records.json").read_text())) == 26
        out = capsys.readouterr().out
        assert "Needs action, most overdue first" in out and "Not judged, and why" in out

    def test_the_csv_has_a_row_for_every_image_and_the_alert_opens_with_a_summary(self, tmp_path):
        D.main(["--output-dir", str(tmp_path)])
        rows = list(__import__("csv").DictReader((tmp_path / "inventory.csv").open()))
        assert len(rows) == 26 and rows[0]["band"] == "PAST_EOL" and rows[0]["recommended_image"]
        alert = (tmp_path / "alert.txt").read_text()
        assert "26 images scanned: 10 past EOP, 3 approaching, 6 supported, 7 not judged." in alert
        assert "MOST URGENT (up to 5)" in alert and "FULL REPORT (CSV): inventory.csv" in alert
        assert alert.index("FULL REPORT") < alert.index("26 images scanned")
    def test_two_runs_are_byte_identical(self, tmp_path):
        first, second = tmp_path / "a", tmp_path / "b"
        D.main(["--output-dir", str(first)])
        D.main(["--output-dir", str(second)])
        for name in ("inventory.html", "inventory.csv", "alert.txt", "records.json"):
            assert (first / name).read_bytes() == (second / name).read_bytes()

    def test_the_most_overdue_image_is_listed_first(self, tmp_path, capsys):
        D.main(["--output-dir", str(tmp_path)])
        lines = capsys.readouterr().out.splitlines()
        # Only the rows of the "needs action" table, not the count of each band above it.
        table = lines[next(i for i, line in enumerate(lines) if "Needs action" in line) + 2 :]
        rows = [line for line in table if line.startswith("  PAST_EOL")]
        assert len(rows) == 10
        days = [int(line.split()[1]) for line in rows]
        assert days == sorted(days)

    def test_a_lower_runway_moves_images_out_of_the_approaching_band(self, tmp_path):
        D.main(["--output-dir", str(tmp_path), "--runway-days", "0"])
        bands = {r["band"] for r in json.loads((tmp_path / "records.json").read_text())}
        assert "RUNWAY" not in bands

    def test_stale_data_warns_and_leaves_nothing_judged(self, tmp_path, capsys):
        assert D.main(["--output-dir", str(tmp_path), "--as-of", "2030-01-01"]) == 0
        assert "reported as unknown" in capsys.readouterr().err
        bands = {r["band"] for r in json.loads((tmp_path / "records.json").read_text())}
        assert bands == {"UNKNOWN"}

    def test_as_of_today_is_accepted(self, tmp_path):
        assert D.main(["--output-dir", str(tmp_path), "--as-of", "today"]) == 0


class TestOffline:
    def test_it_makes_no_network_connection(self, tmp_path, monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("the sample report must not open a network connection")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket, "create_connection", refuse)
        assert D.main(["--output-dir", str(tmp_path)]) == 0

    def test_it_builds_records_with_the_same_function_as_the_collector(self):
        assert D.build_record is records_module.build_record
        assert collector_handler.build_record is records_module.build_record


def _write(tmp_path, content):
    path = tmp_path / "fleet.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def _item(**over):
    base = {
        "account": "123456789012",
        "region": "us-east-1",
        "source_type": "endpoint",
        "source_name": "demo-x",
        "image_uri": "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124",
    }
    base.update(over)
    return base


class TestInputIsValidated:
    @pytest.mark.parametrize(
        "item, expected",
        [
            (_item(extra="x"), "unknown key 'extra'"),
            (_item(account="123"), "account must be a 12-digit"),
            (_item(region="Mars"), "region must be a Region code"),
            (_item(source_type="lambda"), "source_type must be one of"),
            (_item(source_name="demo-<img src=x>"), "source_name may use letters"),
            (_item(source_name="demo x"), "source_name may use letters"),
            (_item(model_name="a;b"), "model_name may use letters"),
            (_item(image_uri="x y"), "image_uri may use"),
            (_item(image_uri="x" * 600), "image_uri may use"),
            (_item(found_via="guess"), "found_via must be one of"),
            (_item(account=123456789012), "account must be a 12-digit"),
        ],
    )
    def test_a_bad_entry_is_rejected_with_a_message_and_writes_nothing(self, tmp_path, capsys, item, expected):
        out = tmp_path / "out"
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [item]})), "--output-dir", str(out)]) == 2
        assert expected in capsys.readouterr().err
        assert not out.exists()

    @pytest.mark.parametrize("source_type", ["endpoint", "endpoint-shadow", "cluster"])
    def test_a_null_image_is_rejected_unless_the_source_is_an_inference_component(self, tmp_path, capsys, source_type):
        item = _item(source_type=source_type, image_uri=None)
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [item]})), "--output-dir", str(tmp_path / "o")]) == 2
        assert "image_uri may use" in capsys.readouterr().err

    def test_a_component_with_no_image_is_accepted_and_reported_as_unknown(self, tmp_path):
        item = _item(source_type="inference-component", image_uri=None, detail="component status: Creating")
        out = tmp_path / "o"
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [item]})), "--output-dir", str(out)]) == 0
        (record,) = json.loads((out / "records.json").read_text())
        assert (record["band"], record["reason"], record["detail"]) == ("UNKNOWN", "no-image-found", "component status: Creating")
        assert "no-image-found (component status: Creating)" in (out / "inventory.html").read_text()

    @pytest.mark.parametrize("detail", ["<script>", "x" * 200, "a;b", 5])
    def test_an_unsafe_detail_is_rejected(self, tmp_path, capsys, detail):
        item = _item(source_type="inference-component", image_uri=None, detail=detail)
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [item]})), "--output-dir", str(tmp_path / "o")]) == 2
        assert "detail may use" in capsys.readouterr().err

    @pytest.mark.parametrize("as_of", ["yesterday", "2026-13-45", 20261120, ""])
    def test_a_bad_report_date_in_the_file_is_rejected(self, tmp_path, capsys, as_of):
        fleet = {"as_of": as_of, "images": [_item()]}
        assert D.main(["--fleet", str(_write(tmp_path, fleet)), "--output-dir", str(tmp_path / "o")]) == 2
        assert "as_of must be a date" in capsys.readouterr().err

    def test_a_report_date_in_the_file_is_used(self, tmp_path, capsys):
        fleet = {"as_of": "2026-06-01", "images": [_item()]}
        assert D.main(["--fleet", str(_write(tmp_path, fleet)), "--output-dir", str(tmp_path / "o")]) == 0
        assert "As of 2026-06-01" in capsys.readouterr().out

    def test_a_missing_key_is_named(self, tmp_path, capsys):
        item = _item()
        del item["image_uri"]
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [item]})), "--output-dir", str(tmp_path / "o")]) == 2
        assert "missing 'image_uri'" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "content, expected",
        [
            ("not json", "cannot read"),
            ({"images": []}, "non-empty"),
            ({"nope": 1}, "non-empty"),
            ([1, 2], "non-empty"),
            ({"images": ["x"]}, "must be an object"),
            ({"images": [_item()] * 501}, "the limit is 500"),
        ],
    )
    def test_a_malformed_file_is_rejected(self, tmp_path, capsys, content, expected):
        assert D.main(["--fleet", str(_write(tmp_path, content)), "--output-dir", str(tmp_path / "o")]) == 2
        assert expected in capsys.readouterr().err

    def test_a_missing_file_is_reported(self, tmp_path, capsys):
        assert D.main(["--fleet", str(tmp_path / "nope.json")]) == 2
        assert "not found" in capsys.readouterr().err

    @pytest.mark.parametrize("args", [["--as-of", "yesterday"], ["--runway-days", "-1"], ["--max-age-days", "-5"]])
    def test_bad_options_are_rejected(self, tmp_path, capsys, args):
        assert D.main(["--output-dir", str(tmp_path / "o"), *args]) == 2
        assert "error:" in capsys.readouterr().err

    def test_only_the_first_problems_are_listed(self, tmp_path, capsys):
        bad = [_item(account="1")] * 30
        D.main(["--fleet", str(_write(tmp_path, {"images": bad})), "--output-dir", str(tmp_path / "o")])
        assert capsys.readouterr().err.count("images[") == 10

    def test_a_valid_custom_fleet_works(self, tmp_path):
        out = tmp_path / "o"
        assert D.main(["--fleet", str(_write(tmp_path, {"images": [_item()]})), "--output-dir", str(out)]) == 0
        (record,) = json.loads((out / "records.json").read_text())
        assert record["band"] == "PAST_EOL"
        assert record["recommended_target"] == load_metadata().frameworks["djl-inference"]["latest_supported_lmi"]
