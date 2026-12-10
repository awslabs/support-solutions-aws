# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An image only gets a verdict when we can stand behind it.

Covers the three ways a confident verdict used to be wrong: an image that is
not an AWS container, a published EOL date that differs from release
plus 365 days, and Neuron images, which follow a different support path.
"""

from datetime import date

import pytest

from src.eol.metadata import Metadata
from src.eol.scanner import scan_image

AWS = "763104351884"
NOW = date(2026, 11, 18)

MD = Metadata(
    snapshot_date=date(2026, 11, 4),
    source="test",
    registry={"us-east-1": AWS, "cn-north-1": "727897471807"},
    frameworks={
        "djl-inference": {
            "latest_supported_version": "0.38.0",
            "latest_supported_lmi": "0.38.0-lmi30.0.0",
            "releases": {"0.29.0": "2024-08-16"},
            "lmi_releases": {"10.0.0": "2024-06-06", "24.0.0": "2026-04-11"},
        },
        "tensorflow-inference": {
            "latest_supported_version": "2.20.0",
            # Upstream release date (2025-08-13) is a year earlier than the DLC GA date below.
            "releases": {"2.20.0": "2025-08-13"},
            "published_support": {"2.20": {"ga": "2026-08-20", "eol": "2027-08-20"}},
        },
        "pytorch-inference": {
            "latest_supported_version": "2.6.0",
            "releases": {"2.6.0": "2025-01-29"},
            "published_support": {
                "2.6": {"ga": "2025-01-29", "eol": "2026-06-30"},  # longer than 365 days
                "2.12": {"ga": "2026-07-02", "eol": "2027-07-02"},  # newer than the recommended target
            },
        },
    },
)


def uri(repo_tag: str, account: str = AWS, region: str = "us-east-1") -> str:
    return f"{account}.dkr.ecr.{region}.amazonaws.com/{repo_tag}"


class TestRegistry:
    def test_aws_registry_image_gets_a_verdict(self):
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124"), NOW, MD)
        assert rec["band"] == "PAST_EOL"
        assert rec["reason"] is None

    def test_customer_image_with_a_dlc_repo_name_gets_no_verdict(self):
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124", account="123456789012"), NOW, MD)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "not-aws-dlc"
        assert rec["eol_date"] is None
        assert rec["release_date"] is None

    def test_an_aws_account_from_another_region_is_not_accepted(self):
        # 727897471807 owns the China Region images, not us-east-1.
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124", account="727897471807"), NOW, MD)
        assert rec["reason"] == "not-aws-dlc"

    def test_region_with_no_listed_registry_fails_closed(self):
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124", region="xx-fake-1"), NOW, MD)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "registry-unverified"

    def test_snapshot_without_a_registry_fails_closed(self):
        bare = Metadata(snapshot_date=MD.snapshot_date, source="t", frameworks=MD.frameworks)
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124"), NOW, bare)
        assert rec["reason"] == "registry-unverified"

    def test_registry_is_checked_per_region(self):
        rec = scan_image(
            uri("tensorflow-inference:2.20.0-gpu", account="727897471807", region="cn-north-1"), NOW, MD
        )
        assert rec["reason"] is None

    def test_unjudged_images_get_no_upgrade_target(self):
        rec = scan_image(uri("djl-inference:0.29.0-lmi10.0.0-cu124", account="123456789012"), NOW, MD)
        assert rec["recommended_target"] is None


class TestPublishedSupportDates:
    def test_published_eol_date_wins_over_release_plus_365(self):
        # Release plus 365 days would report this image as past EOL since 2026-08-13.
        rec = scan_image(uri("tensorflow-inference:2.20.0-gpu"), NOW, MD)
        assert rec["band"] == "SUPPORTED"
        assert rec["eol_date"] == "2027-08-20"
        assert rec["eol_source"] == "published-eol"
        assert rec["release_date"] == "2026-08-20"  # the published GA date, not the upstream one

    def test_published_date_longer_than_365_days_is_used(self):
        rec = scan_image(uri("pytorch-inference:2.6.0-gpu-py312"), NOW, MD)
        assert rec["eol_date"] == "2026-06-30"
        assert rec["eol_source"] == "published-eol"

    def test_patch_releases_resolve_to_their_minor_line(self):
        rec = scan_image(uri("pytorch-inference:2.6.3-gpu-py312"), NOW, MD)
        assert rec["eol_date"] == "2026-06-30"

    def test_a_version_missing_from_releases_is_still_dated_by_the_published_table(self):
        rec = scan_image(uri("pytorch-inference:2.12.0-gpu-py312"), NOW, MD)
        assert rec["band"] == "SUPPORTED"
        assert rec["eol_source"] == "published-eol"

    def test_versions_without_a_published_date_use_release_plus_365(self):
        rec = scan_image(uri("djl-inference:0.36.0-lmi24.0.0-cu129"), NOW, MD)
        assert rec["eol_source"] == "release+365"
        assert rec["eol_date"] == "2027-04-11"

    def test_stale_snapshot_still_yields_unknown_for_a_published_date(self):
        stale = Metadata(date(2025, 1, 1), "t", MD.frameworks, MD.registry)
        rec = scan_image(uri("tensorflow-inference:2.20.0-gpu"), NOW, stale)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "stale-metadata"


class TestNeuron:
    @pytest.mark.parametrize("tag", ["0.29.0-neuronx-sdk2.19.1", "0.29.0-lmi10.0.0-neuron-sdk"])
    def test_neuron_images_get_no_verdict(self, tag):
        rec = scan_image(uri(f"djl-inference:{tag}"), NOW, MD)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "neuron-unverified"
        assert rec["eol_date"] is None
        assert rec["recommended_target"] is None


class TestReasonsForUnknown:
    def test_unparseable_uri(self):
        assert scan_image("my-registry.example.com/custom:latest", NOW, MD)["reason"] == "unparsed-image"

    def test_framework_not_tracked(self):
        assert scan_image(uri("vllm:0.11.0-gpu-py312"), NOW, MD)["reason"] == "framework-not-tracked"

    def test_version_not_in_snapshot(self):
        assert scan_image(uri("djl-inference:0.99.0-lmi99.0.0"), NOW, MD)["reason"] == "version-not-in-snapshot"

    def test_a_verdict_has_no_reason(self):
        assert scan_image(uri("tensorflow-inference:2.20.0-gpu"), NOW, MD)["reason"] is None


class TestNoImage:
    @pytest.mark.parametrize("uri", [None, ""])
    def test_a_resource_with_no_image_is_unknown_with_its_own_reason(self, uri):
        rec = scan_image(uri, NOW, MD)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "no-image-found"
        assert rec["recommended_target"] is None
        assert rec["eol_date"] is None and rec["framework"] is None

    def test_it_is_not_confused_with_an_image_that_cannot_be_parsed(self):
        assert scan_image("not an image", NOW, MD)["reason"] == "unparsed-image"


class TestRecommendedTarget:
    def test_never_recommends_a_version_older_than_the_image(self):
        # The recommended PyTorch target (2.6.0) is older than this 2.12 image.
        assert scan_image(uri("pytorch-inference:2.12.0-gpu-py312"), NOW, MD)["recommended_target"] is None

    def test_keeps_the_target_when_the_image_is_already_on_it(self):
        assert scan_image(uri("tensorflow-inference:2.20.0-gpu"), NOW, MD)["recommended_target"] == "2.20.0"

    def test_recommends_the_newer_lmi_release(self):
        rec = scan_image(uri("djl-inference:0.36.0-lmi24.0.0-cu129"), NOW, MD)
        assert rec["recommended_target"] == "0.38.0-lmi30.0.0"

    def test_a_tag_with_no_version_is_unknown_but_still_names_the_target(self):
        # Nothing to compare against, so the target is shown; the image gets no verdict.
        rec = scan_image(uri("tensorflow-inference:latest"), NOW, MD)
        assert rec["band"] == "UNKNOWN"
        assert rec["reason"] == "version-not-in-snapshot"
        assert rec["recommended_target"] == "2.20.0"
