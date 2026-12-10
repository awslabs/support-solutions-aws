# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Refreshed data: what is accepted, what is rejected, and what the collector falls back to."""
import copy
import io
import json
import urllib.error
from datetime import date, timedelta

import boto3
import pytest
from botocore.stub import Stubber

from src.datarefresh import handler as refresh_handler
from src.eol import remote_data as RD
from src.eol.metadata import load_metadata, load_raw

BUNDLED = load_raw()
# A few days after the bundled snapshot, so a refreshed file can be newer without being dated in the future.
TODAY = date.fromisoformat(BUNDLED["snapshot_date"]) + timedelta(days=4)
BUCKET = "eol-data"
# Placeholder credentials for stubbed clients. Passed as a mapping so a scanner does not mistake them for a secret.
FAKE_CREDENTIALS = {"aws_access_key_id": "x", "aws_secret_access_key": "x"}
URL = "https://raw.githubusercontent.com/example/repo/main/data.json"


def _newer(days=1, **changes):
    raw = copy.deepcopy(BUNDLED)
    raw["snapshot_date"] = (date.fromisoformat(BUNDLED["snapshot_date"]) + timedelta(days=days)).isoformat()
    raw.update(changes)
    return raw


def _body(raw):
    return json.dumps(raw).encode()


def _reject(raw, match):
    with pytest.raises(RD.DataRejected, match=match):
        RD.validate(raw, BUNDLED, TODAY)


class TestValidation:
    def test_a_newer_copy_of_the_bundled_data_is_accepted(self):
        assert RD.validate(_newer(), BUNDLED, TODAY).snapshot_date == date.fromisoformat(BUNDLED["snapshot_date"]) + timedelta(days=1)

    def test_the_bundled_data_itself_is_accepted(self):
        assert RD.validate(copy.deepcopy(BUNDLED), BUNDLED, TODAY).frameworks

    def test_it_must_be_an_object(self):
        _reject([], "not a JSON object")

    def test_the_schema_version_must_match(self):
        _reject(_newer(schema_version=99), "schema_version")

    def test_a_date_must_be_a_date(self):
        _reject(_newer(snapshot_date="yesterday"), "ISO date")

    def test_older_than_the_bundled_data_is_rejected(self):
        _reject(_newer(days=-1), "older than the bundled")

    def test_a_date_in_the_future_is_rejected(self):
        _reject(_newer(days=400), "future")

    def test_the_registry_must_be_present_and_long_enough(self):
        _reject(_newer(dlc_registry={}), "dlc_registry")

    def test_a_malformed_registry_entry_is_rejected(self):
        registry = {**BUNDLED["dlc_registry"], "eu-west-9": "not-an-account"}
        _reject(_newer(dlc_registry=registry), "malformed")

    def test_a_changed_registry_account_is_rejected(self):
        registry = {**BUNDLED["dlc_registry"], "us-east-1": "999999999999"}
        _reject(_newer(dlc_registry=registry), "changes or drops us-east-1")

    def test_a_dropped_registry_region_is_rejected(self):
        registry = {k: v for k, v in BUNDLED["dlc_registry"].items() if k != "us-east-1"}
        _reject(_newer(dlc_registry=registry), "changes or drops us-east-1")

    def test_a_new_registry_region_is_accepted(self):
        registry = {**BUNDLED["dlc_registry"], "xx-new-1": "123456789012"}
        assert "xx-new-1" in RD.validate(_newer(dlc_registry=registry), BUNDLED, TODAY).registry

    def test_frameworks_must_be_present(self):
        _reject(_newer(frameworks=None), "frameworks")

    def test_a_dropped_framework_is_rejected(self):
        frameworks = {k: v for k, v in BUNDLED["frameworks"].items() if k != "djl-inference"}
        _reject(_newer(frameworks=frameworks), "djl-inference is missing")

    def test_a_release_date_must_be_a_date(self):
        frameworks = copy.deepcopy(BUNDLED["frameworks"])
        frameworks["djl-inference"]["releases"]["0.99.0"] = "soon"
        _reject(_newer(frameworks=frameworks), "ISO date")

    def test_an_eol_date_before_ga_is_rejected(self):
        frameworks = copy.deepcopy(BUNDLED["frameworks"])
        frameworks["pytorch"]["published_support"]["9.9"] = {"ga": "2026-01-01", "eol": "2025-01-01"}
        _reject(_newer(frameworks=frameworks), "EOL is before GA")

    def test_malformed_tags_are_rejected(self):
        frameworks = copy.deepcopy(BUNDLED["frameworks"])
        frameworks["pytorch"]["recommended_tags"] = "not-a-list"
        _reject(_newer(frameworks=frameworks), "recommended_tags")


