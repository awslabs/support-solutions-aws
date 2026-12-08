# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Keep the End of Life (EOL) data current without redeploying the stack.

The data file ships inside the package, and its snapshot date ages. When you turn on
``EnableDataRefresh``, a scheduled function copies a newer data file into a private S3 bucket, and the
collector reads it from there. Three rules keep that safe:

* The data decides every verdict, so a downloaded file is checked before anyone uses it, both when the
  refresh function stores it and again when the collector reads it.
* The refresh copies the file as published. It never changes ``snapshot_date``, so data that the source
  stops updating still ages and the staleness guard still turns verdicts into ``UNKNOWN``.
* Any problem falls back to the data bundled in the package, never to a guess.

The download accepts one host over HTTPS, refuses redirects, and caps the size.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any, Callable

try:  # pragma: no cover - exercised via one of the two import paths
    from eol.metadata import Metadata, load_metadata, load_raw, metadata_from_dict
except ImportError:  # pragma: no cover
    from src.eol.metadata import Metadata, load_metadata, load_raw, metadata_from_dict

logger = logging.getLogger(__name__)

DATA_KEY = "data/dlc_available_images.json"
ALLOWED_HOSTS = frozenset({"raw.githubusercontent.com"})
MAX_BYTES = 2_000_000
# How far a refreshed file may move a date that the bundled data already holds. AWS has extended a published End of
# Life date by as much as 152 days, so a later date within this window is accepted. A larger move needs a new release
# of the Guidance, which a person reviews.
MAX_EOL_EXTENSION_DAYS = 180
MAX_RELEASE_SHIFT_DAYS = 30
# The longest gap between GA and End of Life that a refreshed file may state (the longest published is about 3 years).
MAX_SUPPORT_WINDOW_DAYS = 1500
MIN_REGISTRY_REGIONS = 20
_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")
_ACCOUNT_RE = re.compile(r"^\d{12}$")


class DataRejected(ValueError):
    """The downloaded data failed a check. Nothing is stored or used."""


