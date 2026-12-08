# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Discover scan targets for the org-wide fan-out (v2).

Expands AWS Organizations member accounts (and/or explicit spoke role ARNs, and
the hub account itself) across the configured Regions into one flat list of
targets for the Step Functions Distributed Map. Read-only: it calls only
``organizations:ListAccounts`` / ``ListAccountsForParent``.

The single-Lambda collector scans targets in parallel within one invocation,
which is enough for a modest fleet. For a large AWS Organization (tens to
hundreds of accounts across many Regions) the work can exceed one Lambda's
timeout, so the fan-out runs one worker invocation per target instead.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import boto3

try:  # pragma: no cover - exercised via one of the two import paths
    from collector.config import Settings
except ImportError:  # pragma: no cover
    from src.collector.config import Settings

_ROLE_ACCOUNT_RE = re.compile(r"arn:aws[a-z0-9-]*:iam::(\d{12}):role/")


def _account_from_arn(arn: str) -> str | None:
    match = _ROLE_ACCOUNT_RE.search(arn)
    return match.group(1) if match else None


def _active_ids(pages: Any) -> list[str]:
    return [a["Id"] for page in pages for a in page.get("Accounts", []) if a.get("Status") == "ACTIVE"]


def _org_account_ids(org_client: Any, ou_id: str | None) -> list[str]:
    """Active account IDs: the whole organization, or one organizational unit with every unit nested under it.

    ``list_accounts_for_parent`` returns only the accounts directly under a unit, so the units below it are walked
    here. An account in a nested unit would otherwise be skipped without any error.
    """
    if not ou_id:
        return _active_ids(org_client.get_paginator("list_accounts").paginate())
    ids: list[str] = []
    seen: set[str] = set()
    pending = [ou_id]
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        ids.extend(_active_ids(org_client.get_paginator("list_accounts_for_parent").paginate(ParentId=parent)))
        children = org_client.get_paginator("list_organizational_units_for_parent").paginate(ParentId=parent)
        pending.extend(unit["Id"] for page in children for unit in page.get("OrganizationalUnits", []))
    return list(dict.fromkeys(ids))


def discover_targets(
    settings: Any, *, org_client: Any | None = None, caller_account: str | None = None
) -> list[dict[str, Any]]:
    """Return de-duplicated target dicts ``{account_id, region, role_arn}``.

    Combines the hub account (when ``scan_self``), Organizations member accounts
    (when ``org_scan`` and a ``spoke_role_name`` are set), and any explicit
    ``spoke_role_arns`` — each expanded across every configured Region.
    """
    seen: set[tuple] = set()
    targets: list[dict[str, Any]] = []

    def add(account_id: str | None, region: str, role_arn: str | None) -> None:
        key = (account_id, region, role_arn)
        if key not in seen:
            seen.add(key)
            targets.append({"account_id": account_id, "region": region, "role_arn": role_arn})

    if settings.scan_self:
        for region in settings.regions:
            add(caller_account, region, None)

    if settings.org_scan and settings.spoke_role_name and org_client is not None:
        for account in _org_account_ids(org_client, settings.org_ou_id):
            if account == caller_account:
                continue
            arn = f"arn:aws:iam::{account}:role/{settings.spoke_role_name}"
            for region in settings.regions:
                add(account, region, arn)

    for arn in settings.spoke_role_arns:
        account = _account_from_arn(arn)
        for region in settings.regions:
            add(account, region, arn)

    return targets


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Discovery step: write the target list to the results bucket, return the manifest.

    The Distributed Map reads the targets from S3 (``targets_key``) so the run
    scales past the Step Functions payload limit.
    """
    event = event or {}
    settings = Settings.from_env()
    run_id = event.get("run_id") or datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")
    run_time = event.get("run_time") or event.get("time") or datetime.now(timezone.utc).isoformat()

    caller_account = boto3.client("sts").get_caller_identity()["Account"]
    org_client = boto3.client("organizations") if settings.org_scan else None
    targets = discover_targets(settings, org_client=org_client, caller_account=caller_account)

    targets_key = f"runs/{run_id}/targets.json"
    boto3.client("s3").put_object(
        Bucket=settings.results_bucket,
        Key=targets_key,
        Body=json.dumps(targets).encode("utf-8"),
        ContentType="application/json",
    )
    return {
        "run_id": run_id,
        "run_time": run_time,
        "bucket": settings.results_bucket,
        "targets_key": targets_key,
        "count": len(targets),
        # Numbers, not template text: the Map state reads these with
        # MaxConcurrencyPath and ToleratedFailurePercentagePath.
        "max_concurrency": settings.fanout_max_concurrency,
        "tolerated_failure_percentage": settings.fanout_tolerated_failure_percentage,
    }
