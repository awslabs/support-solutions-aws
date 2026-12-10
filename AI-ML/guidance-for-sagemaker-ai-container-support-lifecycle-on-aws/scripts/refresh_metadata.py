#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Refresh release dates in the bundled DLC metadata from upstream sources.

Development/maintenance tool — NOT part of the deployed Lambda. It re-verifies
the release date of every version already listed in
``src/eol/data/dlc_available_images.json`` against the authoritative upstream
project (framework release dates), and bumps ``snapshot_date`` to today.

It also refreshes two tables published by the AWS Deep Learning Containers
project, from their public documentation pages: the registry account that owns
the images in each Region, and the EOL date for each framework version
(see docs/metadata-refresh.md). A published EOL date takes precedence
over the estimated date (release date plus 365 days, or plus 6 months for DJL-LMI) when the solution computes End of Life.

It does NOT invent or add versions: deciding which versions ship as SageMaker
DLCs is a manual reconciliation against the AWS Deep Learning Containers
available-images list (see docs/metadata-refresh.md). New versions are added by
hand; this script keeps the dates and snapshot current.

Usage:
    python scripts/refresh_metadata.py                   # write changes
    python scripts/refresh_metadata.py --check           # report drift, write nothing
    python scripts/refresh_metadata.py --max-age-days 7  # offline: fail if the data is older than 7 days
    python scripts/refresh_metadata.py --published-only  # refresh only the published tables
    python scripts/refresh_metadata.py --report-file pr.md  # also write a pull request description

"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent.parent / "src" / "eol" / "data" / "dlc_available_images.json"

# How to resolve a release date per framework (ECR repo name).
FRAMEWORK_SOURCES = {
    "djl-inference": {"repo": "deepjavalibrary/djl-serving", "tag_prefix": "v"},
    "pytorch-inference": {"repo": "pytorch/pytorch", "tag_prefix": "v"},
    # PyTorch 2.11 and later ship in the "pytorch" repository, not "pytorch-inference".
    "pytorch": {"repo": "pytorch/pytorch", "tag_prefix": "v"},
    "tensorflow-inference": {"repo": "tensorflow/tensorflow", "tag_prefix": "v"},
}


class RateLimited(Exception):
    """Raised when the GitHub API returns a rate-limit response."""


