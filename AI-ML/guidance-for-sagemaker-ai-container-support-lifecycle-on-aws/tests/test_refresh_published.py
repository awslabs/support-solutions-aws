# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The maintenance script's parsers for the published registry and support tables.

The script lives outside ``src/``, so it is loaded by path. These tests use small
HTML fixtures and make no network calls.
"""

import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "refresh_metadata", Path(__file__).resolve().parent.parent / "scripts" / "refresh_metadata.py"
)
R = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(R)


def _table(rows):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table>{body}</table>"


def _registry_page(dlc_rows):
    header = ["Region", "Code", "Account ID"]
    rows = [header, *dlc_rows]
    algo = [header, ["US East (N. Virginia)", "us-east-1", "683313688378"]]
    return (
        "<h1>Region Availability</h1><h2>Deep Learning Containers\u00b6</h2>"
        + _table(rows)
        + "<h2>SageMaker Algorithm Registry (XGBoost)\u00b6</h2>"
        + _table(algo)
    )


def _code(i):
    """A valid, distinct Region code for fixture row ``i`` (letters vary, one digit)."""
    return f"x{chr(97 + i // 26)}-{chr(97 + i % 26)}{chr(97 + i % 26)}-1"


def _regions(n=22):
    return [["US East (N. Virginia)", "us-east-1", "763104351884"]] + [
        [f"R{i}", _code(i), "763104351884"] for i in range(n - 1)
    ]


class TestRegistry:
    def test_reads_the_deep_learning_containers_table(self):
        registry = R.extract_registry(_registry_page(_regions()))
        assert registry["us-east-1"] == "763104351884"
        assert len(registry) == 22

    def test_never_takes_the_algorithm_registry_accounts(self):
        # The algorithm table also lists us-east-1, with a different account.
        assert "683313688378" not in R.extract_registry(_registry_page(_regions())).values()

    def test_table_order_does_not_matter(self):
        page = _registry_page(_regions())
        swapped = page.split("<h2>")[0] + "<h2>" + page.split("<h2>")[2] + "<h2>" + page.split("<h2>")[1]
        assert R.extract_registry(swapped)["us-east-1"] == "763104351884"

    def test_a_page_that_changed_shape_aborts(self):
        with pytest.raises(ValueError, match="looks wrong"):
            R.extract_registry(_registry_page(_regions(5)))

    def test_a_malformed_account_aborts(self):
        rows = _regions() + [["Bad", "eu-north-1", "12345"]]
        with pytest.raises(ValueError, match="unexpected registry row"):
            R.extract_registry(_registry_page(rows))

    def test_missing_us_east_1_aborts(self):
        rows = [[f"R{i}", _code(i), "763104351884"] for i in range(25)]
        with pytest.raises(ValueError, match="looks wrong"):
            R.extract_registry(_registry_page(rows))


def _policy_page(rows):
    return "<h2>Supported Frameworks</h2>" + _table([["Framework", "Version", "GA Date", "End Date"], *rows])


GOOD_ROWS = [
    ["PyTorch", "2.6", "2025-01-29", "2026-01-29"],
    ["PyTorch Training", "2.6", "2025-01-29", "2026-01-29"],
    ["PyTorch Inference", "2.6", "2025-01-29", "2026-06-30"],
    ["TensorFlow", "2.20", "2026-08-20", "2027-08-20"],
    ["Scikit-Learn", "1.4-2-py312", "2026-04-21", "2026-10-30"],
]


class TestSupportPolicy:
    def test_inference_row_overrides_the_general_row_and_training_is_ignored(self):
        out = R.extract_published_support(_policy_page(GOOD_ROWS))
        assert out["pytorch-inference"]["2.6"] == {"ga": "2025-01-29", "eol": "2026-06-30"}

    def test_row_order_does_not_matter(self):
        out = R.extract_published_support(_policy_page(list(reversed(GOOD_ROWS))))
        assert out["pytorch-inference"]["2.6"]["eol"] == "2026-06-30"

    def test_other_frameworks_are_not_added(self):
        out = R.extract_published_support(_policy_page(GOOD_ROWS))
        assert set(out) == {"pytorch-inference", "pytorch", "tensorflow-inference"}
        assert out["tensorflow-inference"] == {"2.20": {"ga": "2026-08-20", "eol": "2027-08-20"}}

    def test_a_split_tensorflow_version_uses_the_inference_dates_not_the_training_dates(self):
        # The policy page lists one version twice, once for training and once for inference.
        rows = [
            *GOOD_ROWS,
            ["TensorFlow Training", "2.21", "2026-07-10", "2027-07-10"],
            ["TensorFlow Inference", "2.21", "2026-11-20", "2027-11-20"],
        ]
        for ordered in (rows, list(reversed(rows))):
            out = R.extract_published_support(_policy_page(ordered))
            assert out["tensorflow-inference"]["2.21"] == {"ga": "2026-11-20", "eol": "2027-11-20"}
            assert out["tensorflow-inference"]["2.20"] == {"ga": "2026-08-20", "eol": "2027-08-20"}
    def test_a_framework_with_no_rows_aborts(self):
        with pytest.raises(ValueError, match="no published support rows"):
            R.extract_published_support(_policy_page([["TensorFlow", "2.20", "2026-08-20", "2027-08-20"]]))

    def test_eol_date_before_ga_aborts(self):
        rows = [*GOOD_ROWS, ["PyTorch", "2.7", "2025-04-23", "2024-04-23"]]
        with pytest.raises(ValueError, match="before GA"):
            R.extract_published_support(_policy_page(rows))

    def test_a_malformed_date_aborts(self):
        rows = [*GOOD_ROWS, ["PyTorch", "2.7", "April 2025", "2026-04-23"]]
        with pytest.raises(ValueError, match="unexpected support policy row"):
            R.extract_published_support(_policy_page(rows))


class TestApply:
    def test_reports_changes_and_is_idempotent(self):
        doc = {"frameworks": {}}
        support = R.extract_published_support(_policy_page(GOOD_ROWS))
        registry = {"us-east-1": "763104351884"}
        first = R.apply_published(doc, registry, support)
        assert any("registry us-east-1" in c for c in first)
        assert doc["frameworks"]["pytorch-inference"]["published_support"]["2.6"]["eol"] == "2026-06-30"
        assert R.apply_published(doc, registry, support) == []

    def test_reports_a_changed_and_a_removed_row(self):
        doc = {"dlc_registry": {"us-east-1": "763104351884", "eu-west-1": "763104351884"}, "frameworks": {}}
        changes = R.apply_published(doc, {"us-east-1": "999999999999"}, R.extract_published_support(_policy_page(GOOD_ROWS)))
        assert "registry us-east-1: 763104351884 -> 999999999999" in changes
        assert "registry eu-west-1: removed" in changes


class TestFetchAllowlist:
    @pytest.mark.parametrize(
        "url",
        [
            "http://aws.github.io/deep-learning-containers/reference/support_policy/",
            "https://evil.example.com/deep-learning-containers/reference/support_policy/",
            "https://aws.github.io.evil.example.com/x",
            "file:///etc/passwd",
        ],
    )
    def test_refuses_anything_but_https_on_the_published_host(self, url):
        with pytest.raises(ValueError, match="refusing to fetch"):
            R._get_text(url)


# ---- LMI discovery and reconciliation -------------------------------------------------------


def _release(tag, published="2026-11-20T10:00:00Z", **extra):
    return {"tag_name": tag, "published_at": published, "prerelease": False, "draft": False, **extra}


class TestDiscoverLmi:
    def test_reads_the_djl_and_lmi_versions_from_a_release_tag(self):
        found = R.discover_lmi([_release("v1.0-djl-0.40.0-inf-lmi-31.0.0-cu130")])
        assert found == {"31.0.0": {"djl": "0.40.0", "date": "2026-11-20"}}

    def test_uses_the_earliest_date_across_revisions_and_cuda_variants(self):
        found = R.discover_lmi(
            [
                _release("v1.1-djl-0.38.0-inf-lmi-30.0.0-cu130", "2026-11-12T00:00:00Z"),
                _release("v1.0-djl-0.38.0-inf-lmi-30.0.0-cu130", "2026-10-15T00:00:00Z"),
                _release("v1.0-djl-0.38.0-inf-lmi-30.0.0-cu129", "2026-10-20T00:00:00Z"),
            ]
        )
        assert found["30.0.0"]["date"] == "2026-10-15"

    def test_ignores_everything_that_is_not_an_lmi_release(self):
        found = R.discover_lmi(
            [
                _release("v1.0-hf-5.22.2-pt-2.14.0-tr-neuronx-sdk2.33.0-py314"),
                _release("v1.32-base-ec2-13.0.0-gpu-py312"),
                _release("v1.0-djl-0.40.0-training-lmi-31.0.0"),
                _release("not-a-tag"),
                _release(None),
            ]
        )
        assert found == {}

    def test_ignores_drafts_prereleases_and_releases_without_a_date(self):
        tag = "v1.0-djl-0.40.0-inf-lmi-31.0.0-cu130"
        found = R.discover_lmi(
            [
                _release(tag, prerelease=True),
                _release(tag, draft=True),
                {"tag_name": tag, "published_at": None},
                {"tag_name": tag, "published_at": "yesterday"},
            ]
        )
        assert found == {}


def _djl_doc():
    return {
        "frameworks": {
            "djl-inference": {
                "latest_supported_version": "0.38.0",
                "latest_supported_lmi": "0.38.0-lmi30.0.0",
                "releases": {"0.38.0": "2026-09-22"},
                "lmi_releases": {"29.0.0": "2026-09-21", "30.0.0": "2026-10-15"},
            }
        }
    }


class TestReconcileDjl:
    NEW = {"31.0.0": {"djl": "0.40.0", "date": "2026-11-20"}}

    def test_adds_a_new_lmi_release_and_its_djl_version_and_recommends_it(self):
        doc = _djl_doc()
        changes, review = R.reconcile_djl(doc, self.NEW, lambda djl: "2026-11-20")
        entry = doc["frameworks"]["djl-inference"]
        assert entry["lmi_releases"]["31.0.0"] == "2026-11-20"
        assert entry["releases"]["0.40.0"] == "2026-11-20"
        assert (entry["latest_supported_version"], entry["latest_supported_lmi"]) == ("0.40.0", "0.40.0-lmi31.0.0")
        assert review == []
        assert any("added LMI 31.0.0" in c for c in changes)

    def test_a_djl_version_with_no_release_date_is_left_for_a_person(self):
        doc = _djl_doc()
        changes, review = R.reconcile_djl(doc, self.NEW, lambda djl: None)
        entry = doc["frameworks"]["djl-inference"]
        assert "0.40.0" not in entry["releases"]
        # Not recommended: the version has no date, so its EOL could not be computed.
        assert entry["latest_supported_lmi"] == "0.38.0-lmi30.0.0"
        assert any("DJL Serving 0.40.0 has no release date" in r for r in review)

    def test_an_existing_lmi_date_is_never_overwritten(self):
        doc = _djl_doc()
        discovered = {"30.0.0": {"djl": "0.38.0", "date": "2026-11-12"}}
        changes, review = R.reconcile_djl(doc, discovered, lambda djl: None)
        assert doc["frameworks"]["djl-inference"]["lmi_releases"]["30.0.0"] == "2026-10-15"
        assert changes == []
        assert any("LMI 30.0.0" in r and "Not changed" in r for r in review)

    def test_it_is_idempotent(self):
        doc = _djl_doc()
        R.reconcile_djl(doc, self.NEW, lambda djl: "2026-11-20")
        changes, review = R.reconcile_djl(doc, self.NEW, lambda djl: "2026-11-20")
        assert changes == [] and review == []

    def test_nothing_discovered_changes_nothing(self):
        doc = _djl_doc()
        assert R.reconcile_djl(doc, {}, lambda djl: None) == ([], [])
        assert doc == _djl_doc()

    def test_versions_sort_numerically_not_as_text(self):
        doc = _djl_doc()
        doc["frameworks"]["djl-inference"]["lmi_releases"]["9.0.0"] = "2024-01-01"
        discovered = {"31.0.0": {"djl": "0.40.0", "date": "2026-11-20"}}
        R.reconcile_djl(doc, discovered, lambda djl: "2026-11-20")
        assert doc["frameworks"]["djl-inference"]["latest_supported_lmi"] == "0.40.0-lmi31.0.0"


# ---- the catalog ----------------------------------------------------------------------------


def _catalog_page(repos):
    rows = "".join(f"<tr><td>X</td><td>763104351884.dkr.ecr.&lt;region&gt;.amazonaws.com/{r}:{t}</td></tr>" for r, t in repos)
    return f"<table>{rows}</table>"


# Real shapes only: the example column holds the host, the repository and the tag.
_BASE = [(f"repo{i}", "1.0.0") for i in range(12)]


def _page(extra=()):
    return _catalog_page(_BASE + list(extra)).replace("&lt;region&gt;", "<region>")


class TestCatalog:
    def test_reads_repositories_and_their_versions(self):
        catalog = R.extract_catalog(_page([("pytorch", "2.14.0-cu133-amzn2023-sagemaker"), ("pytorch", "2.12.1-cpu"), ("pytorch", "2.14.0-cpu")]))
        assert catalog["pytorch"] == ["2.12.1", "2.14.0"]
        assert catalog["repo0"] == ["1.0.0"]

    def test_sorts_versions_numerically(self):
        catalog = R.extract_catalog(_page([("pytorch", "2.9.0-x"), ("pytorch", "2.10.0-x"), ("pytorch", "2.2.0-x")]))
        assert catalog["pytorch"] == ["2.2.0", "2.9.0", "2.10.0"]

    def test_a_tag_with_no_version_still_records_the_repository(self):
        assert R.extract_catalog(_page([("djl-inference", "latest")]))["djl-inference"] == []

    def test_a_page_that_changed_shape_aborts(self):
        with pytest.raises(ValueError, match="looks wrong"):
            R.extract_catalog(_catalog_page([("pytorch", "2.14.0")]))

    def test_the_first_run_records_a_baseline_and_reports_nothing(self):
        doc = {}
        assert R.compare_catalog(doc, ["a", "b"]) == []
        assert doc["catalog_repositories"] == ["a", "b"]

    def test_a_new_repository_is_reported_and_recorded(self):
        doc = {"catalog_repositories": ["a", "b"]}
        review = R.compare_catalog(doc, ["a", "b", "pytorch"])
        assert len(review) == 1 and "new image repository in the catalog: pytorch" in review[0]
        assert doc["catalog_repositories"] == ["a", "b", "pytorch"]

    def test_a_removed_repository_is_reported(self):
        review = R.compare_catalog({"catalog_repositories": ["a", "b"]}, ["a"])
        assert review == ["image repository no longer in the catalog: b"]

    def test_an_unchanged_catalog_reports_nothing(self):
        assert R.compare_catalog({"catalog_repositories": ["a", "b"]}, ["a", "b"]) == []

    def test_the_same_repository_is_not_reported_twice(self):
        doc = {"catalog_repositories": ["a"]}
        R.compare_catalog(doc, ["a", "pytorch"])
        assert R.compare_catalog(doc, ["a", "pytorch"]) == []


# ---- recommendations ------------------------------------------------------------------------


def _reco_doc(current="2.14.0", newer_row=True):
    support = {"2.14": {"ga": "2026-09-28", "eol": "2027-09-28"}}
    if newer_row:
        support["2.15"] = {"ga": "2026-11-10", "eol": "2027-11-10"}
    return {
        "frameworks": {
            "pytorch": {"latest_supported_version": current, "published_support": support},
            "pytorch-inference": {"latest_supported_version": current, "published_support": {}},
            "tensorflow-inference": {"latest_supported_version": "2.20.0", "published_support": {"2.20": {"ga": "2026-08-20", "eol": "2027-08-20"}}},
        }
    }


class TestRecommendations:
    CATALOG = {"pytorch": ["2.12.1", "2.14.0", "2.15.0"], "tensorflow-inference": ["2.20.0"]}

    def test_a_newer_catalog_version_with_a_future_eol_date_becomes_the_recommendation(self):
        doc = _reco_doc()
        changes, review = R.update_recommendations(doc, self.CATALOG, "2026-11-21")
        assert doc["frameworks"]["pytorch"]["latest_supported_version"] == "2.15.0"
        assert review == []
        assert any("pytorch: recommended version 2.14.0 -> 2.15.0" in c for c in changes)

    def test_the_older_repository_follows_the_newer_one(self):
        doc = _reco_doc()
        R.update_recommendations(doc, self.CATALOG, "2026-11-21")
        assert doc["frameworks"]["pytorch-inference"]["latest_supported_version"] == "2.15.0"

    def test_a_newer_version_with_no_published_eol_date_is_left_for_a_person(self):
        doc = _reco_doc(newer_row=False)
        changes, review = R.update_recommendations(doc, self.CATALOG, "2026-11-21")
        assert doc["frameworks"]["pytorch"]["latest_supported_version"] == "2.14.0"
        assert len(review) == 1 and "2.15.0" in review[0]

    def test_a_newer_version_whose_eol_date_has_passed_is_not_recommended(self):
        doc = _reco_doc()
        doc["frameworks"]["pytorch"]["published_support"]["2.15"]["eol"] = "2026-11-01"
        _, review = R.update_recommendations(doc, self.CATALOG, "2026-11-21")
        assert doc["frameworks"]["pytorch"]["latest_supported_version"] == "2.14.0"
        assert review

    def test_nothing_changes_when_the_recommendation_is_already_the_newest(self):
        doc = _reco_doc()
        catalog = {"pytorch": ["2.12.1", "2.14.0"], "tensorflow-inference": ["2.20.0"]}
        assert R.update_recommendations(doc, catalog, "2026-11-21") == ([], [])

    def test_a_repository_missing_from_the_data_is_skipped(self):
        assert R.update_recommendations({"frameworks": {}}, self.CATALOG, "2026-11-21") == ([], [])


# ---- the report and the freshness gate ------------------------------------------------------


class TestReport:
    def test_lists_changes_review_items_and_what_could_not_be_checked(self):
        text = R.build_report(["added LMI 31.0.0"], ["new image repository: x"], ["djl-inference:0.99.0"])
        assert "## What changed\n- added LMI 31.0.0" in text
        assert "## Needs a person\n- new image repository: x" in text
        assert "## Could not be checked\n- djl-inference:0.99.0" in text
        assert "Nothing here merges itself" in text

    def test_says_so_when_only_the_dates_changed(self):
        text = R.build_report([], [], [])
        assert "No data changed except the verification dates." in text
        assert "## Needs a person" not in text


class TestFreshnessGate:
    def _data(self, tmp_path, monkeypatch, snapshot):
        path = tmp_path / "data.json"
        path.write_text(json.dumps({"snapshot_date": snapshot}))
        monkeypatch.setattr(R, "DATA_PATH", path)

    def test_passes_within_the_limit_and_makes_no_network_call(self, tmp_path, monkeypatch, capsys):
        from datetime import datetime, timezone

        self._data(tmp_path, monkeypatch, datetime.now(timezone.utc).date().isoformat())
        monkeypatch.setattr(R, "_get_text", lambda url: pytest.fail("the freshness gate must stay offline"))
        monkeypatch.setattr(R, "_get", lambda url: pytest.fail("the freshness gate must stay offline"))
        assert R.main(["--max-age-days", "7"]) == 0
        assert "within the 7-day limit" in capsys.readouterr().out

    def test_fails_when_the_data_is_older_than_the_limit(self, tmp_path, monkeypatch, capsys):
        self._data(tmp_path, monkeypatch, "2020-01-01")
        assert R.main(["--max-age-days", "30"]) == 1
        assert "Run the refresh" in capsys.readouterr().out

    def test_the_limit_is_inclusive(self, tmp_path, monkeypatch):
        from datetime import datetime, timedelta, timezone

        self._data(tmp_path, monkeypatch, (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat())
        assert R.main(["--max-age-days", "7"]) == 0
        assert R.main(["--max-age-days", "6"]) == 1


class TestGithubHostGuard:
    @pytest.mark.parametrize(
        "url",
        ["http://api.github.com/x", "https://evil.example.com/x", "https://api.github.com.evil.example.com/x", "file:///etc/passwd"],
    )
    def test_the_token_is_only_ever_sent_to_the_github_api(self, url, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "secret")
        with pytest.raises(ValueError, match="refusing to call"):
            R._get(url)


# ---- main, end to end, with the network replaced ---------------------------------------------


class TestMain:
    """Run the whole script against a copy of the real data, with every page and API call faked."""

    @pytest.fixture
    def env(self, tmp_path, monkeypatch):
        import shutil

        data = tmp_path / "data.json"
        shutil.copy(R.DATA_PATH, data)
        # Start from the data as it was before LMI 31 shipped, so that there is something new to find.
        before = json.loads(data.read_text())
        djl = before["frameworks"]["djl-inference"]
        del djl["lmi_releases"]["31.0.0"], djl["releases"]["0.40.0"]
        djl["latest_supported_version"], djl["latest_supported_lmi"] = "0.38.0", "0.38.0-lmi30.0.0"
        data.write_text(json.dumps(before))
        monkeypatch.setattr(R, "DATA_PATH", data)
        pages = {
            R.REGION_AVAILABILITY_URL: _registry_page(_regions()),
            R.SUPPORT_POLICY_URL: _policy_page(GOOD_ROWS),
            R.AVAILABLE_IMAGES_URL: _page([("pytorch", "2.6.0-x"), ("tensorflow-inference", "2.20.0-x")]),
        }
        calls = []
        monkeypatch.setattr(R, "_get_text", lambda url: calls.append(url) or pages[url])
        monkeypatch.setattr(R, "fetch_dlc_releases", lambda: [_release("v1.0-djl-0.40.0-inf-lmi-31.0.0-cu130")])
        # Dates already in the data come back unchanged, and new DJL Serving versions get a date.
        known = {}
        for name, entry in json.loads(data.read_text())["frameworks"].items():
            known.update({(name, v): d for v, d in entry.get("releases", {}).items()})
        monkeypatch.setattr(R, "resolve_date", lambda fw, v: known.get((fw, v), "2026-11-20"))
        return type("Env", (), {"data": data, "pages": pages, "calls": calls, "tmp": tmp_path})

    def test_check_reports_changes_and_writes_nothing(self, env, capsys):
        before = env.data.read_bytes()
        assert R.main(["--check"]) == 1
        out = capsys.readouterr().out
        assert "change: added LMI 31.0.0" in out and "the data differs from its sources" in out
        assert env.data.read_bytes() == before

    def test_a_normal_run_writes_the_data_and_the_report(self, env, capsys):
        report = env.tmp / "report.md"
        assert R.main(["--report-file", str(report)]) == 0
        written = json.loads(env.data.read_text())
        assert written["frameworks"]["djl-inference"]["lmi_releases"]["31.0.0"] == "2026-11-20"
        assert written["frameworks"]["djl-inference"]["latest_supported_lmi"] == "0.40.0-lmi31.0.0"
        assert written["snapshot_date"] == written["published_tables_date"]
        assert "added LMI 31.0.0" in report.read_text()

    def test_a_second_run_finds_nothing_to_change(self, env, capsys):
        assert R.main([]) == 0
        capsys.readouterr()
        assert R.main(["--check"]) == 0
        assert "the data matches its sources" in capsys.readouterr().out

    def test_the_check_does_not_write_a_report(self, env):
        report = env.tmp / "report.md"
        R.main(["--check", "--report-file", str(report)])
        assert not report.exists()

    @pytest.mark.parametrize("which", ["REGION_AVAILABILITY_URL", "SUPPORT_POLICY_URL", "AVAILABLE_IMAGES_URL"])
    def test_a_page_that_changed_shape_stops_the_run_before_anything_is_written(self, env, which, capsys):
        before = env.data.read_bytes()
        env.pages[getattr(R, which)] = "<p>this page has no tables</p>"
        assert R.main([]) == 3
        assert "could not refresh from the published pages" in capsys.readouterr().err
        assert env.data.read_bytes() == before

    def test_a_rate_limit_stops_the_run_before_anything_is_written(self, env, monkeypatch, capsys):
        def limited():
            raise R.RateLimited("GitHub API rate limit exceeded.")

        monkeypatch.setattr(R, "fetch_dlc_releases", limited)
        before = env.data.read_bytes()
        assert R.main([]) == 2
        assert "rate limit" in capsys.readouterr().err
        assert env.data.read_bytes() == before

    def test_an_unreachable_github_stops_the_run_before_anything_is_written(self, env, monkeypatch, capsys):
        import urllib.error

        def down():
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(R, "fetch_dlc_releases", down)
        before = env.data.read_bytes()
        assert R.main([]) == 3
        assert env.data.read_bytes() == before

    def test_published_only_makes_no_github_call_and_keeps_the_snapshot_date(self, env, monkeypatch):
        monkeypatch.setattr(R, "fetch_dlc_releases", lambda: pytest.fail("published-only must not call GitHub"))
        monkeypatch.setattr(R, "resolve_date", lambda fw, v: pytest.fail("published-only must not call GitHub"))
        snapshot = json.loads(env.data.read_text())["snapshot_date"]
        assert R.main(["--published-only"]) == 0
        written = json.loads(env.data.read_text())
        assert written["snapshot_date"] == snapshot
        assert "31.0.0" not in written["frameworks"]["djl-inference"]["lmi_releases"]

    def test_a_hand_dated_version_is_not_reported_as_unresolved(self, env, monkeypatch, capsys):
        monkeypatch.setattr(R, "resolve_date", lambda fw, v: None if (fw, v) == ("djl-inference", "0.38.0") else "2026-11-20")
        R.main(["--check"])
        assert "djl-inference:0.38.0" not in capsys.readouterr().err

    def test_a_version_that_cannot_be_dated_is_reported_as_unresolved(self, env, monkeypatch, capsys):
        monkeypatch.setattr(R, "resolve_date", lambda fw, v: None if (fw, v) == ("djl-inference", "0.36.0") else "2026-11-20")
        R.main(["--check"])
        assert "UNRESOLVED (verify manually): djl-inference:0.36.0" in capsys.readouterr().err

    def test_a_new_catalog_repository_is_reported_for_a_person(self, env, capsys):
        data = json.loads(env.data.read_text())
        data["catalog_repositories"] = [f"repo{i}" for i in range(12)]
        env.data.write_text(json.dumps(data))
        env.pages[R.AVAILABLE_IMAGES_URL] = _page([("pytorch", "2.6.0-x"), ("brand-new-repo", "1.0.0-x"), ("tensorflow-inference", "2.20.0-x")])
        R.main(["--check"])
        assert "NEEDS A PERSON: new image repository in the catalog: brand-new-repo" in capsys.readouterr().out
