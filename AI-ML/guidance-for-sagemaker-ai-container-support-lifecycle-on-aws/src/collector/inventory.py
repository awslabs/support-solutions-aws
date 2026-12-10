# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Render the End of Patch (EOP) inventory as a static HTML report and a CSV file.

``render_html`` is pure (no I/O) and fully testable. ``write_report`` uploads
the report to a private S3 bucket provisioned by the stack — Block Public Access
on, bucket-owner-enforced (no ACLs), encrypted, no website hosting. The report
is NOT served anywhere by this Guidance. Serving it to any audience (static
website, CloudFront, a shared link) would make restricted operational data
fetchable and must go through an authentication gate first.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from html import escape
from typing import Any

_BAND_ORDER = {"PAST_EOL": 0, "RUNWAY": 1, "UNKNOWN": 2, "SUPPORTED": 3}
_BAND_COLOR = {
    "PAST_EOL": "#d13212",
    "RUNWAY": "#f0a500",
    "SUPPORTED": "#2e7d32",
    "UNKNOWN": "#6c757d",
}
_COLUMNS = [
    ("band", "Band"),
    ("image_uri", "Image"),
    ("target_account", "Account"),
    ("target_region", "Region"),
    ("source_type", "Source type"),
    ("source_name", "Source"),
    ("found_via", "Found via"),
    ("days_to_eol", "Days to EOP"),
    ("eol_date", "EOP date"),
    ("eol_source", "EOP date source"),
    ("reason", "Why unknown"),
    ("caveat", "Note"),
    ("recommended_target", "Recommended"),
    ("recommended_image", "Recommended image"),
]


# What each band means and what to do about it. Shown in the report so a reader who has never
# seen the Guidance can tell the bands apart.
_BAND_HELP = [
    (
        "PAST_EOL",
        "The End of Patch (EOP) date has passed. The image still runs, but AWS no longer patches it.",
        "Move to the recommended image first.",
    ),
    (
        "RUNWAY",
        "EOP is coming. It falls within the alert lead time (the AlertLeadDays setting, 90 days by "
        "default). The image still receives patches.",
        "Schedule the upgrade before the EOP date.",
    ),
    (
        "SUPPORTED",
        "EOP is further away than the alert lead time.",
        "No action needed.",
    ),
    (
        "UNKNOWN",
        "The Guidance cannot give a verdict, so it never reports the image as supported. "
        'The "Why unknown" column gives the reason.',
        "Check the image yourself, using the resources below.",
    ),
]

# Why an image is UNKNOWN, and what to do. Only the reasons that appear in a report are shown.
_REASON_HELP = {
    "not-aws-dlc": (
        "The image is not from the AWS Deep Learning Containers registry for its Region. Examples are "
        "your own images, AWS Marketplace models, and the SageMaker AI XGBoost, scikit-learn, and "
        "built-in algorithm containers.",
        "Check the prebuilt SageMaker image support policy for AWS images, or the owner of your own image.",
    ),
    "registry-unverified": (
        "The Region is not in the registry list that ships with the Guidance.",
        "Update the End of Patch data (see the README) so the Region is listed.",
    ),
    "neuron-unverified": (
        "AWS Neuron images follow a different support path.",
        "Check the AWS Neuron documentation for the support dates.",
    ),
    "framework-not-tracked": (
        "The Guidance does not track this framework. Hugging Face Text Generation Inference and "
        "Text Embeddings Inference images are examples. They have a 30-day patch window.",
        "Check the prebuilt SageMaker image support policy.",
    ),
    "version-not-in-snapshot": (
        "The Guidance tracks the framework, but the data has no date for this version.",
        "Check the support policy table for the date, and refresh the End of Patch data.",
    ),
    "stale-metadata": (
        "The End of Patch data is older than the MetadataMaxAgeDays setting, so the dates may be out of date.",
        "Turn on EnableDataRefresh, or redeploy the stack with the current data.",
    ),
    "unparsed-image": (
        "The image URI is not an Amazon Elastic Container Registry (Amazon ECR) URI.",
        "Check which image the endpoint runs.",
    ),
    "no-image-found": (
        "An inference component reports no image yet, for example because it is still being created.",
        "Check the component status. The next run picks up the image.",
    ),
}