def _day(value: Any, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise DataRejected(f"{what} is not an ISO date: {value!r}") from exc


def validate(raw: Any, bundled_raw: dict[str, Any], today: date) -> Metadata:
    """Check a data file against the bundled one and return it as :class:`Metadata`.

    The checks stop a corrupt or tampered file from changing verdicts: the file must have the shape
    the code reads, must be no older than the bundled data and not dated in the future, must keep every
    framework, and may add registry Regions but never change the account of one the bundled data lists.
    A date that the bundled data already holds may move earlier by any amount, which only makes a verdict stricter.
    It may move later by only a bounded number of days, because a later date turns a past-EOL container into a
    supported one.
    """
    if not isinstance(raw, dict):
        raise DataRejected("the data is not a JSON object")
    if raw.get("schema_version") != bundled_raw.get("schema_version"):
        raise DataRejected(f"unsupported schema_version {raw.get('schema_version')!r}")
    snapshot = _day(raw.get("snapshot_date"), "snapshot_date")
    if snapshot > today + timedelta(days=1):
        raise DataRejected(f"snapshot_date {snapshot} is in the future")
    if snapshot < _day(bundled_raw["snapshot_date"], "bundled snapshot_date"):
        raise DataRejected(f"snapshot_date {snapshot} is older than the bundled data")

    registry = raw.get("dlc_registry")
    if not isinstance(registry, dict) or len(registry) < MIN_REGISTRY_REGIONS:
        raise DataRejected("dlc_registry is missing or too short")
    for region, account in registry.items():
        if not (_REGION_RE.match(str(region)) and _ACCOUNT_RE.match(str(account))):
            raise DataRejected(f"dlc_registry has a malformed entry: {region!r}")
    for region, account in bundled_raw.get("dlc_registry", {}).items():
        if registry.get(region) != account:
            raise DataRejected(f"dlc_registry changes or drops {region}; upgrade the Guidance instead")

    frameworks = raw.get("frameworks")
    if not isinstance(frameworks, dict):
        raise DataRejected("frameworks is missing")
    for name in bundled_raw.get("frameworks", {}):
        if not isinstance(frameworks.get(name), dict):
            raise DataRejected(f"framework {name} is missing")
    bundled_frameworks = bundled_raw.get("frameworks", {})
    for name, entry in frameworks.items():
        known = bundled_frameworks.get(name) or {}
        for key in ("releases", "lmi_releases"):
            for version, released in (entry.get(key) or {}).items():
                released_on = _day(released, f"{name} {key} {version}")
                if released_on > today + timedelta(days=1):
                    raise DataRejected(f"{name} {key} {version}: release date {released_on} is in the future")
                before = (known.get(key) or {}).get(version)
                if before and released_on > _day(before, f"bundled {name} {key} {version}") + timedelta(days=MAX_RELEASE_SHIFT_DAYS):
                    raise DataRejected(f"{name} {key} {version}: release date moves more than {MAX_RELEASE_SHIFT_DAYS} days later")
        months = entry.get("support_months")
        before_months = known.get("support_months")
        if months is not None and not (isinstance(months, int) and not isinstance(months, bool) and 1 <= months <= 60):
            raise DataRejected(f"{name}: support_months must be a whole number from 1 to 60")
        if before_months is not None and (months is None or months > before_months):
            raise DataRejected(f"{name}: support_months drops or grows; a longer window needs a new release of the Guidance")
        for minor, row in (entry.get("published_support") or {}).items():
            ga, eol = _day(row.get("ga"), f"{name} {minor} ga"), _day(row.get("eol"), f"{name} {minor} eol")
            if eol < ga:
                raise DataRejected(f"{name} {minor}: EOL is before GA")
            if (eol - ga).days > MAX_SUPPORT_WINDOW_DAYS:
                raise DataRejected(f"{name} {minor}: support window is longer than {MAX_SUPPORT_WINDOW_DAYS} days")
            before = (known.get("published_support") or {}).get(minor)
            if before and eol > _day(before.get("eol"), f"bundled {name} {minor} eol") + timedelta(days=MAX_EOL_EXTENSION_DAYS):
                raise DataRejected(f"{name} {minor}: EOL date moves more than {MAX_EOL_EXTENSION_DAYS} days later")
        tags = entry.get("recommended_tags") or []
        if not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
            raise DataRejected(f"{name}: recommended_tags is malformed")
    caveats = raw.get("caveats") or []
    if not isinstance(caveats, list):
        raise DataRejected("caveats is malformed")
    for caveat in caveats:
        ok = isinstance(caveat, dict) and all(
            isinstance(caveat.get(k), str) and caveat.get(k) for k in ("framework", "tag_contains", "message")
        )
        if not (ok and isinstance(caveat.get("versions"), list) and all(isinstance(v, str) for v in caveat["versions"])):
            raise DataRejected("caveats has a malformed entry")
    return metadata_from_dict(raw)


def parse_and_validate(body: bytes, today: date, bundled_raw: dict[str, Any] | None = None) -> tuple[dict[str, Any], Metadata]:
    """Parse and validate the bytes of a data file."""
    if len(body) > MAX_BYTES:
        raise DataRejected("the data is larger than the size limit")
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataRejected(f"the data is not valid JSON: {exc}") from exc
    return raw, validate(raw, bundled_raw if bundled_raw is not None else load_raw(), today)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        raise urllib.error.HTTPError(req.full_url, code, "redirects are not followed", headers, fp)


def fetch(url: str) -> bytes:
    """Download the data file. Only HTTPS on an allowed host, no redirects, size capped."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
        raise DataRejected(f"refusing to fetch {url}: only https on {sorted(ALLOWED_HOSTS)} is allowed")
    request = urllib.request.Request(url, headers={"User-Agent": "eol-data-refresh"})
    opener = urllib.request.build_opener(_NoRedirect)
    # Justification for the B310 suppression below: the scheme and host are checked above, so the
    # non-HTTP(S) schemes that B310 guards against cannot reach this call.
    with opener.open(request, timeout=20) as response:  # nosec B310
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise DataRejected("the data is larger than the size limit")
    return body


def refresh(
    url: str,
    bucket: str,
    s3: Any,
    today: date,
    *,
    fetcher: Callable[[str], bytes] = fetch,
) -> dict[str, Any]:
    """Download the data, validate it, and store it when it differs from what is stored.

    Raises :class:`DataRejected` (or a network error) and stores nothing when a check fails, so the
    function's failure alarm fires and the previous data stays in use.
    """
    body = fetcher(url)
    raw, metadata = parse_and_validate(body, today)
    try:
        stored = s3.get_object(Bucket=bucket, Key=DATA_KEY)["Body"].read(MAX_BYTES + 1)
    except s3.exceptions.NoSuchKey:
        stored = None
    if stored is not None:
        try:
            _, current = parse_and_validate(stored, today)
        except DataRejected:
            current = None  # the stored copy is bad; replace it
        if current is not None and metadata.snapshot_date < current.snapshot_date:
            raise DataRejected(
                f"snapshot_date {metadata.snapshot_date} is older than the stored {current.snapshot_date}"
            )
        if stored == body:
            return {"status": "unchanged", "snapshot_date": raw["snapshot_date"]}
    s3.put_object(Bucket=bucket, Key=DATA_KEY, Body=body, ContentType="application/json")
    return {"status": "updated", "snapshot_date": raw["snapshot_date"]}


def load_current_metadata(bucket: str | None, s3: Any | None = None, today: date | None = None) -> Metadata:
    """The newest valid data: the refreshed copy when it is newer than the bundled one, else the bundled one.

    With no bucket this is the bundled data. A refreshed copy that is missing, unreadable, or fails a
    check is logged and ignored.
    """
    bundled = load_metadata()
    if not bucket:
        return bundled
    today = today or date.today()
    if s3 is None:
        import boto3  # imported here so the offline tools need no AWS SDK

        s3 = boto3.client("s3")
    try:
        body = s3.get_object(Bucket=bucket, Key=DATA_KEY)["Body"].read(MAX_BYTES + 1)
        _, candidate = parse_and_validate(body, today)
    except s3.exceptions.NoSuchKey:
        logger.info("no refreshed data stored yet; using the bundled data")
        return bundled
    except Exception as exc:  # noqa: BLE001 - any failure falls back to the bundled data
        logger.warning("refreshed data not used, falling back to the bundled data: %s", exc)
        return bundled
    if candidate.snapshot_date > bundled.snapshot_date:
        logger.info("using refreshed data, snapshot %s", candidate.snapshot_date)
        return candidate
    return bundled
