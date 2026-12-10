# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The spoke role can require that its caller belongs to your AWS Organization."""
import pytest
from cfn_loader import load_template


@pytest.fixture(scope="module")
def template():
    return load_template("deployment/spoke-role.yaml")


def _condition(template):
    statement = template["Resources"]["SpokeRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
    return statement["Condition"]["StringEquals"]


def test_the_trust_always_requires_the_hub_role_and_the_external_id(template):
    statement = template["Resources"]["SpokeRole"]["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
    assert statement["Principal"] == {"AWS": {"Ref": "HubCollectorRoleArn"}}
    branches = _condition(template)["Fn::If"]
    for branch in branches[1:]:
        assert branch["sts:ExternalId"] == {"Ref": "ExternalId"}


def test_the_organization_condition_applies_only_when_an_organization_id_is_given(template):
    condition, with_org, without_org = _condition(template)["Fn::If"]
    assert condition == "RequireOrganization"
    assert with_org["aws:PrincipalOrgID"] == {"Ref": "OrganizationId"}
    assert "aws:PrincipalOrgID" not in without_org
    assert template["Conditions"]["RequireOrganization"] == {"Fn::Not": [{"Fn::Equals": [{"Ref": "OrganizationId"}, ""]}]}


def test_the_parameter_is_optional_and_must_look_like_an_organization_id(template):
    param = template["Parameters"]["OrganizationId"]
    assert param["Default"] == ""
    assert param["AllowedPattern"] == "^(o-[a-z0-9]{10,32})?$"