class TestParsing:
    def test_bad_json_is_rejected(self):
        with pytest.raises(RD.DataRejected, match="not valid JSON"):
            RD.parse_and_validate(b"{nope", TODAY)

    def test_bytes_that_are_not_text_are_rejected(self):
        with pytest.raises(RD.DataRejected, match="not valid JSON"):
            RD.parse_and_validate(b"\xff\xfe", TODAY)

    def test_an_oversized_file_is_rejected(self):
        with pytest.raises(RD.DataRejected, match="size limit"):
            RD.parse_and_validate(b" " * (RD.MAX_BYTES + 1), TODAY)

    def test_good_bytes_are_accepted(self):
        raw, metadata = RD.parse_and_validate(_body(_newer()), TODAY)
        assert raw["snapshot_date"] == metadata.snapshot_date.isoformat()


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, body=b"{}"):
        self.body, self.requests = body, []

    def open(self, request, timeout):
        self.requests.append((request.full_url, timeout))
        return _Response(self.body)


class TestFetch:
    @pytest.mark.parametrize(
        "url",
        [
            "http://raw.githubusercontent.com/x/y/main/d.json",
            "https://example.com/d.json",
            "https://raw.githubusercontent.com.evil.test/d.json",
            "file:///etc/passwd",
        ],
    )
    def test_it_refuses_anything_but_https_on_the_allowed_host(self, url):
        with pytest.raises(RD.DataRejected, match="refusing to fetch"):
            RD.fetch(url)

    def test_it_downloads_from_the_allowed_host_with_a_timeout(self, monkeypatch):
        opener = _Opener(b'{"a": 1}')
        monkeypatch.setattr(RD.urllib.request, "build_opener", lambda *handlers: opener)
        assert RD.fetch(URL) == b'{"a": 1}'
        assert opener.requests == [(URL, 20)]

    def test_it_refuses_a_file_over_the_size_limit(self, monkeypatch):
        monkeypatch.setattr(RD.urllib.request, "build_opener", lambda *handlers: _Opener(b" " * (RD.MAX_BYTES + 5)))
        with pytest.raises(RD.DataRejected, match="size limit"):
            RD.fetch(URL)

    def test_it_does_not_follow_a_redirect(self):
        handler = RD._NoRedirect()
        request = RD.urllib.request.Request(URL)
        with pytest.raises(urllib.error.HTTPError, match="redirects are not followed"):
            handler.redirect_request(request, io.BytesIO(), 302, "Found", {}, "https://elsewhere.test/")


def _s3():
    client = boto3.client("s3", region_name="us-east-1", **FAKE_CREDENTIALS)
    return client, Stubber(client)


def _get(stub, body):
    stub.add_response("get_object", {"Body": io.BytesIO(body)}, {"Bucket": BUCKET, "Key": RD.DATA_KEY})


def _missing(stub):
    stub.add_client_error("get_object", service_error_code="NoSuchKey", http_status_code=404)


def _put(stub, body):
    stub.add_response(
        "put_object", {}, {"Bucket": BUCKET, "Key": RD.DATA_KEY, "Body": body, "ContentType": "application/json"}
    )


class TestRefresh:
    def test_the_first_run_stores_the_data(self):
        client, stub = _s3()
        body = _body(_newer())
        _missing(stub)
        _put(stub, body)
        with stub:
            result = RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: body)
        assert result["status"] == "updated"
        stub.assert_no_pending_responses()

    def test_unchanged_data_is_not_written_again(self):
        client, stub = _s3()
        body = _body(_newer())
        _get(stub, body)
        with stub:
            result = RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: body)
        assert result["status"] == "unchanged"

    def test_newer_data_replaces_older_stored_data(self):
        client, stub = _s3()
        new = _body(_newer(days=3))
        _get(stub, _body(_newer(days=1)))
        _put(stub, new)
        with stub:
            assert RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: new)["status"] == "updated"

    def test_older_data_never_replaces_newer_stored_data(self):
        client, stub = _s3()
        _get(stub, _body(_newer(days=3)))
        with stub, pytest.raises(RD.DataRejected, match="older than the stored"):
            RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: _body(_newer(days=1)))
        stub.assert_no_pending_responses()

    def test_a_bad_stored_copy_is_replaced(self):
        client, stub = _s3()
        new = _body(_newer())
        _get(stub, b"garbage")
        _put(stub, new)
        with stub:
            assert RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: new)["status"] == "updated"

    def test_rejected_data_is_never_stored(self):
        client, stub = _s3()
        with stub, pytest.raises(RD.DataRejected):
            RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: b"{}")
        stub.assert_no_pending_responses()

    def test_a_download_failure_stores_nothing(self):
        client, stub = _s3()

        def broken(url):
            raise urllib.error.URLError("down")

        with stub, pytest.raises(urllib.error.URLError):
            RD.refresh(URL, BUCKET, client, TODAY, fetcher=broken)

    def test_the_snapshot_date_is_copied_not_restamped(self):
        client, stub = _s3()
        body = _body(_newer(days=2))
        _missing(stub)
        _put(stub, body)  # the stored bytes are exactly the downloaded bytes
        with stub:
            result = RD.refresh(URL, BUCKET, client, TODAY, fetcher=lambda url: body)
        assert result["snapshot_date"] == json.loads(body)["snapshot_date"]


