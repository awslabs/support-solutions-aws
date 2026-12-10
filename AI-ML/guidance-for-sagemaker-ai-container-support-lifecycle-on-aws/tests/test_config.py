# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from src.collector.config import Settings


def test_defaults_single_account():
    s = Settings.from_env({})
    assert s.regions == ("us-east-1",)
    assert s.spoke_role_arns == ()
    assert s.scan_self is True
    assert s.metadata_max_age_days == 30
    assert s.alert_lead_days == 90


def test_regions_and_spokes_parsed():
    s = Settings.from_env(
        {
            "SCAN_REGIONS": "us-east-1, eu-west-1",
            "SPOKE_ROLE_ARNS": "arn:aws:iam::123456789012:role/eol-spoke,arn:aws:iam::111111111111:role/eol-spoke",
            "EXTERNAL_ID": "xid",
        }
    )
    assert s.regions == ("us-east-1", "eu-west-1")
    assert len(s.spoke_role_arns) == 2
    assert s.external_id == "xid"
    # spokes present -> self scanning defaults off
    assert s.scan_self is False


def test_scan_self_override():
    s = Settings.from_env({"SPOKE_ROLE_ARNS": "arn:aws:iam::123456789012:role/x", "SCAN_SELF": "true"})
    assert s.scan_self is True


def test_scan_self_auto_follows_spokes():
    spoke = "arn:aws:iam::123456789012:role/x"
    assert Settings.from_env({"SCAN_SELF": "auto"}).scan_self is True
    assert Settings.from_env({"SCAN_SELF": "auto", "SPOKE_ROLE_ARNS": spoke}).scan_self is False
    assert Settings.from_env({"SCAN_SELF": "", "SPOKE_ROLE_ARNS": spoke}).scan_self is False
    assert Settings.from_env({"SCAN_SELF": "false"}).scan_self is False
    assert Settings.from_env({"SCAN_SELF": " TRUE ", "SPOKE_ROLE_ARNS": spoke}).scan_self is True


def test_retry_defaults_and_override():
    assert Settings.from_env({}).max_retry_attempts == 5
    assert Settings.from_env({}).retry_mode == "standard"
    s = Settings.from_env({"MAX_RETRY_ATTEMPTS": "8", "RETRY_MODE": "adaptive"})
    assert s.max_retry_attempts == 8
    assert s.retry_mode == "adaptive"


def test_max_concurrent_targets_default_override_and_floor():
    assert Settings.from_env({}).max_concurrent_targets == 8
    assert Settings.from_env({"MAX_CONCURRENT_TARGETS": "16"}).max_concurrent_targets == 16
    assert Settings.from_env({"MAX_CONCURRENT_TARGETS": "0"}).max_concurrent_targets == 1


def test_fanout_limits_default_override_and_bounds():
    s = Settings.from_env({})
    assert s.fanout_max_concurrency == 40
    assert s.fanout_tolerated_failure_percentage == 100
    s = Settings.from_env(
        {"FANOUT_MAX_CONCURRENCY": "12", "FANOUT_TOLERATED_FAILURE_PERCENTAGE": "25"}
    )
    assert s.fanout_max_concurrency == 12
    assert s.fanout_tolerated_failure_percentage == 25
    # Out-of-range values are clamped, never passed to the state machine as-is.
    s = Settings.from_env(
        {"FANOUT_MAX_CONCURRENCY": "0", "FANOUT_TOLERATED_FAILURE_PERCENTAGE": "250"}
    )
    assert s.fanout_max_concurrency == 1
    assert s.fanout_tolerated_failure_percentage == 100
    assert Settings.from_env({"FANOUT_TOLERATED_FAILURE_PERCENTAGE": "-5"}).fanout_tolerated_failure_percentage == 0
