# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The CSV file, the fixed "latest" report names, and the fleet summary at the top of the alert."""
import csv
import io
import re
from datetime import datetime, timezone

from src.collector.alerts import TOP_URGENT, format_alert, process_alerts
from src.collector.inventory import (
    LATEST_PREFIX,
    latest_location,
    render_csv,
    write_reports,
)
from src.collector.state import InMemoryStateStore

from test_alerts import FakeSNS, _settings

RUN = datetime(2026, 11, 22, 6, 0, 0, tzinfo=timezone.utc)
IMAGE = "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch:2.14.0-cu133-amzn2023-sagemaker"


def _rec(band, name="ep", days=10, **extra):
    record = {
        "band": band,
        "image_uri": "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference:2.3.0-gpu",
        "target_account": "123456789012",
        "target_region": "us-east-1",
        "source_type": "endpoint",
        "source_name": name,
        "days_to_eol": days,
        "eol_date": "2026-12-01",
        "recommended_target": "2.14.0",
        "recommended_image": IMAGE,
    }
    record.update(extra)
    return record


def _rows(text):
    return list(csv.DictReader(io.StringIO(text)))


class TestCsv:
    def test_one_row_per_image_with_a_header(self):
        rows = _rows(render_csv([_rec("PAST_EOL", "a"), _rec("SUPPORTED", "b")]))
        assert [r["source_name"] for r in rows] == ["a", "b"]
        assert rows[0]["recommended_image"] == IMAGE and rows[0]["target_account"] == "123456789012"

    def test_the_most_urgent_rows_come_first(self):
        records = [_rec("SUPPORTED", "c", 400), _rec("RUNWAY", "b", 30), _rec("PAST_EOL", "a", -5), _rec("PAST_EOL", "z", -90)]
        assert [r["source_name"] for r in _rows(render_csv(records))] == ["z", "a", "b", "c"]

    def test_missing_values_are_empty_cells(self):
        row = _rows(render_csv([_rec("UNKNOWN", recommended_image=None, reason="not-aws-dlc", days_to_eol=None)]))[0]
        assert row["recommended_image"] == "" and row["days_to_eol"] == "" and row["reason"] == "not-aws-dlc"

    def test_negative_days_stay_numbers(self):
        assert _rows(render_csv([_rec("PAST_EOL", days=-532)]))[0]["days_to_eol"] == "-532"

    def test_a_value_that_starts_like_a_formula_is_neutralised(self):
        row = _rows(render_csv([_rec("PAST_EOL", source_name='=HYPERLINK("http://x","y")')]))[0]
        assert row["source_name"].startswith("'=")
        for lead in ("+1", "-1", "@SUM(1)", "\tx"):
            assert _rows(render_csv([_rec("PAST_EOL", source_name=lead)]))[0]["source_name"].startswith("'")

    def test_commas_and_quotes_survive(self):
        assert _rows(render_csv([_rec("PAST_EOL", source_name='a,"b"')]))[0]["source_name"] == 'a,"b"'

    def test_an_empty_fleet_is_just_the_header(self):
        assert len(render_csv([]).strip().split("\n")) == 1


class _S3:
    def __init__(self):
        self.puts = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


class TestWriteReports:
    def test_it_writes_html_and_csv_under_a_dated_and_a_latest_name(self):
        s3 = _S3()
        keys = write_reports([_rec("PAST_EOL")], RUN, "my-bucket", s3)
        assert keys == [
            "inventory/2026/11/22/eol-inventory-20261122T060000Z.html",
            "inventory/2026/11/22/eol-inventory-20261122T060000Z.csv",
            f"{LATEST_PREFIX}.html",
            f"{LATEST_PREFIX}.csv",
        ]
        assert [p["ContentType"] for p in s3.puts] == [
            "text/html; charset=utf-8",
            "text/csv; charset=utf-8",
            "text/html; charset=utf-8",
            "text/csv; charset=utf-8",
        ]
        assert s3.puts[1]["Body"] == s3.puts[3]["Body"]
        assert all(p["Bucket"] == "my-bucket" and "ACL" not in p for p in s3.puts)

    def test_the_latest_location_is_a_stable_s3_uri(self):
        assert latest_location("b") == "s3://b/inventory/latest/eol-inventory.csv"
        assert latest_location("b", "html").endswith(".html")


