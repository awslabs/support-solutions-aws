# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import re
from datetime import datetime, timezone

from src.collector import inventory
from src.collector.inventory import render_html, report_key, write_report
from src.eol import scanner

RUN = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)


def _rec(band, **extra):
    record = {
        "band": band,
        "image_uri": "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.36.0-lmi",
        "target_account": "111",
        "target_region": "us-east-1",
        "source_type": "endpoint",
        "source_name": "ep1",
        "days_to_eol": 10,
        "eol_date": "2026-12-01",
        "recommended_target": "0.38.0",
    }
    record.update(extra)
    return record


def test_render_html_contains_rows_and_count():
    html = render_html([_rec("PAST_EOL"), _rec("SUPPORTED", source_name="ep2")], RUN)
    assert "<table" in html
    assert "PAST_EOL" in html
    assert "djl-inference" in html
    assert "2 image(s)" in html


def test_render_html_escapes_values():
    html = render_html([_rec("PAST_EOL", source_name="<script>alert(1)</script>")], RUN)
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_report_key_partitioned_by_date():
    key = report_key(RUN)
    assert key.startswith("inventory/2026/11/03/")
    assert key.endswith(".html")


class FakeS3:
    def __init__(self):
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(kwargs)


def test_write_report_puts_object_without_acl():
    s3 = FakeS3()
    key = write_report("<html></html>", "my-bucket", "k.html", s3)
    assert key == "k.html"
    call = s3.calls[0]
    assert call["Bucket"] == "my-bucket"
    assert call["Key"] == "k.html"
    assert "ACL" not in call  # bucket is owner-enforced; no object ACLs
    assert call["ContentType"].startswith("text/html")


def test_unknown_rows_explain_why_and_name_the_eol_source():
    records = [
        {"band": "UNKNOWN", "image_uri": "123456789012.dkr.ecr.us-east-1.amazonaws.com/x:1",
         "reason": "not-aws-dlc", "eol_source": None},
        {"band": "PAST_EOL", "image_uri": "y", "eol_date": "2025-01-01", "eol_source": "published-eol"},
    ]
    html = render_html(records, datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "Why unknown" in html and "EOP date source" in html
    assert "not-aws-dlc" in html
    assert "published-eol" in html


def test_a_notice_is_shown_and_escaped():
    html = render_html([], datetime(2026, 11, 20, tzinfo=timezone.utc), notice="Sample <b>data</b> & more")
    assert "Sample &lt;b&gt;data&lt;/b&gt; &amp; more" in html
    assert "<b>data</b>" not in html


def test_there_is_no_notice_unless_one_is_given():
    html = render_html([], datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "background:#fff4ce" not in html


def test_the_detail_is_shown_beside_the_reason_and_escaped():
    record = {"band": "UNKNOWN", "image_uri": None, "reason": "no-image-found", "detail": "component status: <b>Creating</b>"}
    html = render_html([record], datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "no-image-found (component status: &lt;b&gt;Creating&lt;/b&gt;)" in html
    assert "<b>Creating</b>" not in html


def test_a_reason_with_no_detail_is_shown_alone():
    html = render_html([{"band": "UNKNOWN", "reason": "not-aws-dlc"}], datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert "<td>not-aws-dlc</td>" in html
def test_report_explains_every_band():
    html = render_html([_rec("SUPPORTED")], RUN)
    assert "What the bands mean" in html
    for band in ("PAST_EOL", "RUNWAY", "SUPPORTED", "UNKNOWN"):
        assert f">{band}</td>" in html
    assert "AlertLeadDays" in html
def test_report_explains_only_the_reasons_it_contains():
    html = render_html([_rec("UNKNOWN", reason="not-aws-dlc"), _rec("UNKNOWN", reason="stale-metadata")], RUN)
    assert "Why an image is unknown" in html
    assert "<code>not-aws-dlc</code>" in html and "<code>stale-metadata</code>" in html
    assert "neuron-unverified" not in html
    assert "Why an image is unknown" not in render_html([_rec("SUPPORTED")], RUN)
def test_report_names_an_unrecognised_reason_instead_of_failing():
    html = render_html([_rec("UNKNOWN", reason="something-new")], RUN)
    assert "<code>something-new</code>" in html
    assert "No description is available" in html
def test_report_links_to_aws_documentation_only():
    html = render_html([_rec("PAST_EOL")], RUN)
    links = re.findall(r'href="([^"]+)"', html)
    assert len(links) >= 5
    for link in links:
        assert link.startswith(
            (
                "https://docs.aws.amazon.com/",
                "https://aws.github.io/deep-learning-containers/",
                "https://github.com/aws/deep-learning-containers/",
            )
        ), link
def test_report_explains_only_the_date_sources_it_contains():
    records = [_rec("PAST_EOL", eol_source="published-eol"), _rec("RUNWAY", eol_source="release+6mo")]
    html = render_html(records, RUN)
    assert "Where an EOP date comes from" in html
    assert "<code>published-eol</code>" in html and "<code>release+6mo</code>" in html
    assert "release+365" not in html
    assert "github.com/aws/deep-learning-containers/releases" in html
    assert "Where an EOP date comes from" not in render_html([_rec("UNKNOWN", reason="not-aws-dlc")], RUN)
def test_every_reason_the_scanner_can_give_is_explained():
    reasons = {getattr(scanner, n) for n in dir(scanner) if n.startswith("REASON_")}
    assert reasons <= set(inventory._REASON_HELP)