# Where to find EOP dates and how to move to a newer image. Every link is an AWS page.
_RESOURCES = [
    (
        "Prebuilt SageMaker image support policy",
        "https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html",
        "The patch windows, and the dates for the XGBoost, scikit-learn, and Hugging Face containers.",
    ),
    (
        "Deep Learning Containers framework support policy",
        "https://aws.github.io/deep-learning-containers/reference/support_policy/",
        "GA and end of patch dates for each framework version.",
    ),
    (
        "Available Deep Learning Containers images",
        "https://aws.github.io/deep-learning-containers/reference/available_images/",
        "The image tags to move to. Prefer tags that end in -sagemaker.",
    ),
    (
        "SageMaker AI Docker registry paths",
        "https://docs.aws.amazon.com/sagemaker/latest/dg-ecr-paths/sagemaker-algo-docker-registry-paths.html",
        "The registry account for each Region.",
    ),
    (
        "UpdateEndpoint API reference",
        "https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_UpdateEndpoint.html",
        "How to point an endpoint at a new endpoint configuration.",
    ),
    (
        "Deployment guardrails",
        "https://docs.aws.amazon.com/sagemaker/latest/dg/deployment-guardrails.html",
        "Blue/green, canary, and rolling updates with automatic rollback.",
    ),
]


