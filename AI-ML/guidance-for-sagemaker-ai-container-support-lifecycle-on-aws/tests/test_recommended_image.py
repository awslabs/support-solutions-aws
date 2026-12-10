# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The image the Guidance recommends moving to, and how the data records it."""
import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

from src.collector.alerts import format_alert
from src.collector.inventory import render_html
from src.eol.metadata import Metadata, load_metadata
from src.eol.scanner import scan_image

_SPEC = importlib.util.spec_from_file_location(
    "refresh_metadata", Path(__file__).resolve().parent.parent / "scripts" / "refresh_metadata.py"
)
R = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(R)

HOST = "763104351884.dkr.ecr.us-east-1.amazonaws.com/"
NOW = date(2026, 11, 22)
PYTORCH_TAGS = [
    "2.14.0-cpu-amzn2023",
    "2.14.0-cpu-amzn2023-sagemaker",
    "2.14.0-cu133-amzn2023",
    "2.14.0-cu133-amzn2023-sagemaker",
]


def _metadata(tags=PYTORCH_TAGS, repository="pytorch"):
    entry = {
        "latest_supported_version": "2.14.0",
        "releases": {"2.3.0": "2024-04-24", "2.14.0": "2026-11-01"},
    }
    if tags is not None:
        entry["recommended_repository"] = repository
        entry["recommended_tags"] = tags
    return Metadata(
        snapshot_date=NOW,
        source="t",
        registry={"us-east-1": "763104351884"},
        frameworks={"pytorch-inference": entry},
    )


def _scan(tag, metadata=None):
    return scan_image(HOST + "pytorch-inference:" + tag, NOW, metadata or _metadata())


class TestChoosingTheImage:
    def test_a_gpu_image_gets_the_gpu_sagemaker_tag_in_its_own_account_and_region(self):
        record = _scan("2.3.0-gpu-py311-cu121-ubuntu20.04-sagemaker")
        assert record["recommended_image"] == HOST + "pytorch:2.14.0-cu133-amzn2023-sagemaker"

    def test_a_cpu_image_gets_the_cpu_sagemaker_tag(self):
        record = _scan("2.3.0-cpu-py311-ubuntu20.04-sagemaker")
        assert record["recommended_image"] == HOST + "pytorch:2.14.0-cpu-amzn2023-sagemaker"

    def test_the_image_stays_in_the_region_of_the_current_image(self):
        metadata = _metadata()
        metadata.registry["eu-west-1"] = "763104351884"
        uri = "763104351884.dkr.ecr.eu-west-1.amazonaws.com/pytorch-inference:2.3.0-gpu-py311-cu121-ubuntu20.04-sagemaker"
        record = scan_image(uri, NOW, metadata)
        assert record["recommended_image"] == "763104351884.dkr.ecr.eu-west-1.amazonaws.com/pytorch:2.14.0-cu133-amzn2023-sagemaker"

    def test_it_falls_back_to_the_other_tags_when_none_has_the_sagemaker_suffix(self):
        record = _scan("2.3.0-gpu-py311-cu121-ubuntu20.04", _metadata(["2.14.0-cpu-amzn2023", "2.14.0-cu133-amzn2023"]))
        assert record["recommended_image"] == HOST + "pytorch:2.14.0-cu133-amzn2023"

    def test_it_never_guesses_between_several_tags(self):
        both = PYTORCH_TAGS[:2] + ["2.14.0-cpu-py313-amzn2023-sagemaker"]
        assert _scan("2.3.0-cpu-py311-ubuntu20.04-sagemaker", _metadata(both))["recommended_image"] is None

    def test_it_names_nothing_when_no_tag_matches_the_hardware(self):
        assert _scan("2.3.0-gpu-py311-cu121-ubuntu20.04-sagemaker", _metadata(PYTORCH_TAGS[:2]))["recommended_image"] is None

    def test_it_names_nothing_when_the_current_tag_does_not_say_cpu_or_gpu(self):
        assert _scan("2.3.0")["recommended_image"] is None

    def test_it_names_nothing_when_the_data_has_no_tags(self):
        assert _scan("2.3.0-gpu-py311-cu121-ubuntu20.04-sagemaker", _metadata(None))["recommended_image"] is None

    def test_an_image_that_is_not_judged_gets_no_image(self):
        record = scan_image("123456789012.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.3.0-gpu", NOW, _metadata())
        assert record["band"] == "UNKNOWN"
        assert record["recommended_image"] is None


