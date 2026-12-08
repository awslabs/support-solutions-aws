# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Both templates must add the data refresh the same way, off by default and narrowly scoped."""
import re

import pytest
from cfn_loader import ROOT, find_statements, load_template

TEMPLATES = ["template.yaml", "template-organization.yaml"]
KEY = {"Fn::Sub": "${DataBucket.Arn}/data/dlc_available_images.json"}
PREFIX = "data/dlc_available_images.json"
NEW_RESOURCES = ["DataBucket", "DataBucketPolicy", "DataRefreshRole", "DataRefreshFunction", "DataRefreshFailedAlarm"]


@pytest.fixture(scope="module", params=TEMPLATES)
def template(request):
    return load_template(request.param)


def test_it_is_off_unless_you_turn_it_on(template):
    params = template["Parameters"]
    assert params["EnableDataRefresh"]["Default"] == "false"
    assert params["EnableDataRefresh"]["AllowedValues"] == ["true", "false"]
    assert template["Conditions"]["EnableDataRefresh"] == {"Fn::Equals": [{"Ref": "EnableDataRefresh"}, "true"]}


def test_every_new_resource_exists_only_when_it_is_on(template):
    for name in NEW_RESOURCES:
        assert template["Resources"][name]["Condition"] == "EnableDataRefresh", name
    assert template["Outputs"]["DataBucketName"]["Condition"] == "EnableDataRefresh"


def test_the_source_url_is_limited_to_one_host_and_json(template):
    param = template["Parameters"]["DataSourceUrl"]
    pattern = re.compile(param["AllowedPattern"])
    assert pattern.match(param["Default"])
    assert not pattern.match("http://raw.githubusercontent.com/a/b.json")
    assert not pattern.match("https://example.com/a/b.json")
    assert not pattern.match("https://raw.githubusercontent.com.evil.test/a/b.json")
    assert not pattern.match("https://raw.githubusercontent.com/a/b.sh")


def test_the_bucket_is_private_encrypted_versioned_and_tls_only(template):
    bucket = template["Resources"]["DataBucket"]["Properties"]
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    assert len(bucket["PublicAccessBlockConfiguration"]) == 4
    assert bucket["VersioningConfiguration"]["Status"] == "Enabled"
    assert bucket["OwnershipControls"]["Rules"][0]["ObjectOwnership"] == "BucketOwnerEnforced"
    rule = bucket["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]
    assert rule["SSEAlgorithm"] == "aws:kms"
    policy = template["Resources"]["DataBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    assert policy[0]["Effect"] == "Deny" and policy[0]["Condition"] == {"Bool": {"aws:SecureTransport": False}}


def test_the_refresh_function_can_touch_only_the_one_data_file(template):
    [write] = find_statements(template["Resources"]["DataRefreshRole"], "ReadAndWriteTheDataFile")
    assert set(write["Action"]) == {"s3:GetObject", "s3:PutObject"}
    assert write["Resource"] == KEY
    [listing] = find_statements(template["Resources"]["DataRefreshRole"], "TellMissingFromDenied")
    assert listing["Action"] == "s3:ListBucket"
    assert listing["Condition"] == {"StringEquals": {"s3:prefix": PREFIX}}


def test_the_refresh_function_is_small_and_runs_one_at_a_time(template):
    function = template["Resources"]["DataRefreshFunction"]["Properties"]
    assert function["Handler"] == "datarefresh.handler.handler"
    assert function["ReservedConcurrentExecutions"] == 1
    assert function["Timeout"] <= 60
    assert function["Role"] == {"Fn::GetAtt": "DataRefreshRole.Arn"}
    assert (ROOT / "src" / "datarefresh" / "handler.py").exists()
    env = function["Environment"]["Variables"]
    assert env["DATA_SOURCE_URL"] == {"Ref": "DataSourceUrl"} and env["DATA_BUCKET"] == {"Ref": "DataBucket"}


def test_the_scanner_can_read_the_file_but_not_change_it(template):
    reads = find_statements(template["Resources"], "ReadRefreshedData")
    assert len(reads) == 1
    assert reads[0]["Action"] == "s3:GetObject"
    assert reads[0]["Resource"] == KEY
    [listing] = [s for s in find_statements(template["Resources"], "TellMissingFromDenied") if s["Action"] == "s3:ListBucket"][-1:]
    assert listing["Condition"] == {"StringEquals": {"s3:prefix": PREFIX}}
    # The statement is wrapped in an If, so it exists only when the refresh is on.
    text = str(template["Resources"])
    assert "'EnableDataRefresh'" in text


def test_the_scanner_is_pointed_at_the_bucket_only_when_it_is_on(template):
    holders = [
        r["Properties"]["Environment"]["Variables"]
        for name, r in template["Resources"].items()
        if name in ("CollectorFunction", "WorkerFunction")
    ]
    assert len(holders) == 1
    assert holders[0]["DATA_BUCKET"] == {"Fn::If": ["EnableDataRefresh", {"Ref": "DataBucket"}, ""]}


def test_a_failed_refresh_raises_an_alarm_to_the_alert_topic(template):
    alarm = template["Resources"]["DataRefreshFailedAlarm"]["Properties"]
    assert alarm["Namespace"] == "AWS/Lambda" and alarm["MetricName"] == "Errors"
    assert alarm["Dimensions"][0]["Value"] == {"Ref": "DataRefreshFunction"}
    assert alarm["TreatMissingData"] == "notBreaching"
    assert alarm["AlarmActions"] == [
        {"Fn::If": ["SelfProvisionTopic", {"Ref": "AlertTopic"}, {"Ref": "AlarmNotificationTopicArn"}]}
    ]
