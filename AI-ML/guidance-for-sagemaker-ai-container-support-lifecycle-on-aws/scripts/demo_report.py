#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build a sample End of Patch (EOP) report from synthetic data, with no AWS account.

Run it to see what the Guidance produces before you deploy anything. It reads a list
of container images (``examples/sample-fleet.json`` by default), judges each one with
the same code the collector runs, and writes the inventory report, the alert email text,
and the raw records. Nothing is sent anywhere: no network calls, no credentials, no AWS API.

Usage, from the repository root:
    make demo
    PYTHONPATH=. python3 scripts/demo_report.py --fleet my-images.json --output-dir out

The report is dated by the fleet file's ``as_of`` field, or by the bundled data's snapshot date when
the file has none, so the result is the same every time you run it, even after the data is
refreshed. ``--as-of today`` uses the current date instead. Bundled data older than
``--max-age-days`` at the report date is treated as stale, and every image is then reported as
unknown, which is how the collector behaves.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, time, timezone
from pathlib import Path

try:
    from src.collector.alerts import ALERT_BANDS, format_alert
    from src.collector.discovery import ImageSource
    from src.collector.inventory import render_csv, render_html
    from src.collector.records import build_record
    from src.eol.classifier import DEFAULT_RUNWAY_DAYS
    from src.eol.metadata import load_metadata
except ModuleNotFoundError:  # pragma: no cover - only when run from the wrong place
    sys.exit("Run this from the repository root: make demo")

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FLEET = ROOT / "examples" / "sample-fleet.json"
DEFAULT_OUTPUT = Path("demo-output")
DEFAULT_MAX_AGE_DAYS = 30
MAX_IMAGES = 500

SOURCE_TYPES = {"endpoint", "endpoint-shadow", "inference-component", "cluster"}
FOUND_VIA = {"both", "model", "deployed-image"}
_ALLOWED_KEYS = {"account", "region", "source_type", "source_name", "image_uri", "model_name", "found_via", "detail"}
_REQUIRED_KEYS = {"account", "region", "source_type", "source_name", "image_uri"}
_ACCOUNT = re.compile(r"^\d{12}$")
_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,511}$")
_DETAIL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 :._-]{0,127}$")

BANNER = "Sample report built from synthetic data. No AWS account was scanned and no resource exists."
BANDS = ("PAST_EOL", "RUNWAY", "SUPPORTED", "UNKNOWN")


class InvalidInput(Exception):
    """The fleet file or an option is not usable. The message says what to fix."""


