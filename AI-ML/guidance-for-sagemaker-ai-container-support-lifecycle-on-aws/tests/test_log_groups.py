# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every Lambda function logs to a log group that the stack owns and expires.
A function with no log group of its own gets one created by Lambda that never expires. These tests run
against both templates so no function is added without a retention period.
"""
import pytest
from cfn_loader import load_template
TEMPLATES = ["template.yaml", "template-organization.yaml"]
@pytest.fixture(scope="module", params=TEMPLATES)
def template(request):
    return load_template(request.param)
def _functions(template):
    return {n: r for n, r in template["Resources"].items() if r["Type"] == "AWS::Serverless::Function"}
def test_every_function_writes_to_a_log_group_in_the_stack(template):
    functions = _functions(template)
    assert functions
    for name, fn in functions.items():
        ref = fn["Properties"]["LoggingConfig"]["LogGroup"]
        group = template["Resources"][ref["Ref"]]
        assert group["Type"] == "AWS::Logs::LogGroup", name
        # The group is created together with the function, so a function that is
        # optional has an optional group.
        assert group.get("Condition") == fn.get("Condition"), name
def test_log_groups_expire_by_the_retention_parameter(template):
    parameter = template["Parameters"]["LogRetentionDays"]
    assert parameter["Default"] == 365
    assert 3653 in parameter["AllowedValues"] and 0 not in parameter["AllowedValues"]
    groups = {n: r for n, r in template["Resources"].items() if r["Type"] == "AWS::Logs::LogGroup"}
    assert len(groups) == len(_functions(template))
    for name, group in groups.items():
        assert group["Properties"]["RetentionInDays"] == {"Ref": "LogRetentionDays"}, name
def test_log_group_names_do_not_collide_with_the_groups_lambda_creates(template):
    # CloudFormation cannot create a group that already exists, and an earlier
    # version of the stack left /aws/lambda/<function> groups behind.
    for name, resource in template["Resources"].items():
        if resource["Type"] == "AWS::Logs::LogGroup":
            assert resource["Properties"]["LogGroupName"].startswith("/eol-scanner/"), name
