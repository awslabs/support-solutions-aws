# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import pytest

from src.collector.config import Settings
from src.collector.targets import (
    Target,
    is_spoke_arn_allowed,
    resolve_targets,
    sagemaker_client_for,
)


def _settings(**over):
    base = dict(
        regions=("us-east-1",),
        spoke_role_arns=(),
        external_id=None,
        allowed_spoke_role_arn_pattern="",
        scan_self=True,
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


class FakeFactory:
    def __init__(self):
        self.calls = []

    def __call__(self, service, **kwargs):
        self.calls.append((service, kwargs))
        return f"{service}-client"


class FakeSTS:
    def __init__(self):
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        return {"Credentials": {"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "TK"}}


def test_resolve_self_only_each_region():
    ts = resolve_targets(_settings(regions=("us-east-1", "eu-west-1")))
    assert [t.region for t in ts] == ["us-east-1", "eu-west-1"]
    assert all(t.role_arn is None for t in ts)


def test_resolve_spokes_validated_and_account_parsed():
    ts = resolve_targets(
        _settings(
            scan_self=False,
            spoke_role_arns=("arn:aws:iam::123456789012:role/eol-spoke",),
            allowed_spoke_role_arn_pattern="arn:aws:iam::*:role/eol-spoke",
        )
    )
    assert len(ts) == 1
    assert ts[0].account_id == "123456789012"
    assert ts[0].role_arn.endswith("role/eol-spoke")


def test_resolve_spoke_rejected_by_pattern():
    with pytest.raises(ValueError):
        resolve_targets(
            _settings(
                scan_self=False,
                spoke_role_arns=("arn:aws:iam::123456789012:role/other",),
                allowed_spoke_role_arn_pattern="arn:aws:iam::*:role/eol-spoke",
            )
        )


def test_empty_pattern_denies_all():
    assert is_spoke_arn_allowed("arn:aws:iam::123456789012:role/x", "") is False
    assert is_spoke_arn_allowed("arn:aws:iam::123456789012:role/x", "arn:aws:iam::*:role/x") is True


def test_client_for_self():
    factory = FakeFactory()
    client = sagemaker_client_for(Target("us-east-1", None, None), _settings(), client_factory=factory)
    assert client == "sagemaker-client"
    assert factory.calls[0][0] == "sagemaker"
    assert factory.calls[0][1]["region_name"] == "us-east-1"


def test_client_for_spoke_assumes_role_with_external_id():
    factory, sts = FakeFactory(), FakeSTS()
    target = Target("us-west-2", "arn:aws:iam::123456789012:role/eol-spoke", "123456789012")
    client = sagemaker_client_for(
        target, _settings(external_id="xid-123"), client_factory=factory, sts_client=sts
    )
    assert client == "sagemaker-client"
    assert sts.calls[0]["ExternalId"] == "xid-123"
    assert sts.calls[0]["RoleArn"].endswith("role/eol-spoke")
    sm_call = next(c for c in factory.calls if c[0] == "sagemaker")
    assert sm_call[1]["aws_access_key_id"] == "AK"
    assert sm_call[1]["region_name"] == "us-west-2"


def test_client_for_spoke_requires_external_id():
    target = Target("us-west-2", "arn:aws:iam::123456789012:role/eol-spoke", "123456789012")
    with pytest.raises(ValueError):
        sagemaker_client_for(target, _settings(external_id=None), client_factory=FakeFactory())


def test_client_uses_configured_retry_backoff():
    factory = FakeFactory()
    sagemaker_client_for(
        Target("us-east-1", None, None),
        _settings(max_retry_attempts=7, retry_mode="adaptive"),
        client_factory=factory,
    )
    config = factory.calls[0][1]["config"]
    assert config.retries["max_attempts"] == 7
    assert config.retries["mode"] == "adaptive"
