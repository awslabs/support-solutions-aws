# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Both deployment templates must deliver CloudWatch alarms to the alert topic.

CloudWatch alarms cannot publish to a topic encrypted with the AWS managed key
alias/aws/sns, so each template encrypts its own topic with a customer managed
key. These tests run against both templates so the two cannot drift apart.
"""

import pytest
from cfn_loader import find_statements, load_template

TEMPLATES = ["template.yaml", "template-organization.yaml"]


@pytest.fixture(scope="module", params=TEMPLATES)
def template(request):
    return load_template(request.param)


def test_alert_topic_uses_a_customer_managed_key(template):
    topic = template["Resources"]["AlertTopic"]["Properties"]
    assert topic["KmsMasterKeyId"] == {"Fn::GetAtt": "AlertTopicKey.Arn"}


def test_key_policy_lets_only_this_accounts_alarms_use_the_key(template):
    key = template["Resources"]["AlertTopicKey"]
    assert key["Condition"] == "SelfProvisionTopic"
    assert key["Properties"]["EnableKeyRotation"] is True
    statements = {s["Sid"]: s for s in key["Properties"]["KeyPolicy"]["Statement"]}
    cw = statements["AllowCloudWatchAlarmsInThisAccount"]
    assert cw["Principal"] == {"Service": "cloudwatch.amazonaws.com"}
    assert set(cw["Action"]) == {"kms:Decrypt", "kms:GenerateDataKey*"}
    assert cw["Condition"]["StringEquals"]["aws:SourceAccount"] == {"Ref": "AWS::AccountId"}
    assert "aws:SourceArn" in cw["Condition"]["ArnLike"]
    # No statement may open the key to every principal.
    for statement in statements.values():
        assert statement["Principal"] not in ("*", {"AWS": "*"})


def test_publisher_can_use_only_the_alert_topic_key(template):
    grants = find_statements(template["Resources"], "UseAlertTopicKey")
    assert len(grants) == 1
    grant = grants[0]
    assert grant["Effect"] == "Allow"
    assert set(grant["Action"]) == {"kms:Decrypt", "kms:GenerateDataKey*"}
    assert grant["Resource"] == {"Fn::GetAtt": "AlertTopicKey.Arn"}


def test_publisher_grant_exists_only_when_the_stack_creates_the_topic(template):
    # With a topic supplied by the user, the key does not exist, so the grant must not either.
    text = str(template["Resources"])
    assert "{'Fn::If': ['SelfProvisionTopic', {'Sid': 'UseAlertTopicKey'" in text


def test_dlq_alarm_notifies_the_alert_topic(template):
    alarm = template["Resources"]["DlqDepthAlarm"]["Properties"]
    assert alarm["AlarmActions"] == [
        {"Fn::If": ["SelfProvisionTopic", {"Ref": "AlertTopic"}, {"Ref": "AlarmNotificationTopicArn"}]}
    ]