class TestOnlyWhenThereIsSomethingToDo:
    def test_a_supported_image_gets_no_image(self):
        record = _scan("2.14.0-gpu-py312-cu133-amzn2023-sagemaker")
        assert record["band"] == "SUPPORTED"
        assert record["recommended_image"] is None

    def test_an_approaching_image_gets_one(self):
        metadata = _metadata()
        metadata.frameworks["pytorch-inference"]["releases"]["2.12.0"] = "2025-12-01"
        record = _scan("2.12.0-gpu-py312-cu130-amzn2023-sagemaker", metadata)
        assert record["band"] == "RUNWAY"
        assert record["recommended_image"] == HOST + "pytorch:2.14.0-cu133-amzn2023-sagemaker"


class TestBundledData:
    def test_every_recommended_version_has_tags_that_start_with_it(self):
        md = load_metadata()
        for name in ("djl-inference", "pytorch-inference", "pytorch", "tensorflow-inference"):
            entry = md.frameworks[name]
            repository, tags = md.recommended_images(name)
            prefix = (entry.get("latest_supported_lmi") or entry["latest_supported_version"]) + "-"
            assert repository and tags, name
            assert all(tag.startswith(prefix) for tag in tags), name

    def test_an_unknown_framework_has_no_tags(self):
        assert load_metadata().recommended_images("nope") == (None, [])
        assert load_metadata().recommended_images(None) == (None, [])


class TestSurfaces:
    RECORD = {
        "band": "PAST_EOL",
        "source_type": "endpoint",
        "source_name": "ep",
        "image_uri": HOST + "pytorch-inference:2.3.0-gpu",
        "target_account": "123456789012",
        "target_region": "us-east-1",
        "days_to_eol": -5,
        "recommended_target": "2.14.0",
        "recommended_image": HOST + "pytorch:2.14.0-cu133-amzn2023-sagemaker",
    }

    def test_the_alert_names_the_image(self):
        _, body = format_alert([self.RECORD], datetime(2026, 11, 22, tzinfo=timezone.utc))
        assert "recommended_image=" + self.RECORD["recommended_image"] in body

    def test_the_alert_omits_the_image_when_there_is_none(self):
        _, body = format_alert([{**self.RECORD, "recommended_image": None}], datetime(2026, 11, 22, tzinfo=timezone.utc))
        assert "recommended_image" not in body

    def test_the_report_has_a_column_for_it(self):
        html = render_html([self.RECORD], datetime(2026, 11, 22, tzinfo=timezone.utc))
        assert "Recommended image" in html
        assert self.RECORD["recommended_image"] in html


class TestRefreshRecordsTheTags:
    TAGS = {"pytorch": PYTORCH_TAGS + ["2.13.0-cu133-amzn2023"], "tensorflow-inference": ["2.20.0-cpu-py312-amzn2023-sagemaker"]}

    def _doc(self):
        return {
            "frameworks": {
                "pytorch": {"latest_supported_version": "2.14.0"},
                "pytorch-inference": {"latest_supported_version": "2.14.0"},
                "tensorflow-inference": {"latest_supported_version": "2.20.0"},
                "djl-inference": {"latest_supported_version": "0.40.0", "latest_supported_lmi": "0.40.0-lmi31.0.0"},
            }
        }

    def test_page_tags_are_grouped_by_repository(self):
        page = "<td>763104351884.dkr.ecr.<region>.amazonaws.com/pytorch:2.14.0-cpu-amzn2023</td>" * 2
        assert R.extract_catalog_tags(page) == {"pytorch": ["2.14.0-cpu-amzn2023"]}

    def test_it_records_only_the_tags_of_the_recommended_version_and_follows_the_mirror(self):
        doc = self._doc()
        changes, review = R.update_recommended_images(doc, {**self.TAGS, "djl-inference": ["0.40.0-lmi31.0.0-cu130", "0.38.0-lmi30.0.0-cu130"]})
        assert doc["frameworks"]["pytorch-inference"]["recommended_repository"] == "pytorch"
        assert doc["frameworks"]["pytorch-inference"]["recommended_tags"] == PYTORCH_TAGS
        assert doc["frameworks"]["djl-inference"]["recommended_tags"] == ["0.40.0-lmi31.0.0-cu130"]
        assert len(changes) == 4 and review == []

    def test_it_is_idempotent(self):
        doc = self._doc()
        R.update_recommended_images(doc, self.TAGS)
        assert R.update_recommended_images(doc, self.TAGS)[0] == []

    def test_a_version_with_no_tags_goes_to_a_person_and_keeps_the_old_tags(self):
        doc = self._doc()
        doc["frameworks"]["tensorflow-inference"]["recommended_tags"] = ["old"]
        changes, review = R.update_recommended_images(doc, {"pytorch": PYTORCH_TAGS})
        assert doc["frameworks"]["tensorflow-inference"]["recommended_tags"] == ["old"]
        assert any("tensorflow-inference" in line and "no image tag" in line for line in review)
        assert changes

    def test_a_framework_with_no_recommendation_is_skipped(self):
        doc = {"frameworks": {"x": {}}}
        assert R.update_recommended_images(doc, {}) == ([], [])

