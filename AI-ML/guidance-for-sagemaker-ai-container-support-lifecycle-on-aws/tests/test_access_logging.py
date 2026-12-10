# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""S3 server access logging is off by default and complete when it is turned on.
With EnableAccessLogging set to true, every bucket the stack creates writes access logs to one
dedicated log bucket. That bucket blocks public access, requires TLS, is encrypted, expires its
objects, and accepts writes only from S3 log delivery for this stack's buckets in this account.
These tests run against both templates so the two cannot drift apart.
"""
import re

import pytest
from cfn_loader import load_template

TEMPLATES = ["template.yaml", "template-organization.yaml"]
LOG_BUCKET = "AccessLogBucket"


@pytest.fixture(scope="module", params=TEMPLATES)
def template(request):
    return load_template(request.param)


def _buckets(template):
    return {n: r for n, r in template["Resources"].items() if r["Type"] == "AWS::S3::Bucket"}


def _source_buckets(template):
    return {n: r for n, r in _buckets(template).items() if n != LOG_BUCKET}


def test_access_logging_is_off_by_default(template):
    parameter = template["Parameters"]["EnableAccessLogging"]
    assert parameter["Default"] == "false"
    assert parameter["AllowedValues"] == ["true", "false"]
    assert template["Conditions"]["EnableAccessLogging"] == {"Fn::Equals": [{"Ref": "EnableAccessLogging"}, "true"]}


def test_every_bucket_writes_its_access_logs_to_the_log_bucket(template):
    sources = _source_buckets(template)
    assert sources
    for name, bucket in sources.items():
        logging = bucket["Properties"]["LoggingConfiguration"]
        condition, enabled, disabled = logging["Fn::If"]
        assert condition == "EnableAccessLogging", name
        assert enabled["DestinationBucketName"] == {"Ref": LOG_BUCKET}, name
        assert enabled["LogFilePrefix"].endswith("/"), name
        assert disabled == {"Ref": "AWS::NoValue"}, name


def test_each_bucket_logs_under_its_own_prefix(template):
    prefixes = [b["Properties"]["LoggingConfiguration"]["Fn::If"][1]["LogFilePrefix"] for b in _source_buckets(template).values()]
    assert len(set(prefixes)) == len(prefixes)


def test_the_log_bucket_exists_only_when_logging_is_on(template):
    assert template["Resources"][LOG_BUCKET]["Condition"] == "EnableAccessLogging"
    assert template["Resources"]["AccessLogBucketPolicy"]["Condition"] == "EnableAccessLogging"


def test_the_log_bucket_is_private_encrypted_and_expires(template):
    props = template["Resources"][LOG_BUCKET]["Properties"]
    assert props["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }
    assert props["OwnershipControls"]["Rules"] == [{"ObjectOwnership": "BucketOwnerEnforced"}]
    # S3 delivers server access logs only to a bucket that uses SSE-S3.
    encryption = props["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]
    assert encryption == {"SSEAlgorithm": "AES256"}
    rule = props["LifecycleConfiguration"]["Rules"][0]
    assert rule["Status"] == "Enabled"
    assert rule["ExpirationInDays"] == {"Ref": "AccessLogRetentionDays"}
    assert rule["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == 7


def test_the_log_bucket_does_not_log_to_itself(template):
    assert "LoggingConfiguration" not in template["Resources"][LOG_BUCKET]["Properties"]


def test_retention_parameter_is_bounded(template):
    parameter = template["Parameters"]["AccessLogRetentionDays"]
    assert parameter["Default"] == 90
    assert parameter["MinValue"] == 1


def _statements(template):
    policy = template["Resources"]["AccessLogBucketPolicy"]["Properties"]
    assert policy["Bucket"] == {"Ref": LOG_BUCKET}
    return {s["Sid"]: s for s in policy["PolicyDocument"]["Statement"]}


def test_the_log_bucket_policy_requires_tls(template):
    deny = _statements(template)["DenyInsecureTransport"]
    assert deny["Effect"] == "Deny"
    assert deny["Condition"] == {"Bool": {"aws:SecureTransport": False}}


def test_only_s3_log_delivery_for_this_stacks_buckets_can_write(template):
    allow = _statements(template)["AllowS3ServerAccessLogDelivery"]
    assert allow["Principal"] == {"Service": "logging.s3.amazonaws.com"}
    assert allow["Action"] == "s3:PutObject"
    condition = allow["Condition"]
    assert condition["StringEquals"]["aws:SourceAccount"] == {"Ref": "AWS::AccountId"}
    allowed = {
        re.search(r"s3:::(eol-scanner-[a-z]+)-", entry["Fn::Sub"]).group(1)
        for entry in condition["ArnLike"]["aws:SourceArn"]
    }
    created = {
        re.search(r"(eol-scanner-[a-z]+)-", bucket["Properties"]["BucketName"]["Fn::Sub"]).group(1)
        for bucket in _source_buckets(template).values()
    }
    assert allowed == created


def test_no_statement_opens_the_log_bucket_to_everyone(template):
    for sid, statement in _statements(template).items():
        if statement["Effect"] == "Allow":
            assert statement["Principal"] not in ("*", {"AWS": "*"}), sid
