# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
from datetime import date

from src.eol.metadata import Metadata, load_metadata


def _write(tmp_path, payload):
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_load_bundled_metadata():
    md = load_metadata()
    assert isinstance(md.snapshot_date, date)
    assert md.source  # source is documented
    assert "djl-inference" in md.frameworks


def test_load_from_explicit_path(tmp_path):
    path = _write(
        tmp_path,
        {
            "snapshot_date": "2026-01-01",
            "source": "test",
            "frameworks": {
                "pytorch-inference": {
                    "latest_supported_version": "2.5.1",
                    "releases": {"2.3.0": "2024-05-20"},
                }
            },
        },
    )
    md = load_metadata(path)
    assert md.snapshot_date == date(2026, 1, 1)
    assert md.lookup_release_date("pytorch-inference", "2.3.0") == date(2024, 5, 20)


def test_lookup_release_date_unknowns():
    md = Metadata(
        snapshot_date=date(2026, 1, 1),
        source="t",
        frameworks={
            "djl-inference": {
                "latest_supported_version": "0.31.0",
                "releases": {"0.29.0": "2024-08-15"},
            }
        },
    )
    assert md.lookup_release_date("djl-inference", "0.29.0") == date(2024, 8, 15)
    assert md.lookup_release_date("djl-inference", "9.9.9") is None  # unknown version
    assert md.lookup_release_date("unknown-fw", "0.29.0") is None  # unknown framework
    assert md.lookup_release_date(None, None) is None
    assert md.lookup_release_date("djl-inference", None) is None


def test_recommended_target():
    md = Metadata(
        snapshot_date=date(2026, 1, 1),
        source="t",
        frameworks={
            "djl-inference": {
                "latest_supported_version": "0.31.0",
                "releases": {"0.29.0": "2024-08-15"},
            }
        },
    )
    assert md.recommended_target("djl-inference") == "0.31.0"
    assert md.recommended_target("unknown-fw") is None
    assert md.recommended_target(None) is None


def test_bundled_dataset_carries_the_published_tables():
    md = load_metadata()
    # Every Region the page lists has exactly one 12-digit account.
    assert len(md.registry) >= 20
    assert md.registry["us-east-1"] == "763104351884"
    assert all(len(a) == 12 and a.isdigit() for a in md.registry.values())
    # Published support rows exist for the frameworks that publish them.
    ga, eol = md.lookup_published_support("pytorch-inference", "2.6.0")
    assert eol > ga
    assert md.lookup_published_support("tensorflow-inference", "2.20.0") is not None
    assert md.lookup_published_support("djl-inference", "0.36.0") is None  # not in the published table


def test_published_eol_date_is_never_before_ga():
    for entry in load_metadata().frameworks.values():
        for minor, row in entry.get("published_support", {}).items():
            assert row["eol"] >= row["ga"], minor


def _eol_of(md, framework, version=None, lmi_version=None):
    """The EOL date the scanner would use for a framework version."""
    from datetime import timedelta

    published = md.lookup_published_support(framework, version) if version else None
    if published:
        return published[1]
    release = md.lookup_release_date(framework, version, lmi_version)
    return release + timedelta(days=365) if release else None


def test_every_recommended_target_is_still_supported_at_the_snapshot_date():
    # The refresh guide says a recommendation must never be past EOL. Nothing enforced it, and a
    # recommended PyTorch version had already passed its EOL date.
    md = load_metadata()
    for name, entry in md.frameworks.items():
        version = entry["latest_supported_version"]
        eol = _eol_of(md, name, version)
        assert eol is not None, f"{name}: recommended {version} has no EOL date"
        assert eol > md.snapshot_date, f"{name}: recommended {version} reaches EOL {eol}, before the snapshot"
    lmi = md.frameworks["djl-inference"]["latest_supported_lmi"]
    lmi_version = lmi.split("-lmi")[1]
    assert _eol_of(md, "djl-inference", None, lmi_version) > md.snapshot_date, lmi


def test_the_recommended_lmi_release_belongs_to_the_recommended_djl_version():
    entry = load_metadata().frameworks["djl-inference"]
    assert entry["latest_supported_lmi"].startswith(entry["latest_supported_version"] + "-lmi")


def test_the_current_pytorch_repository_is_tracked():
    # PyTorch 2.11 and later ship in the "pytorch" repository. Untracked, every current image
    # would be unknown.
    md = load_metadata()
    assert "pytorch" in md.frameworks
    assert md.lookup_published_support("pytorch", "2.14.0") is not None
    assert md.lookup_published_support("pytorch", "2.11.0") is not None