class TestAlertEmail:
    def _body(self, transitions, records=None, location="s3://b/x.csv"):
        return format_alert(transitions, RUN, records if records is not None else transitions, location)[1]

    def test_the_report_location_is_the_first_line_followed_by_a_rule(self):
        lines = self._body([_rec("PAST_EOL")]).split("\n")
        assert lines[0] == "FULL REPORT (CSV): s3://b/x.csv"
        assert set(lines[1]) == {"="}

    def test_there_is_no_location_line_without_a_report(self):
        body = self._body([_rec("PAST_EOL")], location=None)
        assert "FULL REPORT" not in body and body.startswith("SageMaker AI container End of Patch alert")

    def test_the_counts_cover_the_whole_fleet_and_the_singular_is_right(self):
        records = [_rec("PAST_EOL", "a", -5), _rec("RUNWAY", "b"), _rec("SUPPORTED", "c"), _rec("SUPPORTED", "d"), _rec("UNKNOWN", "e")]
        body = self._body([records[0]], records)
        assert "5 images scanned: 1 past EOP, 1 approaching, 2 supported, 1 not judged." in body
        assert "1 container moved into an alert band in this run." in body
        one = self._body([_rec("PAST_EOL")])
        assert "1 image scanned:" in one and "1 images" not in one

    def test_more_than_one_container_uses_the_plural(self):
        records = [_rec("PAST_EOL", "a"), _rec("PAST_EOL", "b")]
        assert "2 containers moved into an alert band in this run." in self._body(records)

    def test_each_container_is_a_block_with_the_recommendation_on_its_own_line(self):
        record = _rec("PAST_EOL", "ep1", -579)
        lines = self._body([record]).split("\n")
        start = lines.index("1. [PAST_EOL] endpoint ep1")
        assert lines[start + 1] == "   Account 123456789012, us-east-1"
        assert lines[start + 2].startswith("   Current image: ")
        assert lines[start + 3] == "   579 DAYS PAST EOP"
        assert lines[start + 4] == f"   RECOMMENDATION: move to {IMAGE}"

    def test_an_approaching_container_says_when_eol_arrives(self):
        assert "   EOP IN 30 DAYS" in self._body([_rec("RUNWAY", days=30)])

    def test_the_target_version_is_used_when_there_is_no_image(self):
        body = self._body([_rec("PAST_EOL", days=-5, recommended_image=None)])
        assert "RECOMMENDATION: move to 2.14.0" in body

    def test_no_recommendation_line_when_there_is_nothing_to_recommend(self):
        body = self._body([_rec("PAST_EOL", days=-5, recommended_image=None, recommended_target=None)])
        assert "RECOMMENDATION" not in body

    def test_the_most_urgent_come_first_and_the_list_is_capped(self):
        records = [_rec("RUNWAY", f"r{i}", 10 + i) for i in range(4)] + [_rec("PAST_EOL", f"p{i}", -10 - i) for i in range(4)]
        body = self._body(records)
        top, _, also = body.partition("ALSO NEW IN THIS RUN")
        listed = [line for line in top.split("\n") if re.match(r"\d+\. \[", line)]
        assert len(listed) == TOP_URGENT
        assert len([line for line in also.split("\n") if re.match(r"\d+\. \[", line)]) == 3  # the rest are still reported
        assert listed[0].startswith("1. [PAST_EOL] endpoint p3")
        assert all("[PAST_EOL]" in line for line in listed[:4]) and "[RUNWAY]" in listed[4]

    def test_a_fleet_with_nothing_urgent_lists_no_containers(self):
        body = self._body([_rec("RUNWAY")], [_rec("SUPPORTED")])
        assert "MOST URGENT" not in body

    def test_when_every_listed_container_is_new_none_is_tagged(self):
        assert "(NEW)" not in self._body([_rec("PAST_EOL", "a"), _rec("PAST_EOL", "b")])

    def test_only_the_new_ones_are_tagged_when_some_were_already_known(self):
        old, new = _rec("PAST_EOL", "old", -50), _rec("PAST_EOL", "new", -10)
        body = self._body([new], [old, new])
        assert "[PAST_EOL] endpoint new  (NEW)" in body and "endpoint old  (NEW)" not in body

    def test_a_new_container_that_misses_the_top_list_is_still_reported(self):
        records = [_rec("PAST_EOL", f"p{i}", -100 - i) for i in range(5)]
        late = _rec("PAST_EOL", "late", -1)
        body = self._body([late], records + [late])
        assert "ALSO NEW IN THIS RUN" in body
        assert body.index("ALSO NEW IN THIS RUN") < body.index("endpoint late")
        assert "1. [PAST_EOL] endpoint late  (NEW)" in body

    def test_nothing_is_repeated_when_the_new_container_is_already_listed(self):
        assert "ALSO NEW IN THIS RUN" not in self._body([_rec("PAST_EOL")])

    def test_the_old_format_is_unchanged_without_the_whole_fleet(self):
        _, body = format_alert([_rec("PAST_EOL", "ep1")], RUN)
        assert "FULL REPORT" not in body and "MOST URGENT" not in body and "container(s) transitioned" in body

    def test_the_subject_counts_the_transitions(self):
        subject, _ = format_alert([_rec("PAST_EOL"), _rec("RUNWAY", "b")], RUN, [_rec("PAST_EOL")], None)
        assert subject == "SageMaker AI container EOP: 1 past-EOP, 1 approaching"

    def test_process_alerts_puts_the_report_location_first(self):
        sns = FakeSNS()
        settings = _settings()
        object.__setattr__(settings, "inventory_bucket", "eol-inv")
        records = [_rec("PAST_EOL", "ep1", -5), _rec("SUPPORTED", "ep2", 500)]
        process_alerts(records, settings, run_time=RUN, state_store=InMemoryStateStore(), sns_client=sns)
        message = sns.published[0]["Message"]
        assert message.startswith("FULL REPORT (CSV): s3://eol-inv/inventory/latest/eol-inventory.csv")
        assert "2 images scanned" in message

    def test_no_report_location_without_a_bucket(self):
        sns = FakeSNS()
        process_alerts([_rec("PAST_EOL")], _settings(), run_time=RUN, state_store=InMemoryStateStore(), sns_client=sns)
        assert "FULL REPORT" not in sns.published[0]["Message"]