def _legend_html() -> str:
    """The band legend: what each band means and what to do."""
    rows = "".join(
        f'<tr><td style="font-weight:bold;color:{_BAND_COLOR[band]}">{band}</td>'
        f"<td>{escape(meaning)}</td><td>{escape(action)}</td></tr>"
        for band, meaning, action in _BAND_HELP
    )
    return (
        "<h2>What the bands mean</h2>"
        "<table><thead><tr><th>Band</th><th>Meaning</th><th>What to do</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


# Where each EOP date comes from, keyed by the eol_source value on a record.
_DATE_SOURCE_HELP = {
    "published-eol": (
        "The end of patch date listed in the Deep Learning Containers support policy.",
        "https://aws.github.io/deep-learning-containers/reference/support_policy/",
        "Support policy",
    ),
    "release+365": (
        "An estimate for a version the support policy does not list: the release date plus 365 days.",
        "https://aws.github.io/deep-learning-containers/reference/support_policy/",
        "Support policy",
    ),
}
_RELEASE_MONTHS_HELP = (
    "DJL-LMI images: six calendar months after the first release of the image. The team that maintains "
    "DJL-LMI sets this window, and a rebuild of the same release does not restart it.",
    "https://github.com/aws/deep-learning-containers/releases",
    "Deep Learning Containers releases",
)
def _date_sources_html(records: list[dict[str, Any]]) -> str:
    """Explain each EOP date source that appears in this report."""
    present = sorted({r["eol_source"] for r in records if r.get("eol_source")})
    if not present:
        return ""
    rows = []
    for source in present:
        meaning, url, label = _DATE_SOURCE_HELP.get(source, _RELEASE_MONTHS_HELP)
        rows.append(
            f"<tr><td><code>{escape(source)}</code></td><td>{escape(meaning)}</td>"
            f'<td><a href="{escape(url)}" rel="noopener noreferrer">{escape(label)}</a></td></tr>'
        )
    return (
        "<h2>Where an EOP date comes from</h2>"
        "<table><thead><tr><th>EOP date source</th><th>Meaning</th><th>Reference</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
def _reasons_html(records: list[dict[str, Any]]) -> str:
    """Explain each reason that appears in this report, so UNKNOWN is never a dead end."""
    present = sorted({r["reason"] for r in records if r.get("reason")})
    if not present:
        return ""
    rows = []
    for reason in present:
        meaning, action = _REASON_HELP.get(reason, ("No description is available for this reason.", ""))
        rows.append(
            f"<tr><td><code>{escape(reason)}</code></td><td>{escape(meaning)}</td><td>{escape(action)}</td></tr>"
        )
    return (
        '<h2>Why an image is unknown</h2>'
        "<table><thead><tr><th>Reason</th><th>Meaning</th><th>What to do</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _resources_html() -> str:
    """Links to find EOP dates and to upgrade an image."""
    items = "".join(
        f'<li><a href="{escape(url)}" rel="noopener noreferrer">{escape(title)}</a>: {escape(note)}</li>'
        for title, url, note in _RESOURCES
    )
    return (
        "<h2>Find EOP dates and upgrade an image</h2>"
        "<p>To upgrade, test the recommended image in a non-production endpoint, then update the "
        "endpoint with a deployment guardrail so SageMaker AI can roll back.</p>"
        f"<ul>{items}</ul>"
    )


def render_html(records: list[dict[str, Any]], run_time: datetime, *, notice: str | None = None) -> str:
    """Render a self-contained HTML inventory report (no external assets).

    ``notice`` is an optional banner shown under the title, used to mark sample data.
    """
    counts = {band: 0 for band in _BAND_ORDER}
    for record in records:
        band = record.get("band", "UNKNOWN")
        counts[band] = counts.get(band, 0) + 1

    ordered = sorted(
        records,
        key=lambda r: (_BAND_ORDER.get(r.get("band", "UNKNOWN"), 9), r.get("days_to_eol") or 0),
    )

    summary = " | ".join(
        f'<span style="color:{_BAND_COLOR.get(b, "#000")}">{b}: {counts.get(b, 0)}</span>'
        for b in ("PAST_EOL", "RUNWAY", "SUPPORTED", "UNKNOWN")
    )

    header = "".join(f"<th>{escape(label)}</th>" for _, label in _COLUMNS)
    banner = (
        f'<p style="background:#fff4ce;border:1px solid #e0c060;padding:8px 10px">{escape(notice)}</p>'
        if notice
        else ""
    )
    rows = []
    for record in ordered:
        band = record.get("band", "UNKNOWN")
        cells = []
        for field, _ in _COLUMNS:
            value = record.get(field)
            text = "" if value is None else str(value)
            if field == "reason" and value and record.get("detail"):
                text = f"{text} ({record['detail']})"
            if field == "band":
                cells.append(
                    f'<td style="font-weight:bold;color:{_BAND_COLOR.get(band, "#000")}">'
                    f"{escape(text)}</td>"
                )
            else:
                cells.append(f"<td>{escape(text)}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")

    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>SageMaker AI Container Support Lifecycle inventory</title>"
        "<style>body{font-family:system-ui,Arial,sans-serif;margin:2rem}"
        "table{border-collapse:collapse;width:100%}"
        "th,td{border:1px solid #ddd;padding:6px 8px;font-size:13px;text-align:left}"
        "th{background:#f4f4f4}tr:nth-child(even){background:#fafafa}</style></head><body>"
        "<h1>SageMaker AI Container Support Lifecycle inventory</h1>"
        f"{banner}"
        f"<p>Generated {escape(run_time.isoformat())} — {len(records)} image(s).</p>"
        f"<p>{summary}</p>"
        f"{_legend_html()}"
        f"<h2>Images</h2>"
        f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
        f"{_date_sources_html(records)}"
        f"{_reasons_html(records)}"
        f"{_resources_html()}"
        "</body></html>"
    )


_CSV_COLUMNS = [
    "band",
    "target_account",
    "target_region",
    "source_type",
    "source_name",
    "model_name",
    "found_via",
    "image_uri",
    "framework",
    "version",
    "days_to_eol",
    "eol_date",
    "eol_source",
    "reason",
    "detail",
    "caveat",
    "recommended_target",
    "recommended_image",
    "action",
]
def _csv_cell(value: Any) -> Any:
    """A cell that a spreadsheet cannot run as a formula.

    Endpoint names and image URIs come from the scanned accounts, so a value that starts with a formula
    character gets a leading apostrophe. Numbers are left alone, so negative days stay numbers.
    """
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return "" if value is None else value
def render_csv(records: list[dict[str, Any]]) -> str:
    """Render the inventory as CSV: one row per image, most urgent first, ready for a spreadsheet."""
    ordered = sorted(
        records,
        key=lambda r: (_BAND_ORDER.get(r.get("band", "UNKNOWN"), 9), r.get("days_to_eol") or 0),
    )
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    for record in ordered:
        writer.writerow([_csv_cell(record.get(column)) for column in _CSV_COLUMNS])
    return out.getvalue()
def report_key(run_time: datetime) -> str:
    """S3 key for a run's report, partitioned by date."""
    return f"inventory/{run_time.strftime('%Y/%m/%d')}/eol-inventory-{run_time.strftime('%Y%m%dT%H%M%SZ')}.html"


def write_report(
    html: str, bucket: str, key: str, s3_client: Any, content_type: str = "text/html; charset=utf-8"
) -> str:
    """Upload the report to the private inventory bucket. Returns the key.

    No ACL is set (the bucket is bucket-owner-enforced) and no public grant is
    made; the bucket's Block Public Access and default encryption apply.
    """
    s3_client.put_object(
        Bucket=bucket,
        Key=key,
        Body=html.encode("utf-8"),
        ContentType=content_type,
    )
    return key
LATEST_PREFIX = "inventory/latest/eol-inventory"
def latest_location(bucket: str, extension: str = "csv") -> str:
    """The S3 location of the newest report, which keeps one name so you can bookmark it."""
    return f"s3://{bucket}/{LATEST_PREFIX}.{extension}"
def write_reports(records: list[dict[str, Any]], run_time: datetime, bucket: str, s3_client: Any) -> list[str]:
    """Write the HTML and CSV reports, each under a dated key and under a fixed "latest" key.

    The bucket is versioned, so the "latest" objects keep their history. Returns the keys written.
    """
    html, rows = render_html(records, run_time), render_csv(records)
    dated = report_key(run_time).rsplit(".", 1)[0]
    plan = [
        (f"{dated}.html", html, "text/html; charset=utf-8"),
        (f"{dated}.csv", rows, "text/csv; charset=utf-8"),
        (f"{LATEST_PREFIX}.html", html, "text/html; charset=utf-8"),
        (f"{LATEST_PREFIX}.csv", rows, "text/csv; charset=utf-8"),
    ]
    return [write_report(body, bucket, key, s3_client, content_type) for key, body, content_type in plan]