def _get(url: str):
    import os

    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname != "api.github.com":
        # The token below must never be sent anywhere else.
        raise ValueError(f"refusing to call {url}: only https://api.github.com/ is allowed")
    headers = {"User-Agent": "eol-refresh", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        # Justification for the B310 suppression below: url is always a
        # hardcoded "https://api.github.com/..." literal built from this tool's
        # own constants, never from user or network input, so the non-HTTP(S)
        # schemes B310 guards against (file://, ftp://) cannot occur here.
        with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise RateLimited(
                "GitHub API rate limit exceeded. Wait and retry, or set GITHUB_TOKEN "
                "for a higher limit."
            ) from exc
        raise


# Public documentation pages published by the AWS Deep Learning Containers project.
PUBLISHED_HOST = "aws.github.io"
REGION_AVAILABILITY_URL = "https://aws.github.io/deep-learning-containers/reference/region_availability/"
SUPPORT_POLICY_URL = "https://aws.github.io/deep-learning-containers/reference/support_policy/"
AVAILABLE_IMAGES_URL = "https://aws.github.io/deep-learning-containers/reference/available_images/"
DLC_REPO = "aws/deep-learning-containers"

# Repositories whose recommended version follows the newest version in the catalog.
CATALOG_RECOMMENDED = ("pytorch", "tensorflow-inference")
# An older repository whose images are recommended to move to a newer one.
MIRRORS = {"pytorch-inference": "pytorch"}

# Support policy table rows that apply to each inference repo, least specific first so
# that a row for the inference container overrides a general one for the same version.
PUBLISHED_FRAMEWORK_NAMES = {
    "pytorch-inference": ("PyTorch", "PyTorch Inference"),
    "pytorch": ("PyTorch",),
    "tensorflow-inference": ("TensorFlow", "TensorFlow Inference"),
}

_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_ACCOUNT_RE = re.compile(r"^\d{12}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MINOR_RE = re.compile(r"^\d+\.\d+$")
MIN_REGISTRY_REGIONS = 20  # the page lists 38; far fewer means the page changed shape
MIN_CATALOG_REPOSITORIES = 10  # the page lists dozens; far fewer means the page changed shape
_CATALOG_IMAGE_RE = re.compile(r"amazonaws\.com/([a-z0-9][a-z0-9_.-]*):([A-Za-z0-9._-]+)")
_TAG_VERSION_RE = re.compile(r"^(\d+\.\d+(?:\.\d+)?)")
# DLC release tag for a DJL-LMI image: v1.0-djl-0.40.0-inf-lmi-31.0.0-cu130
_LMI_TAG_RE = re.compile(r"^v\d+\.\d+-djl-(?P<djl>\d+\.\d+\.\d+)-inf-lmi-(?P<lmi>\d+\.\d+\.\d+)(?:-[a-z0-9]+)?$")


def _get_text(url: str) -> str:
    """Fetch a documentation page. Only https URLs on the published host are allowed."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname != PUBLISHED_HOST:
        raise ValueError(f"refusing to fetch {url}: only https://{PUBLISHED_HOST}/ is allowed")
    req = urllib.request.Request(url, headers={"User-Agent": "eol-refresh"})
    # Justification for the B310 suppression below: the scheme and host are checked
    # above, so the non-HTTP(S) schemes B310 guards against cannot reach this call.
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310
        return resp.read(5_000_000).decode("utf-8", errors="replace")


class _TableParser(HTMLParser):
    """Collect each table as ``(preceding heading, rows of cell text)``."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[tuple[str, list[list[str]]]] = []
        self._heading = ""
        self._in_heading = False
        self._rows: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3"):
            self._in_heading, self._heading = True, ""
        elif tag == "table":
            self._rows = []
        elif tag == "tr" and self._rows is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3"):
            self._in_heading = False
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._rows is not None:
            self._rows.append(self._row)
            self._row = None
        elif tag == "table" and self._rows is not None:
            self.tables.append((self._heading.strip().rstrip("\u00b6").strip(), self._rows))
            self._rows = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        elif self._in_heading:
            self._heading += data


def parse_tables(page: str) -> list[tuple[str, list[list[str]]]]:
    parser = _TableParser()
    parser.feed(page)
    return parser.tables


def extract_registry(page: str) -> dict[str, str]:
    """Region code -> AWS Deep Learning Containers registry account.

    The page also lists the SageMaker Algorithm Registry, which uses different
    accounts, so the table is chosen by its heading and never by position.
    """
    registry: dict[str, str] = {}
    for heading, rows in parse_tables(page):
        if heading == "Deep Learning Containers" and rows and rows[0][:3] == ["Region", "Code", "Account ID"]:
            for row in rows[1:]:
                if len(row) < 3:
                    continue
                code, account = row[1], row[2]
                if not _REGION_RE.match(code) or not _ACCOUNT_RE.match(account):
                    raise ValueError(f"unexpected registry row: {row}")
                registry[code] = account
    if len(registry) < MIN_REGISTRY_REGIONS or "us-east-1" not in registry:
        raise ValueError(f"registry table looks wrong ({len(registry)} Regions); not updating")
    return registry


def extract_published_support(page: str) -> dict[str, dict[str, dict[str, str]]]:
    """Repo name -> minor version -> ``{"ga", "eol"}`` from the support policy table."""
    out: dict[str, dict[str, dict[str, str]]] = {repo: {} for repo in PUBLISHED_FRAMEWORK_NAMES}
    for _, rows in parse_tables(page):
        # The fourth column is the end of support date; identify the table by its first three headers.
        if not rows or len(rows[0]) < 4 or rows[0][:3] != ["Framework", "Version", "GA Date"]:
            continue
        # Apply general rows first so a more specific one (PyTorch Inference) wins.
        for repo, names in PUBLISHED_FRAMEWORK_NAMES.items():
            for name in names:
                for row in rows[1:]:
                    if len(row) < 4 or row[0] != name:
                        continue
                    version, ga, eol = row[1], row[2], row[3]
                    if not (_MINOR_RE.match(version) and _DATE_RE.match(ga) and _DATE_RE.match(eol)):
                        raise ValueError(f"unexpected support policy row: {row}")
                    if eol < ga:
                        raise ValueError(f"EOL date before GA: {row}")
                    out[repo][version] = {"ga": ga, "eol": eol}
    for repo, rows_ in out.items():
        if not rows_:
            raise ValueError(f"no published support rows for {repo}; not updating")
    return out


def apply_published(doc: dict, registry: dict[str, str], support: dict) -> list[str]:
    """Write the published tables into the dataset. Returns a list of changes."""
    changes: list[str] = []
    if doc.get("dlc_registry") != registry:
        old = doc.get("dlc_registry", {})
        changes += [f"registry {r}: {old.get(r)} -> {a}" for r, a in sorted(registry.items()) if old.get(r) != a]
        changes += [f"registry {r}: removed" for r in sorted(set(old) - set(registry))]
        doc["dlc_registry"] = dict(sorted(registry.items()))
    for repo, rows in support.items():
        entry = doc.setdefault("frameworks", {}).setdefault(repo, {})
        old = entry.get("published_support", {})
        if old != rows:
            changes += [f"published {repo} {v}: {old.get(v)} -> {r}" for v, r in sorted(rows.items()) if old.get(v) != r]
            changes += [f"published {repo} {v}: removed" for v in sorted(set(old) - set(rows))]
            entry["published_support"] = dict(sorted(rows.items(), key=lambda kv: [int(x) for x in kv[0].split(".")]))
    return changes


def _vkey(version: str) -> tuple[int, ...]:
    """Sort key for a dotted version, padded so that 2.14 and 2.14.0 compare equal."""
    parts = [int(x) for x in version.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def extract_catalog(page: str) -> dict[str, list[str]]:
    """Repository -> versions, from the example image URIs on the available images page."""
    found: dict[str, set[str]] = {}
    for repo, tag in _CATALOG_IMAGE_RE.findall(page):
        versions = found.setdefault(repo, set())
        match = _TAG_VERSION_RE.match(tag)
        if match:
            versions.add(match.group(1))
    if len(found) < MIN_CATALOG_REPOSITORIES:
        raise ValueError(f"catalog page looks wrong ({len(found)} repositories); not updating")
    return {repo: sorted(versions, key=_vkey) for repo, versions in sorted(found.items())}


def extract_catalog_tags(page: str) -> dict[str, list[str]]:
    """Repository -> image tags, from the example image URIs on the available images page."""
    found: dict[str, set[str]] = {}
    for repo, tag in _CATALOG_IMAGE_RE.findall(page):
        found.setdefault(repo, set()).add(tag)
    return {repo: sorted(tags) for repo, tags in sorted(found.items())}
def update_recommended_images(doc: dict, tags: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """Record the image repository and tags for each recommended version.
    The collector uses them to name the image to move to (``recommended_image``). A recommended version
    with no tags in the catalog is reported for a person, and the recorded tags are left alone.
    """
    changes: list[str] = []
    review: list[str] = []
    for framework, entry in sorted(doc.get("frameworks", {}).items()):
        version = entry.get("latest_supported_version")
        if not version:
            continue
        repository = MIRRORS.get(framework, framework)
        prefix = f"{entry.get('latest_supported_lmi') or version}-"
        found = sorted(tag for tag in tags.get(repository, []) if tag.startswith(prefix))
        if not found:
            review.append(
                f"{framework}: the catalog lists no image tag for the recommended version {version} "
                f"in {repository}. Check the available images page."
            )
            continue
        if (entry.get("recommended_repository"), entry.get("recommended_tags")) != (repository, found):
            changes.append(f"{framework}: recommended image tags {entry.get('recommended_tags')} -> {found}")
            entry["recommended_repository"], entry["recommended_tags"] = repository, found
    return changes, review
def compare_catalog(doc: dict, repositories: list[str]) -> list[str]:
    """Record the catalog's repositories and report ones that appeared or disappeared.

    The first run records a baseline and reports nothing. A new repository matters because an
    image in a repository the data does not track is unknown, which is how the PyTorch move to a new
    repository went unnoticed.
    """
    previous = doc.get("catalog_repositories")
    doc["catalog_repositories"] = repositories
    if previous is None:
        return []
    review = [
        f"new image repository in the catalog: {repo}. Decide whether the data should track it. "
        "An image in a repository that is not tracked is unknown (framework-not-tracked)."
        for repo in sorted(set(repositories) - set(previous))
    ]
    review += [f"image repository no longer in the catalog: {repo}" for repo in sorted(set(previous) - set(repositories))]
    return review


def update_recommendations(doc: dict, catalog: dict[str, list[str]], today: str) -> tuple[list[str], list[str]]:
    """Point each recommended version at the newest one in the catalog, when that is safe.

    It is safe when the version has a published EOL date after today. Otherwise it is reported for
    a person to decide, and nothing changes.
    """
    changes: list[str] = []
    review: list[str] = []
    frameworks = doc.get("frameworks", {})
    for repo in CATALOG_RECOMMENDED:
        versions, entry = catalog.get(repo), frameworks.get(repo)
        if not versions or entry is None:
            continue
        newest, current = max(versions, key=_vkey), entry.get("latest_supported_version")
        if current and _vkey(newest) <= _vkey(current):
            continue
        row = entry.get("published_support", {}).get(".".join(newest.split(".")[:2]))
        if row and row["eol"] > today:
            entry["latest_supported_version"] = newest
            changes.append(f"{repo}: recommended version {current} -> {newest} (the newest in the catalog)")
        else:
            review.append(
                f"{repo}: the catalog lists {newest}, newer than the recommended {current}, but no published EOL "
                "date after today covers it. Check it, then set latest_supported_version by hand."
            )
    for older, newer in MIRRORS.items():
        if older in frameworks and newer in frameworks:
            target = frameworks[newer].get("latest_supported_version")
            if target and frameworks[older].get("latest_supported_version") != target:
                changes.append(f"{older}: recommended version {frameworks[older].get('latest_supported_version')} -> {target} (follows {newer})")
                frameworks[older]["latest_supported_version"] = target
    return changes, review


def discover_lmi(releases: list[dict]) -> dict[str, dict[str, str]]:
    """LMI version -> the DJL Serving version it ships with and its earliest release date.

    The earliest date across revisions and CUDA variants is used, which is the first time the
    image was published. A release without a date is ignored, never guessed.
    """
    found: dict[str, dict[str, str]] = {}
    for release in releases:
        if release.get("prerelease") or release.get("draft"):
            continue
        match = _LMI_TAG_RE.match(str(release.get("tag_name") or ""))
        published = str(release.get("published_at") or "")[:10]
        if not match or not _DATE_RE.match(published):
            continue
        known = found.get(match["lmi"])
        if known is None or published < known["date"]:
            found[match["lmi"]] = {"djl": match["djl"], "date": published}
    return found


def reconcile_djl(doc: dict, discovered: dict[str, dict[str, str]], resolve) -> tuple[list[str], list[str]]:
    """Add LMI releases that the data does not have, and recommend the newest.

    An LMI date that is already in the data is never overwritten: it was checked by a person, so a
    difference is reported and left alone.
    """
    entry = doc["frameworks"]["djl-inference"]
    lmi_releases = entry.setdefault("lmi_releases", {})
    releases = entry.setdefault("releases", {})
    changes: list[str] = []
    review: list[str] = []
    for lmi, info in sorted(discovered.items(), key=lambda item: _vkey(item[0])):
        if lmi in lmi_releases:
            if lmi_releases[lmi] != info["date"]:
                review.append(f"LMI {lmi}: the data has {lmi_releases[lmi]} and the DLC releases say {info['date']}. Not changed.")
            continue
        lmi_releases[lmi] = info["date"]
        changes.append(f"added LMI {lmi} (released {info['date']}, DJL Serving {info['djl']})")
        if info["djl"] not in releases:
            released = resolve(info["djl"])
            if released:
                releases[info["djl"]] = released
                changes.append(f"added DJL Serving {info['djl']} (released {released})")
            else:
                review.append(f"DJL Serving {info['djl']} has no release date. Date it by hand.")
    if lmi_releases:
        newest = max(lmi_releases, key=_vkey)
        djl = discovered.get(newest, {}).get("djl")
        if djl and djl in releases:
            target = f"{djl}-lmi{newest}"
            if (entry.get("latest_supported_lmi"), entry.get("latest_supported_version")) != (target, djl):
                changes.append(f"djl-inference: recommended {entry.get('latest_supported_lmi')} -> {target}")
                entry["latest_supported_lmi"], entry["latest_supported_version"] = target, djl
    return changes, review


def fetch_dlc_releases() -> list[dict]:
    """The newest 500 releases of the Deep Learning Containers repository."""
    out: list[dict] = []
    for page in range(1, 6):
        data = _get(f"https://api.github.com/repos/{DLC_REPO}/releases?per_page=100&page={page}")
        if not data:
            break
        out += [{k: r.get(k) for k in ("tag_name", "published_at", "prerelease", "draft")} for r in data]
    return out


def build_report(changes: list[str], review: list[str], unresolved: list[str]) -> str:
    """The text for a pull request description."""
    lines = ["Automated refresh of the bundled data.", ""]
    if changes:
        lines += ["## What changed", *[f"- {c}" for c in changes], ""]
    else:
        lines += ["No data changed except the verification dates.", ""]
    if review:
        lines += ["## Needs a person", *[f"- {r}" for r in review], ""]
    if unresolved:
        lines += ["## Could not be checked", *[f"- {u}" for u in unresolved], ""]
    lines += [
        "## Before you merge",
        "- The tests passed on this branch. Read the data diff, because it decides security verdicts.",
        "- Nothing here merges itself. See docs/metadata-refresh.md for what to check.",
    ]
    return "\n".join(lines) + "\n"


# Per-repo cache so we fetch each release list at most once per run.
_RELEASE_CACHE: dict[str, dict[str, str]] = {}


def _release_map(repo: str) -> dict[str, str]:
    """version (no leading 'v') -> YYYY-MM-DD for all published releases."""
    if repo in _RELEASE_CACHE:
        return _RELEASE_CACHE[repo]
    out: dict[str, str] = {}
    for page in range(1, 6):  # up to 500 newest releases
        data = _get(f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}")
        if not data:
            break
        for rel in data:
            if rel.get("prerelease") or rel.get("draft"):
                continue
            out[rel["tag_name"].lstrip("v")] = rel["published_at"][:10]
    _RELEASE_CACHE[repo] = out
    return out


def _tag_date(repo: str, tag: str) -> str | None:
    try:
        commit = _get(f"https://api.github.com/repos/{repo}/commits/{tag}")
    except RateLimited:
        raise
    except Exception:
        return None
    return commit["commit"]["committer"]["date"][:10]


def resolve_date(framework: str, version: str) -> str | None:
    src = FRAMEWORK_SOURCES.get(framework)
    if not src:
        return None
    releases = _release_map(src["repo"])
    if version in releases:
        return releases[version]
    # Fall back to the tag's commit date (versions tagged but not "released").
    return _tag_date(src["repo"], f"{src['tag_prefix']}{version}")


def refresh_release_dates(doc: dict) -> tuple[list[str], list[str]]:
    """Re-verify every listed release date against its upstream project. Returns changes and misses."""
    changes: list[str] = []
    unresolved: list[str] = []
    hand_dated = set(doc.get("hand_dated_releases", []))
    for framework, entry in doc.get("frameworks", {}).items():
        if framework not in FRAMEWORK_SOURCES:
            if entry.get("releases"):
                print(f"! no source configured for '{framework}', skipping", file=sys.stderr)
            continue
        for version in list(entry.get("releases", {})):
            new_date = resolve_date(framework, version)
            if new_date is None:
                if f"{framework}:{version}" not in hand_dated:
                    unresolved.append(f"{framework}:{version}")
                continue
            old_date = entry["releases"][version]
            if new_date != old_date:
                changes.append(f"{framework}:{version} {old_date} -> {new_date}")
                entry["releases"][version] = new_date
    return changes, unresolved


def check_age(max_age_days: int) -> int:
    """Exit 1 when the bundled data is older than the given number of days. Offline."""
    snapshot = datetime.fromisoformat(json.loads(DATA_PATH.read_text(encoding="utf-8"))["snapshot_date"]).date()
    age = (datetime.now(timezone.utc).date() - snapshot).days
    if age > max_age_days:
        print(f"The bundled data is {age} days old (snapshot {snapshot}); the limit is {max_age_days}. Run the refresh.")
        return 1
    print(f"The bundled data is {age} days old (snapshot {snapshot}), within the {max_age_days}-day limit.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report drift, write nothing")
    parser.add_argument(
        "--published-only",
        action="store_true",
        help="refresh only the registry and EOL tables; skip the GitHub release dates",
    )
    parser.add_argument("--report-file", type=Path, help="also write a pull request description to this file")
    parser.add_argument(
        "--max-age-days",
        type=int,
        metavar="N",
        help="make no network calls; exit 1 if snapshot_date is more than N days old (a freshness gate)",
    )
    args = parser.parse_args(argv)

    if args.max_age_days is not None:
        return check_age(args.max_age_days)

    doc = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    changes: list[str] = []
    review: list[str] = []
    unresolved: list[str] = []
    today = datetime.now(timezone.utc).date().isoformat()

    # Fetch and validate every page first: a page that changed shape aborts the run
    # before anything is written.
    try:
        changes += apply_published(
            doc,
            extract_registry(_get_text(REGION_AVAILABILITY_URL)),
            extract_published_support(_get_text(SUPPORT_POLICY_URL)),
        )
        catalog_page = _get_text(AVAILABLE_IMAGES_URL)
        catalog = extract_catalog(catalog_page)
        catalog_tags = extract_catalog_tags(catalog_page)
    except (ValueError, urllib.error.URLError) as exc:
        print(f"error: could not refresh from the published pages: {exc}", file=sys.stderr)
        return 3
    review += compare_catalog(doc, sorted(catalog))
    recommended, behind = update_recommendations(doc, catalog, today)
    changes += recommended
    review += behind

    if not args.published_only:
        try:
            found, found_review = reconcile_djl(
                doc, discover_lmi(fetch_dlc_releases()), lambda version: resolve_date("djl-inference", version)
            )
            dates, unresolved = refresh_release_dates(doc)
        except RateLimited as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except urllib.error.URLError as exc:
            print(f"error: could not reach GitHub: {exc}", file=sys.stderr)
            return 3
        changes += found + dates
        review += found_review
    images, images_review = update_recommended_images(doc, catalog_tags)
    changes += images
    review += images_review

    # snapshot_date says when the release dates were last verified, and the
    # staleness guard reads it. A published-only run has not verified them, so it
    # leaves snapshot_date alone and stamps the published tables separately. Whether
    # the data is too old is a separate question: see --max-age-days.
    for line in changes:
        print("change:", line)
    for line in review:
        print("NEEDS A PERSON:", line)
    for line in unresolved:
        print("UNRESOLVED (verify manually):", line, file=sys.stderr)
    if args.report_file and not args.check:
        args.report_file.write_text(build_report(changes, review, unresolved), encoding="utf-8")
    if args.check:
        if changes:
            print("\n--check: the data differs from its sources (run without --check to update).")
            return 1
        print("--check: the data matches its sources.")
        return 0
    doc["published_tables_date"] = today
    if not args.published_only:
        doc["snapshot_date"] = today
    DATA_PATH.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nWrote {DATA_PATH} (snapshot_date={doc['snapshot_date']}, published_tables_date={today}).")
    if unresolved:
        print("Some versions were unresolved. Verify them by hand before relying on the data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
