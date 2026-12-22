# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Where a workload lives. The hub reads metrics and quotas of other accounts and Regions through the read-only role each spoke creates."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class Target:
    model: str                 # value of the ModelId dimension
    account: str = ""
    region: str = ""
    workload: str = ""
    owner: str = ""
    local: bool = True

    @property
    def key(self) -> str:
        """Unique incident key. Local targets keep the bare model id so single-account deployments look exactly as before."""
        return self.model if self.local else f"{self.model} ({self.account}/{self.region})"

    def extra(self) -> dict:
        return {"model_id": self.model, "account": self.account, "region": self.region, "workload": self.workload, "owner": self.owner}


def target_from_event(event: dict, marker: dict, cfg) -> Target:
    account, region = event.get("account") or "", event.get("region") or ""
    local = (not account or account == cfg.account or not cfg.account) and (not region or region == cfg.region)
    return Target(marker.get("model_id", "unknown"), account, region, marker.get("workload", ""), marker.get("owner", ""), local)


def partition_of(cfg) -> str:
    """aws, aws-cn or aws-us-gov. Spokes are always in the hub's partition (an event bus cannot be shared across partitions),
    so take it from the hub bus ARN the stack wrote; fall back to the Region name for configurations without one."""
    arn = getattr(cfg, "hub_bus_arn", "") or ""
    if arn.startswith("arn:") and arn.count(":") >= 5:
        return arn.split(":")[1]
    region = getattr(cfg, "region", "") or ""
    return "aws-cn" if region.startswith("cn-") else "aws-us-gov" if region.startswith("us-gov-") else "aws"


class RemoteAccess:
    """Cached clients for other accounts and Regions. ``session_factory(**creds, region)`` is a seam for tests."""

    def __init__(self, cfg, sts, make_clients: Callable[[dict, str], tuple[Any, Any]], now: Callable[[], dt.datetime] | None = None):
        self.cfg, self.sts, self.make_clients = cfg, sts, make_clients
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._creds: dict[str, tuple[dict, dt.datetime]] = {}

    def role_arn(self, account: str, region: str) -> str:
        """One reader role per account and Region (IAM roles are account-wide, so each Region's spoke names its own)."""
        return f"arn:{partition_of(self.cfg)}:iam::{account}:role/{self.cfg.reader_role}-{region}"

    def _credentials(self, account: str, region: str) -> dict:
        cached = self._creds.get(f"{account}/{region}")
        if cached and cached[1] - self.now() > dt.timedelta(minutes=5):
            return cached[0]
        c = self.sts.assume_role(RoleArn=self.role_arn(account, region), RoleSessionName="tal-advisor-hub", DurationSeconds=3600)["Credentials"]
        creds = {k: c[k] for k in ("AccessKeyId", "SecretAccessKey", "SessionToken")}
        self._creds[f"{account}/{region}"] = (creds, c["Expiration"])
        return creds

    def clients(self, account: str, region: str) -> tuple[Any, Any]:
        """-> (cloudwatch, service-quotas) clients in that account and Region."""
        return self.make_clients(self._credentials(account, region), region)


def aws_clients(creds: dict, region: str) -> tuple[Any, Any]:
    import boto3
    import botocore.session
    low = botocore.session.Session()
    low.set_credentials(creds["AccessKeyId"], creds["SecretAccessKey"], creds["SessionToken"])
    s = boto3.Session(botocore_session=low, region_name=region)
    return s.client("cloudwatch"), s.client("service-quotas")


def build_remote(cfg, sts=None) -> Optional[RemoteAccess]:
    if not cfg.reader_role:
        return None
    import boto3
    return RemoteAccess(cfg, sts or boto3.client("sts"), aws_clients)
