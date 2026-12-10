# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import src.orchestrator.discovery as D
from src.collector.config import Settings
from src.orchestrator.discovery import discover_targets


def _settings(**over):
    base = dict(
        regions=("us-east-1",),
        spoke_role_arns=(),
        external_id=None,
        allowed_spoke_role_arn_pattern="",
        scan_self=False,
        metric_namespace="ns",
        metric_strategy="emf",
        alert_lead_days=90,
        metadata_max_age_days=30,
        alert_topic_arn=None,
        max_retry_attempts=5,
        retry_mode="standard",
    )
    base.update(over)
    return Settings(**base)


class _Paginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **kwargs):
        yield from self._pages


class FakeOrg:
    def __init__(self, accounts):
        self._accounts = accounts

    def get_paginator(self, op):
        assert op in ("list_accounts", "list_accounts_for_parent", "list_organizational_units_for_parent")
        if op == "list_organizational_units_for_parent":
            return _Paginator([{"OrganizationalUnits": []}])
        return _Paginator([{"Accounts": self._accounts}])


class FakeTree:
    """An organization with units: ``accounts`` and ``children`` are keyed by parent ID."""

    def __init__(self, accounts, children):
        self._accounts, self._children = accounts, children
        self.parents_listed = []

    def get_paginator(self, op):
        tree = self

        class _P:
            def paginate(self, ParentId):  # noqa: N803 - the SDK's parameter name
                tree.parents_listed.append((op, ParentId))
                if op == "list_accounts_for_parent":
                    yield {"Accounts": tree._accounts.get(ParentId, [])}
                else:
                    yield {"OrganizationalUnits": [{"Id": c} for c in tree._children.get(ParentId, [])]}

        return _P()


def test_self_only_each_region():
    ts = discover_targets(_settings(scan_self=True, regions=("us-east-1", "eu-west-1")), caller_account="111111111111")
    assert ts == [
        {"account_id": "111111111111", "region": "us-east-1", "role_arn": None},
        {"account_id": "111111111111", "region": "eu-west-1", "role_arn": None},
    ]


def test_org_scan_builds_arns_skips_caller_and_suspended():
    org = FakeOrg(
        [
            {"Id": "111111111111", "Status": "ACTIVE"},
            {"Id": "222222222222", "Status": "ACTIVE"},
            {"Id": "333333333333", "Status": "SUSPENDED"},
        ]
    )
    s = _settings(scan_self=True, org_scan=True, spoke_role_name="eol-spoke")
    ts = discover_targets(s, org_client=org, caller_account="111111111111")
    assert {t["account_id"] for t in ts} == {"111111111111", "222222222222"}
    spoke = next(t for t in ts if t["account_id"] == "222222222222")
    assert spoke["role_arn"] == "arn:aws:iam::222222222222:role/eol-spoke"


def test_ou_scoped_path():
    org = FakeOrg([{"Id": "555555555555", "Status": "ACTIVE"}])
    s = _settings(org_scan=True, spoke_role_name="eol-spoke", org_ou_id="ou-abc")
    ts = discover_targets(s, org_client=org, caller_account="111111111111")
    assert ts[0]["account_id"] == "555555555555"


def test_explicit_spokes_and_dedup():
    s = _settings(spoke_role_arns=("arn:aws:iam::444444444444:role/x", "arn:aws:iam::444444444444:role/x"))
    ts = discover_targets(s)
    assert ts == [{"account_id": "444444444444", "region": "us-east-1", "role_arn": "arn:aws:iam::444444444444:role/x"}]


class _FakeClientD:
    def __init__(self, sink):
        self._sink = sink

    def get_caller_identity(self):
        return {"Account": "111111111111"}

    def put_object(self, **kwargs):
        self._sink.append(kwargs)


class FakeBotoD:
    def __init__(self):
        self.puts = []

    def client(self, name, **kwargs):
        return _FakeClientD(self.puts)


def test_discovery_handler_writes_targets(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    monkeypatch.setenv("SCAN_SELF", "true")
    monkeypatch.setenv("SCAN_REGIONS", "us-east-1")
    fake = FakeBotoD()
    monkeypatch.setattr(D, "boto3", fake)
    out = D.handler({"run_id": "run-1"}, None)
    assert out["count"] == 1
    assert out["targets_key"] == "runs/run-1/targets.json"
    assert fake.puts[0]["Bucket"] == "eol-results"


def test_discovery_returns_fanout_limits_as_integers(monkeypatch):
    monkeypatch.setenv("RESULTS_BUCKET", "eol-results")
    monkeypatch.setenv("SCAN_SELF", "true")
    monkeypatch.setenv("FANOUT_MAX_CONCURRENCY", "12")
    monkeypatch.setenv("FANOUT_TOLERATED_FAILURE_PERCENTAGE", "30")
    monkeypatch.setattr(D, "boto3", FakeBotoD())
    out = D.handler({"run_id": "run-1"}, None)
    # The Map state reads these with *Path, and Amazon States Language needs numbers.
    assert out["max_concurrency"] == 12 and isinstance(out["max_concurrency"], int)
    assert out["tolerated_failure_percentage"] == 30
    assert isinstance(out["tolerated_failure_percentage"], int)


def _acct(i, status="ACTIVE"):
    return {"Id": i, "Status": status}


def test_an_organizational_unit_includes_the_units_nested_under_it():
    tree = FakeTree(
        accounts={"ou-top": [_acct("111111111111")], "ou-mid": [_acct("222222222222")], "ou-leaf": [_acct("333333333333"), _acct("999999999999", "SUSPENDED")]},
        children={"ou-top": ["ou-mid"], "ou-mid": ["ou-leaf"]},
    )
    assert D._org_account_ids(tree, "ou-top") == ["111111111111", "222222222222", "333333333333"]


def test_a_unit_that_appears_twice_is_walked_once_and_an_account_is_not_repeated():
    tree = FakeTree(
        accounts={"ou-a": [_acct("111111111111")], "ou-b": [_acct("111111111111")]},
        children={"ou-a": ["ou-b", "ou-b"], "ou-b": ["ou-a"]},
    )
    assert D._org_account_ids(tree, "ou-a") == ["111111111111"]
    assert [p for op, p in tree.parents_listed if op == "list_accounts_for_parent"].count("ou-b") == 1


def test_without_a_unit_the_whole_organization_is_listed():
    assert D._org_account_ids(FakeOrg([_acct("111111111111"), _acct("222222222222", "SUSPENDED")]), None) == ["111111111111"]
