# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Resolve scan targets and build read-only SageMaker clients for each.

A target is an (account, Region) the collector scans. Single-account runs scan
"self"; cross-account runs assume one spoke role per member account via
``sts:AssumeRole`` with an ``ExternalId`` (confused-deputy defense). Each spoke
ARN is re-checked against the allowed pattern here as defense-in-depth beyond
the IAM policy's own scoping.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

import boto3
from botocore.config import Config

_ROLE_ACCOUNT_RE = re.compile(r"arn:aws[a-z0-9-]*:iam::(\d{12}):role/")


def retry_config(settings: Any) -> Config:
    """botocore Config with throttling retries (exponential backoff + jitter).

    ``standard`` and ``adaptive`` modes both apply backoff with jitter on
    throttling/transient errors; ``adaptive`` adds client-side rate limiting for
    large cross-account fan-outs. We rely on this rather than a hand-rolled retry
    loop so retry/backoff stays consistent with the AWS SDK.
    """
    return Config(
        retries={"max_attempts": settings.max_retry_attempts, "mode": settings.retry_mode}
    )


@dataclass(frozen=True)
class Target:
    """One (account, Region) scan target. ``role_arn is None`` means this account."""

    region: str
    role_arn: str | None
    account_id: str | None


def _account_from_arn(arn: str) -> str | None:
    match = _ROLE_ACCOUNT_RE.search(arn)
    return match.group(1) if match else None


def _pattern_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert an IAM-style wildcard pattern (only ``*``) to an anchored regex."""
    return re.compile("^" + ".*".join(re.escape(part) for part in pattern.split("*")) + "$")


def is_spoke_arn_allowed(arn: str, pattern: str) -> bool:
    """True if ``arn`` matches the allowed pattern (empty pattern allows nothing)."""
    if not pattern:
        return False
    return bool(_pattern_to_regex(pattern).match(arn))


def resolve_targets(settings: Any) -> list[Target]:
    """Expand settings into the list of (account, Region) targets to scan."""
    targets: list[Target] = []
    if settings.scan_self:
        targets.extend(Target(region=r, role_arn=None, account_id=None) for r in settings.regions)
    for arn in settings.spoke_role_arns:
        if not is_spoke_arn_allowed(arn, settings.allowed_spoke_role_arn_pattern):
            raise ValueError(f"spoke role ARN not permitted by allowed pattern: {arn}")
        account = _account_from_arn(arn)
        targets.extend(
            Target(region=r, role_arn=arn, account_id=account) for r in settings.regions
        )
    return targets


def sagemaker_client_for(
    target: Target,
    settings: Any,
    *,
    client_factory: Callable[..., Any] | None = None,
    sts_client: Any | None = None,
) -> Any:
    """Build a read-only SageMaker client for ``target``.

    For a spoke target, assume the role (with ExternalId) and use the temporary
    credentials. ``client_factory``/``sts_client`` are injectable for tests.

    Targets are scanned on worker threads, and boto3's default session is not
    thread-safe, so by default each call builds its clients from its own
    ``boto3.session.Session``.
    """
    factory = client_factory or boto3.session.Session().client
    config = retry_config(settings)

    if target.role_arn is None:
        return factory("sagemaker", region_name=target.region, config=config)

    if not settings.external_id:
        raise ValueError("EXTERNAL_ID is required to assume a cross-account spoke role")

    sts = sts_client or factory("sts", config=config)
    creds = sts.assume_role(
        RoleArn=target.role_arn,
        RoleSessionName="sagemaker-container-eol",
        ExternalId=settings.external_id,
    )["Credentials"]
    return factory(
        "sagemaker",
        region_name=target.region,
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        config=config,
    )