class TestCollectorSide:
    def test_with_no_bucket_the_bundled_data_is_used(self):
        assert RD.load_current_metadata(None).snapshot_date == load_metadata().snapshot_date

    def test_newer_refreshed_data_is_used(self):
        client, stub = _s3()
        _get(stub, _body(_newer(days=2)))
        with stub:
            md = RD.load_current_metadata(BUCKET, client, TODAY)
        assert md.snapshot_date == load_metadata().snapshot_date + timedelta(days=2)

    def test_refreshed_data_that_is_not_newer_is_ignored(self):
        client, stub = _s3()
        _get(stub, _body(copy.deepcopy(BUNDLED)))
        with stub:
            md = RD.load_current_metadata(BUCKET, client, TODAY)
        assert md.snapshot_date == load_metadata().snapshot_date

    def test_refreshed_data_that_fails_a_check_falls_back(self, caplog):
        client, stub = _s3()
        bad = _newer(dlc_registry={**BUNDLED["dlc_registry"], "us-east-1": "999999999999"})
        _get(stub, _body(bad))
        with stub:
            md = RD.load_current_metadata(BUCKET, client, TODAY)
        assert md.registry["us-east-1"] == BUNDLED["dlc_registry"]["us-east-1"]
        assert "falling back" in caplog.text

    def test_no_stored_data_yet_falls_back_quietly(self, caplog):
        client, stub = _s3()
        _missing(stub)
        with stub:
            md = RD.load_current_metadata(BUCKET, client, TODAY)
        assert md.snapshot_date == load_metadata().snapshot_date
        assert "falling back" not in caplog.text

    def test_a_read_error_falls_back(self, caplog):
        client, stub = _s3()
        stub.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403)
        with stub:
            md = RD.load_current_metadata(BUCKET, client, TODAY)
        assert md.snapshot_date == load_metadata().snapshot_date
        assert "falling back" in caplog.text

    def test_it_creates_its_own_client_when_none_is_given(self, monkeypatch):
        client, stub = _s3()
        _get(stub, _body(_newer(days=2)))
        monkeypatch.setattr(boto3, "client", lambda *a, **k: client)
        with stub:
            assert RD.load_current_metadata(BUCKET, today=TODAY).snapshot_date > load_metadata().snapshot_date


def test_the_refresh_function_passes_its_settings_through(monkeypatch):
    calls = []
    monkeypatch.setenv("DATA_SOURCE_URL", URL)
    monkeypatch.setenv("DATA_BUCKET", BUCKET)
    monkeypatch.setattr(refresh_handler, "refresh", lambda *args: calls.append(args) or {"status": "updated"})
    monkeypatch.setattr(refresh_handler.boto3, "client", lambda name: name)
    assert refresh_handler.handler({}, None) == {"status": "updated"}
    assert calls[0][:3] == (URL, BUCKET, "s3")


class TestDateBounds:
    """A refreshed file may not move an End of Life date far enough later to turn a past-EOL container into a supported one."""

    @staticmethod
    def _with(mutate):
        raw = _newer()
        mutate(raw["frameworks"])
        return raw

    @staticmethod
    def _published(frameworks):
        name = next(n for n, e in frameworks.items() if e.get("published_support"))
        minor = next(iter(frameworks[name]["published_support"]))
        return frameworks[name]["published_support"][minor]

    @staticmethod
    def _shift(row, key, days):
        row[key] = (date.fromisoformat(row[key]) + timedelta(days=days)).isoformat()

    def test_an_end_of_life_date_that_moves_a_little_later_is_accepted(self):
        raw = self._with(lambda f: self._shift(self._published(f), "eol", RD.MAX_EOL_EXTENSION_DAYS))
        assert RD.validate(raw, BUNDLED, TODAY)

    def test_an_end_of_life_date_that_moves_too_far_later_is_rejected(self):
        raw = self._with(lambda f: self._shift(self._published(f), "eol", RD.MAX_EOL_EXTENSION_DAYS + 1))
        _reject(raw, "moves more than")

    def test_an_end_of_life_date_that_moves_earlier_is_accepted(self):
        def mutate(frameworks):
            row = self._published(frameworks)
            row["eol"] = (date.fromisoformat(row["ga"]) + timedelta(days=1)).isoformat()

        assert RD.validate(self._with(mutate), BUNDLED, TODAY)

    def test_a_support_window_that_is_too_long_is_rejected(self):
        def mutate(frameworks):
            row = self._published(frameworks)
            row["eol"] = (date.fromisoformat(row["ga"]) + timedelta(days=RD.MAX_SUPPORT_WINDOW_DAYS + 1)).isoformat()

        _reject(self._with(mutate), "longer than")

    def test_a_release_date_that_moves_too_far_later_is_rejected(self):
        def mutate(frameworks):
            name = next(n for n, e in frameworks.items() if e.get("releases"))
            version = next(iter(frameworks[name]["releases"]))
            self._shift(frameworks[name]["releases"], version, RD.MAX_RELEASE_SHIFT_DAYS + 1)

        _reject(self._with(mutate), "moves more than")

    def test_a_release_date_in_the_future_is_rejected(self):
        def mutate(frameworks):
            name = next(n for n, e in frameworks.items() if e.get("releases"))
            frameworks[name]["releases"]["99.0.0"] = (TODAY + timedelta(days=30)).isoformat()

        _reject(self._with(mutate), "in the future")