def load_fleet(path: Path) -> tuple[list[dict], str | None]:
    """Read and validate the fleet file. Returns the images and the report date it sets, if any.

    Rejects anything unexpected rather than guessing.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InvalidInput(f"fleet file not found: {path}") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidInput(f"cannot read {path} as JSON: {exc}") from None
    images = raw.get("images") if isinstance(raw, dict) else None
    as_of = raw.get("as_of") if isinstance(raw, dict) else None
    if not isinstance(images, list) or not images:
        raise InvalidInput(f'{path} must be an object with a non-empty "images" list')
    if len(images) > MAX_IMAGES:
        raise InvalidInput(f"{path} lists {len(images)} images; the limit is {MAX_IMAGES}")
    problems: list[str] = []
    for index, item in enumerate(images):
        problems += [f"images[{index}]: {message}" for message in _problems(item)]
    if as_of is not None:
        try:
            date.fromisoformat(as_of)
        except (TypeError, ValueError):
            problems.append(f"as_of must be a date as YYYY-MM-DD, not {as_of!r}")
    if problems:
        raise InvalidInput("invalid fleet file:\n  " + "\n  ".join(problems[:10]))
    return images, as_of


def _problems(item: object) -> list[str]:
    if not isinstance(item, dict):
        return ["must be an object"]
    found = [f"unknown key {key!r}" for key in sorted(set(item) - _ALLOWED_KEYS)]
    found += [f"missing {key!r}" for key in sorted(_REQUIRED_KEYS - set(item))]
    checks = (
        ("account", _ACCOUNT, "must be a 12-digit account ID"),
        ("region", _REGION, "must be a Region code such as us-east-1"),
        ("source_name", _NAME, "may use letters, digits, '.', '_' and '-' only"),
        ("model_name", _NAME, "may use letters, digits, '.', '_' and '-' only"),
        ("image_uri", _IMAGE, "may use letters, digits and . _ / : @ - only"),
        ("detail", _DETAIL, "may use letters, digits, spaces and : . _ - only"),
    )
    for key, pattern, message in checks:
        value = item.get(key)
        if key not in item or (value is None and _may_be_null(item, key)):
            continue
        if not (isinstance(value, str) and pattern.match(value)):
            found.append(f"{key} {message}")
    if item.get("source_type") not in SOURCE_TYPES and "source_type" in item:
        found.append(f"source_type must be one of {sorted(SOURCE_TYPES)}")
    if item.get("found_via") not in FOUND_VIA | {None}:
        found.append(f"found_via must be one of {sorted(FOUND_VIA)}")
    return found


def _may_be_null(item: dict, key: str) -> bool:
    """A model name is optional. An image may be null only for a component that reports none."""
    return key in ("model_name", "detail") or (key == "image_uri" and item.get("source_type") == "inference-component")


def parse_as_of(value: str | None, snapshot: date) -> date:
    """The date to judge as of: the option, else the fleet file's date, else the data's snapshot date."""
    if value is None:
        return snapshot
    if value == "today":
        return datetime.now(timezone.utc).date()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise InvalidInput(f"--as-of must be YYYY-MM-DD or 'today', not {value!r}") from None


def build_records(fleet: list[dict], *, as_of: date, metadata, runway_days: int, max_age_days: int) -> list[dict]:
    records = []
    for item in fleet:
        source = ImageSource(
            item["image_uri"],
            item["source_type"],
            item["source_name"],
            item.get("model_name"),
            item.get("found_via"),
            item.get("detail"),
        )
        records.append(
            build_record(
                source,
                now=as_of,
                metadata=metadata,
                target_region=item["region"],
                target_account=item["account"],
                runway_days=runway_days,
                metadata_max_age_days=max_age_days,
            )
        )
    return records


def _fit(text: str, width: int) -> str:
    """Cut text to a column width, marking the cut so it is not mistaken for the full value."""
    return text if len(text) <= width else text[: width - 1] + "\u2026"


def _short(image_uri: str) -> str:
    """The repository and tag, without the registry host, so a row fits on one line."""
    return image_uri.split("/", 1)[-1]


def summarize(records: list[dict], *, as_of: date, snapshot: date) -> str:
    counts = Counter(r["band"] for r in records)
    lines = [
        "SageMaker AI container EOP: sample report (synthetic data)",
        f"As of {as_of}  |  bundled data snapshot {snapshot}  |  {len(records)} images",
        "",
    ]
    lines += [f"  {band:<10}{counts.get(band, 0):>3}" for band in BANDS]
    action = sorted(
        (r for r in records if r["band"] in ALERT_BANDS), key=lambda r: (r["band"] != "PAST_EOL", r["days_to_eol"])
    )
    lines += ["", "Needs action, most overdue first (full image tags are in inventory.html)",
              f"  {'BAND':<9}{'DAYS':>6}  {'EOP DATE':<11}{'SOURCE':<40}{'IMAGE':<44}RECOMMENDED"]
    for r in action:
        source = f"{r['source_type']} {r['source_name']}"
        lines.append(
            f"  {r['band']:<9}{r['days_to_eol']:>6}  {r['eol_date']:<11}{_fit(source, 39):<40}"
            f"{_fit(_short(r['image_uri']), 43):<44}{r['recommended_target'] or '-'}"
        )
    reasons = Counter(r["reason"] for r in records if r["band"] == "UNKNOWN")
    if reasons:
        lines += ["", "Not judged, and why"]
        lines += [f"  {reason:<26}{count:>3}" for reason, count in sorted(reasons.items())]
    return "\n".join(lines)


def write_outputs(records: list[dict], output_dir: Path, *, as_of: date) -> list[Path]:
    run_time = datetime.combine(as_of, time(), tzinfo=timezone.utc)
    output_dir.mkdir(parents=True, exist_ok=True)
    transitions = [r for r in records if r["band"] in ALERT_BANDS]
    subject, body = format_alert(transitions, run_time, records, "inventory.csv (in this folder)")
    files = {
        "inventory.html": render_html(records, run_time, notice=BANNER),
        "inventory.csv": render_csv(records),
        "alert.txt": f"Subject: {subject}\n\n{BANNER}\n\n{body}\n",
        "records.json": json.dumps(records, indent=2, sort_keys=True, default=str) + "\n",
    }
    written = []
    for name, content in files.items():
        path = output_dir / name
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fleet", type=Path, default=DEFAULT_FLEET, help="JSON file listing the images to judge")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="where to write the report files")
    parser.add_argument("--as-of", help="report date as YYYY-MM-DD, or 'today' (default: the fleet file's as_of date)")
    parser.add_argument("--runway-days", type=int, default=DEFAULT_RUNWAY_DAYS, help="the AlertLeadDays setting")
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS, help="the MetadataMaxAgeDays setting")
    args = parser.parse_args(argv)
    try:
        metadata = load_metadata()
        fleet, fleet_date = load_fleet(args.fleet)
        as_of = parse_as_of(args.as_of or fleet_date, metadata.snapshot_date)
        if args.runway_days < 0 or args.max_age_days < 0:
            raise InvalidInput("--runway-days and --max-age-days must not be negative")
    except InvalidInput as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    age = (as_of - metadata.snapshot_date).days
    if age > args.max_age_days:
        print(
            f"warning: the bundled data is {age} days old at {as_of}, past the {args.max_age_days}-day limit, "
            "so every image is reported as unknown (stale-metadata). Refresh the data: docs/metadata-refresh.md\n",
            file=sys.stderr,
        )
    records = build_records(
        fleet, as_of=as_of, metadata=metadata, runway_days=args.runway_days, max_age_days=args.max_age_days
    )
    written = write_outputs(records, args.output_dir, as_of=as_of)
    print(summarize(records, as_of=as_of, snapshot=metadata.snapshot_date))
    print("\nWrote:")
    print("\n".join(f"  {path}" for path in written))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
