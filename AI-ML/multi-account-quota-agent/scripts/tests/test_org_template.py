# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Offline proof of the properties of the Multi-Account Quota Agent spoke template and the organization onboarding template.

The templates are resolved with the parameter values under test (conditions, Fn::If, Fn::Sub and the rest are evaluated by
cfn_support.py), so the proofs are about what CloudFormation would create, not about the text. Trust semantics on AWS are not
tested here: a check of the fleet trust shape was partly run on AWS (docs/ORGANIZATIONS.md, Security notes, says what was
not tested), not by this file. Needs PyYAML.
"""

import copy
import json
import re

import pytest

import doclint
from cfn_support import (AGENT, EXTERNAL_ID, HUB, ONBOARDING, ONBOARDING_PARAMS, OTHER_ACCOUNT_AGENT, OTHER_HUB_ROLE, REPO, SCANNER, SPOKE,
                         SPOKE_PARAMS, TAGS, Resolver, load_template, parameter_accepts, policy_statements, require_template, spoke_role,
                         trust, trust_allows)

@pytest.fixture(scope="module")
def spoke():
    return load_template(require_template(SPOKE))


@pytest.fixture(scope="module")
def onboarding():
    return load_template(require_template(ONBOARDING))


# ---------------------------------------------------------------- the default spoke keeps the trust and the permissions of the plain spoke template

TODAY_TRUST = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "AssumeWithExternalId",
            "Effect": "Allow",
            "Principal": {"AWS": [AGENT, SCANNER]},
            "Action": "sts:AssumeRole",
            "Condition": {"StringEquals": {"sts:ExternalId": EXTERNAL_ID, "aws:PrincipalAccount": HUB}},
        },
        {
            "Sid": "AllowMultiAccountQuotaAgentSessionTags",
            "Effect": "Allow",
            "Principal": {"AWS": [AGENT, SCANNER]},
            "Action": "sts:TagSession",
            "Condition": {
                "StringEquals": {"aws:PrincipalAccount": HUB},
                "ForAllValues:StringEquals": {"aws:TagKeys": TAGS},
            },
        },
    ],
}

TODAY_POLICY_SIDS = [
    "ServiceQuotasRead",
    "CloudWatchRead",
    "ResourceCountsForWhatIf",
    "CloudTrailLookup",
    "ThrottleEventQueries",
    "TrustedAdvisorServiceLimits",
]


def test_default_trust_equals_todays(spoke):
    assert trust(spoke) == TODAY_TRUST


def test_default_trust_without_scanner_equals_todays(spoke):
    document = trust(spoke, HubScannerRoleArn="")
    expected = copy.deepcopy(TODAY_TRUST)
    for statement in expected["Statement"]:
        statement["Principal"]["AWS"] = [AGENT]
    assert document == expected


def test_default_policy_and_role_properties_are_todays(spoke):
    role = spoke_role(spoke)
    assert [s["Sid"] for s in policy_statements(role)] == TODAY_POLICY_SIDS
    assert [p["PolicyName"] for p in role["Policies"]] == ["MultiAccountQuotaAgentReadOnly"]
    assert role["RoleName"] == "MultiAccountQuotaAgentSpokeRole" and role["MaxSessionDuration"] == 3600
    assert role["Tags"] == [{"Key": "Project", "Value": "MultiAccountQuotaAgent"}]
    by_sid = {s["Sid"]: s for s in policy_statements(role)}
    assert by_sid["CloudTrailLookup"]["Action"] == "cloudtrail:LookupEvents"
    assert by_sid["ThrottleEventQueries"]["Action"] == [
        "logs:DescribeLogGroups", "logs:StartQuery", "logs:GetQueryResults", "logs:StopQuery"]
    assert "RequestQuotaIncrease" not in by_sid


def test_default_trust_mode_is_role_arn_and_only_two_values_exist(spoke):
    spec = spoke["Parameters"]["TrustMode"]
    assert spec["Default"] == "RoleArn" and spec["AllowedValues"] == ["RoleArn", "PrincipalArnCondition"]
    assert spoke["Conditions"]["TrustByPrincipalArn"] == {"Fn::Equals": [{"Ref": "TrustMode"}, "PrincipalArnCondition"]}
    assert "TrustHubScanner" in spoke["Conditions"]  # the CDK spoke demo edits this condition by name


def test_principal_arn_condition_mode_shape(spoke):
    document = trust(spoke, TrustMode="PrincipalArnCondition")
    assume, tagging = document["Statement"]
    root = {"AWS": f"arn:aws:iam::{HUB}:root"}
    assert (assume["Sid"], assume["Principal"], assume["Action"]) == ("AssumeWithExternalId", root, "sts:AssumeRole")
    assert assume["Condition"] == {
        "StringEquals": {"sts:ExternalId": EXTERNAL_ID, "aws:PrincipalAccount": HUB},
        "ArnEquals": {"aws:PrincipalArn": [AGENT, SCANNER]},
    }
    assert (tagging["Sid"], tagging["Principal"], tagging["Action"]) == ("AllowMultiAccountQuotaAgentSessionTags", root, "sts:TagSession")
    assert tagging["Condition"] == {
        "StringEquals": {"aws:PrincipalAccount": HUB},
        "ArnEquals": {"aws:PrincipalArn": [AGENT, SCANNER]},
        "ForAllValues:StringEquals": {"aws:TagKeys": TAGS},
    }
    assert "sts:ExternalId" not in json.dumps(tagging)  # sts:ExternalId is evaluated for AssumeRole only


def test_principal_arn_condition_mode_without_scanner_lists_only_the_agent(spoke):
    document = trust(spoke, TrustMode="PrincipalArnCondition", HubScannerRoleArn="")
    for statement in document["Statement"]:
        assert statement["Condition"]["ArnEquals"]["aws:PrincipalArn"] == [AGENT]


# ---------------------------------------------------------------- trust evaluator, both modes

MODES = ["RoleArn", "PrincipalArnCondition"]


@pytest.mark.parametrize("mode", MODES)
def test_trust_allows_the_two_hub_roles_with_the_right_external_id(spoke, mode):
    document = trust(spoke, TrustMode=mode)
    for caller in (AGENT, SCANNER):
        assert trust_allows(document, action="sts:AssumeRole", principal_arn=caller, external_id=EXTERNAL_ID)


@pytest.mark.parametrize("mode", MODES)
def test_trust_denies_everyone_else(spoke, mode):
    document = trust(spoke, TrustMode=mode)
    denied = [
        dict(principal_arn=AGENT, external_id="wrong-external-id-0123456789"),
        dict(principal_arn=AGENT, external_id=None),
        dict(principal_arn=OTHER_HUB_ROLE, external_id=EXTERNAL_ID),
        dict(principal_arn=OTHER_ACCOUNT_AGENT, external_id=EXTERNAL_ID),
    ]
    for case in denied:
        assert not trust_allows(document, action="sts:AssumeRole", **case), case


@pytest.mark.parametrize("mode", MODES)
def test_trust_without_scanner_denies_the_scanner(spoke, mode):
    document = trust(spoke, TrustMode=mode, HubScannerRoleArn="")
    assert trust_allows(document, action="sts:AssumeRole", principal_arn=AGENT, external_id=EXTERNAL_ID)
    assert not trust_allows(document, action="sts:AssumeRole", principal_arn=SCANNER, external_id=EXTERNAL_ID)


@pytest.mark.parametrize("mode", MODES)
def test_tag_session_only_with_the_two_tag_keys(spoke, mode):
    document = trust(spoke, TrustMode=mode)
    for caller in (AGENT, SCANNER):
        assert trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=TAGS)
        assert trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=["qs-actor"])
        assert not trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=TAGS + ["other"])
        assert not trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=["other"])
    assert not trust_allows(document, action="sts:TagSession", principal_arn=OTHER_HUB_ROLE, tag_keys=TAGS)
    assert not trust_allows(document, action="sts:TagSession", principal_arn=OTHER_ACCOUNT_AGENT, tag_keys=TAGS)


def test_the_evaluator_itself_rejects_what_it_cannot_judge(spoke):
    bad = copy.deepcopy(trust(spoke))
    bad["Statement"][0]["Condition"]["Bool"] = {"aws:SecureTransport": "true"}
    with pytest.raises(AssertionError):
        trust_allows(bad, action="sts:AssumeRole", principal_arn=AGENT, external_id=EXTERNAL_ID)


# ---------------------------------------------------------------- diagnostic reads and read-only actions

DIAGNOSTIC_SIDS = {"CloudTrailLookup", "ThrottleEventQueries"}


def test_diagnostic_switches_default_on_and_remove_exactly_the_two_statements(spoke):
    for name in ("EnableLogsInsights", "EnableCloudTrailLookup"):
        assert spoke["Parameters"][name]["Default"] == "true"
        assert spoke["Parameters"][name]["AllowedValues"] == ["true", "false"]
    full = [s["Sid"] for s in policy_statements(spoke_role(spoke))]
    off = [s["Sid"] for s in policy_statements(spoke_role(spoke, EnableLogsInsights="false", EnableCloudTrailLookup="false"))]
    assert off == [sid for sid in full if sid not in DIAGNOSTIC_SIDS]
    only_logs_off = [s["Sid"] for s in policy_statements(spoke_role(spoke, EnableLogsInsights="false"))]
    assert only_logs_off == [sid for sid in full if sid != "ThrottleEventQueries"]
    only_trail_off = [s["Sid"] for s in policy_statements(spoke_role(spoke, EnableCloudTrailLookup="false"))]
    assert only_trail_off == [sid for sid in full if sid != "CloudTrailLookup"]


def test_the_stackset_never_enables_increase_requests(onboarding):
    parameters = stackset_parameters(onboarding)
    assert parameters["AllowIncreaseRequests"] == "false"
    assert "AllowIncreaseRequests" not in onboarding["Parameters"]


# ---------------------------------------------------------------- the onboarding template

def stackset_parameters(onboarding, **overrides) -> dict:
    stack_set = Resolver(onboarding, dict(ONBOARDING_PARAMS, **overrides)).resource("SpokeStackSet")
    return {item["ParameterKey"]: item["ParameterValue"] for item in stack_set["Parameters"]}


def test_parameters_of_the_onboarding_template(onboarding):
    assert list(onboarding["Parameters"]) == [
        "DeployedIn", "HubAccountId", "HubAgentRoleArn", "HubScannerRoleArn", "ExternalId", "CreateOrgReaderRole",
        "CreateSpokeStackSet", "EnableDiagnosticReads", "TargetOrganizationalUnitIds", "SpokeRegion", "StackSetName",
        "EnableTrustedAdvisor",
    ]
    p = onboarding["Parameters"]
    assert p["DeployedIn"]["AllowedValues"] == ["ManagementAccount", "DelegatedAdmin"]
    assert p["ExternalId"]["NoEcho"] is True and (p["ExternalId"]["MinLength"], p["ExternalId"]["MaxLength"]) == (16, 1224)
    assert p["EnableDiagnosticReads"]["Default"] == "false" and p["EnableDiagnosticReads"]["AllowedValues"] == ["true", "false"]
    assert p["CreateOrgReaderRole"]["Default"] == "true" and p["CreateSpokeStackSet"]["Default"] == "true"
    assert p["TargetOrganizationalUnitIds"]["Default"] == "" and p["SpokeRegion"]["Default"] == "us-east-1"
    assert p["StackSetName"]["Default"] == "MultiAccountQuotaAgent-Spoke" and p["EnableTrustedAdvisor"]["Default"] == "true"
    # No role-name parameters, no rotation parameter, no increase switch.
    forbidden = {"AllowIncreaseRequests", "ExternalIdNext", "SpokeRoleName", "OrgReaderRoleName", "MemberRoleName"}
    assert not forbidden & set(p)
    groups = [name for group in onboarding["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"] for name in group["Parameters"]]
    assert sorted(groups) == sorted(p)  # every parameter in exactly one console group


def test_onboarding_parameters_share_the_spoke_patterns(spoke, onboarding):
    for name in ("HubAccountId", "HubAgentRoleArn", "ExternalId"):
        for key in ("AllowedPattern", "MinLength", "MaxLength", "NoEcho"):
            assert onboarding["Parameters"][name].get(key) == spoke["Parameters"][name].get(key), (name, key)
    assert onboarding["Parameters"]["HubScannerRoleArn"]["AllowedPattern"] == spoke["Parameters"]["HubAgentRoleArn"]["AllowedPattern"]
    assert "Default" not in onboarding["Parameters"]["HubScannerRoleArn"]  # required in the fleet rollout


@pytest.mark.parametrize(
    "value,accepted",
    [
        ("", True),
        ("ou-ab12-11111111", True),
        ("r-ab12", True),
        ("ou-ab12-11111111,ou-cd34-22222222,r-ab12", True),
        ("ou-ab12-11111111,", False),
        ("ou-ab12-11111111, ou-cd34-22222222", False),
        ("o-abcdefghij", False),
        ("*", False),
        ("ou-AB12-11111111", False),
    ],
)
def test_target_organizational_units_pattern(onboarding, value, accepted):
    assert parameter_accepts(onboarding, "TargetOrganizationalUnitIds", value) is accepted


def test_no_transform_no_nested_stack_and_a_small_body(onboarding):
    assert "Transform" not in onboarding
    types = {spec["Type"] for spec in onboarding["Resources"].values()}
    assert types == {"AWS::IAM::Role", "AWS::CloudFormation::StackSet"}
    body = onboarding["Resources"]["SpokeStackSet"]["Properties"]["TemplateBody"]
    assert len(body.encode("utf-8")) <= 40_000
    assert len(ONBOARDING.read_bytes()) <= 51_200
    assert not re.search(r"^Transform:", body, re.M)


def test_inline_body_equals_the_spoke_file(onboarding):
    body = onboarding["Resources"]["SpokeStackSet"]["Properties"]["TemplateBody"]
    assert body == SPOKE.read_text(encoding="utf-8")  # what CloudFormation receives
    import sync_org_template

    assert sync_org_template.main(["--check"]) == 0


def test_sync_script_detects_and_repairs_a_difference(tmp_path):
    import sync_org_template

    spoke = tmp_path / "spoke.yaml"
    onboarding = tmp_path / "onboarding.yaml"
    spoke.write_text(SPOKE.read_text(encoding="utf-8"), encoding="utf-8")
    onboarding.write_text(ONBOARDING.read_text(encoding="utf-8"), encoding="utf-8")
    args = ["--spoke", str(spoke), "--onboarding", str(onboarding)]
    assert sync_org_template.main(args + ["--check"]) == 0
    spoke.write_text(spoke.read_text(encoding="utf-8") + "# trailing comment\n", encoding="utf-8")
    assert sync_org_template.main(args + ["--check"]) == 1
    assert sync_org_template.main(args) == 0
    assert sync_org_template.main(args + ["--check"]) == 0
    assert onboarding.read_text(encoding="utf-8").count("# trailing comment") == 1
    assert onboarding.read_text(encoding="utf-8").endswith("Value: !GetAtt OrgReaderRole.Arn\n")
    assert sync_org_template.main(args) == 0  # idempotent


def test_sync_script_refuses_a_transform_and_a_missing_marker(tmp_path):
    import sync_org_template

    spoke = tmp_path / "spoke.yaml"
    onboarding = tmp_path / "onboarding.yaml"
    spoke.write_text("Transform: AWS::Serverless-2016-10-31\nResources: {}\n", encoding="utf-8")
    onboarding.write_text(ONBOARDING.read_text(encoding="utf-8"), encoding="utf-8")
    assert sync_org_template.main(["--spoke", str(spoke), "--onboarding", str(onboarding)]) == 2
    spoke.write_text("Resources: {}\n", encoding="utf-8")
    onboarding.write_text("Resources: {}\n", encoding="utf-8")
    assert sync_org_template.main(["--spoke", str(spoke), "--onboarding", str(onboarding)]) == 2


def test_stackset_properties(onboarding):
    resolver = Resolver(onboarding, ONBOARDING_PARAMS)
    stack_set = resolver.resource("SpokeStackSet")
    assert stack_set["PermissionModel"] == "SERVICE_MANAGED"
    assert stack_set["CallAs"] == "SELF"
    assert Resolver(onboarding, dict(ONBOARDING_PARAMS, DeployedIn="DelegatedAdmin")).resource("SpokeStackSet")["CallAs"] == "DELEGATED_ADMIN"
    assert stack_set["AutoDeployment"] == {"Enabled": True, "RetainStacksOnAccountRemoval": False}
    assert stack_set["ManagedExecution"] == {"Active": True}
    assert stack_set["Capabilities"] == ["CAPABILITY_NAMED_IAM"]
    assert stack_set["OperationPreferences"] == {
        "RegionConcurrencyType": "PARALLEL", "FailureTolerancePercentage": 10, "MaxConcurrentPercentage": 25}
    assert stack_set["StackSetName"] == "MultiAccountQuotaAgent-Spoke"
    assert not {"AdministrationRoleARN", "ExecutionRoleName", "TemplateURL"} & set(stack_set)
    # One Region: IAM roles are global, a second Region would collide on the fixed role name.
    assert stack_set["StackInstancesGroup"] == [
        {"Regions": ["us-east-1"], "DeploymentTargets": {"OrganizationalUnitIds": ["ou-ab12-11111111", "ou-ab12-22222222"]}}
    ]
    assert len(stack_set["TemplateBody"].encode("utf-8")) <= 40_000


def test_stackset_exists_only_with_target_units_and_the_switch(onboarding):
    assert Resolver(onboarding, dict(ONBOARDING_PARAMS, TargetOrganizationalUnitIds="")).resource("SpokeStackSet") is None
    assert Resolver(onboarding, dict(ONBOARDING_PARAMS, CreateSpokeStackSet="false")).resource("SpokeStackSet") is None
    assert Resolver(onboarding, dict(ONBOARDING_PARAMS, CreateOrgReaderRole="false")).resource("OrgReaderRole") is None
    assert Resolver(onboarding, ONBOARDING_PARAMS).resource("OrgReaderRole") is not None
    root = Resolver(onboarding, dict(ONBOARDING_PARAMS, TargetOrganizationalUnitIds="r-ab12")).resource("SpokeStackSet")
    assert root["StackInstancesGroup"][0]["DeploymentTargets"]["OrganizationalUnitIds"] == ["r-ab12"]


def test_fleet_stackset_parameters_disable_diagnostic_reads(spoke, onboarding):
    parameters = stackset_parameters(onboarding)
    assert parameters["EnableLogsInsights"] == "false" and parameters["EnableCloudTrailLookup"] == "false"
    on = stackset_parameters(onboarding, EnableDiagnosticReads="true")
    assert on["EnableLogsInsights"] == "true" and on["EnableCloudTrailLookup"] == "true"
    # What a member account gets: the spoke template resolved with exactly the parameters the StackSet passes.
    member = Resolver(spoke, parameters).resource("SpokeRole")
    assert not DIAGNOSTIC_SIDS & {s["Sid"] for s in policy_statements(member)}
    member_on = Resolver(spoke, on).resource("SpokeRole")
    assert DIAGNOSTIC_SIDS <= {s["Sid"] for s in policy_statements(member_on)}


def test_stackset_passes_the_fleet_trust_and_every_required_spoke_parameter(spoke, onboarding):
    parameters = stackset_parameters(onboarding)
    assert parameters["TrustMode"] == "PrincipalArnCondition"
    assert set(parameters) <= set(spoke["Parameters"])
    required = {name for name, spec in spoke["Parameters"].items() if "Default" not in spec}
    assert required <= set(parameters)
    assert parameters["HubScannerRoleArn"] == SCANNER and parameters["ExternalId"] == EXTERNAL_ID
    # The member role is the spoke default, never a parameter of the fleet rollout.
    assert "SpokeRoleName" not in parameters and spoke["Parameters"]["SpokeRoleName"]["Default"] == "MultiAccountQuotaAgentSpokeRole"
    member = Resolver(spoke, parameters).resource("SpokeRole")
    assert member["RoleName"] == "MultiAccountQuotaAgentSpokeRole"
    for caller in (AGENT, SCANNER):
        assert trust_allows(member["AssumeRolePolicyDocument"], action="sts:AssumeRole", principal_arn=caller, external_id=EXTERNAL_ID)
    assert not trust_allows(member["AssumeRolePolicyDocument"], action="sts:AssumeRole", principal_arn=OTHER_HUB_ROLE, external_id=EXTERNAL_ID)
    assert "RequestQuotaIncrease" not in {s["Sid"] for s in policy_statements(member)}


def test_reader_role(onboarding):
    role = Resolver(onboarding, ONBOARDING_PARAMS).resource("OrgReaderRole")
    assert role["RoleName"] == "MultiAccountQuotaAgentOrgReaderRole" and role["MaxSessionDuration"] == 3600
    assert role["Tags"] == [{"Key": "Project", "Value": "MultiAccountQuotaAgent"}]
    [policy] = role["Policies"]
    assert policy["PolicyName"] == "MultiAccountQuotaAgentOrganizationsRead"
    [statement] = policy["PolicyDocument"]["Statement"]
    assert statement["Sid"] == "OrganizationsReadOnly" and statement["Resource"] == "*"
    # Exactly the six operations the hub calls (accounts/org_discovery.py); ListChildren, ListParents and DescribeAccount are not granted.
    assert statement["Action"] == [
        "organizations:DescribeOrganization", "organizations:ListRoots", "organizations:ListOrganizationalUnitsForParent",
        "organizations:DescribeOrganizationalUnit", "organizations:ListAccounts", "organizations:ListAccountsForParent",
    ]
    assert not {"organizations:ListChildren", "organizations:ListParents", "organizations:DescribeAccount"} & set(statement["Action"])
    document = role["AssumeRolePolicyDocument"]
    for caller in (AGENT, SCANNER):
        assert trust_allows(document, action="sts:AssumeRole", principal_arn=caller, external_id=EXTERNAL_ID)
        assert trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=TAGS)
        assert not trust_allows(document, action="sts:TagSession", principal_arn=caller, tag_keys=TAGS + ["other"])
    for denied in (dict(principal_arn=AGENT, external_id="wrong-external-id-0123456789"), dict(principal_arn=AGENT, external_id=None),
                   dict(principal_arn=OTHER_HUB_ROLE, external_id=EXTERNAL_ID), dict(principal_arn=OTHER_ACCOUNT_AGENT, external_id=EXTERNAL_ID)):
        assert not trust_allows(document, action="sts:AssumeRole", **denied), denied


def test_role_names_equal_hub_constants(spoke, onboarding):
    settings = (REPO / "source/lambda/services/quotaAgent/src/settings.py").read_text(encoding="utf-8")
    constants = (REPO / "source/resources/lib/agent-policies.ts").read_text(encoding="utf-8")
    reader = re.search(r"'ORG_READER_ROLE_NAME': \('([^']+)'", settings).group(1)
    member = re.search(r"'SPOKE_ROLE_NAME': \('([^']+)'", settings).group(1)
    assert re.search(r'export const SPOKE_ROLE_NAME = "%s";' % re.escape(member), constants)
    assert onboarding["Resources"]["OrgReaderRole"]["Properties"]["RoleName"] == reader == "MultiAccountQuotaAgentOrgReaderRole"
    assert spoke["Parameters"]["SpokeRoleName"]["Default"] == member == "MultiAccountQuotaAgentSpokeRole"


def test_every_output_and_the_trusted_access_commands_are_documented_in_the_template_comments():
    """The comment block above the template is what a reader of the file sees first: each output is named there with the
    condition that makes it appear, and the two trusted-access commands are spelled out."""
    header = require_template(ONBOARDING).read_text(encoding="utf-8").split("AWSTemplateFormatVersion", 1)[0]
    outputs = load_template(require_template(ONBOARDING))["Outputs"]
    for name in outputs:
        assert re.search(r"^#\s+%s\s+\S" % re.escape(name), header, re.MULTILINE), name
    assert "CreateOrgReaderRole is true" in header and "CreateSpokeStackSet is true" in header
    assert "aws cloudformation describe-organizations-access" in header
    assert "aws cloudformation activate-organizations-access" in header


def test_the_template_comments_do_not_state_unverified_aws_behaviour_as_fact():
    """What was seen on one deployment is worded as an observation, and what was not run is worded as designed."""
    header = require_template(ONBOARDING).read_text(encoding="utf-8").split("AWSTemplateFormatVersion", 1)[0]
    flat = " ".join(line.lstrip("# ").strip() for line in header.splitlines())
    assert "AWS does not document that CloudFormation hides it" in flat
    assert "masked" not in flat                     # no result of a check on AWS is stated in a comment
    assert "has not been run on AWS" in flat       # the StackSet from a delegated administrator


def test_outputs_and_conditions(onboarding):
    assert set(onboarding["Outputs"]) == {"StackSetName", "OrgReaderRoleArn"}
    assert onboarding["Outputs"]["StackSetName"]["Condition"] == "MakeStackSet"
    assert onboarding["Outputs"]["OrgReaderRoleArn"]["Condition"] == "MakeReader"
    assert set(onboarding["Conditions"]) == {"IsDelegatedAdmin", "MakeReader", "MakeStackSet"}


def test_no_forbidden_characters_in_the_templates():
    for path in (SPOKE, ONBOARDING, REPO / "scripts" / "sync_org_template.py"):
        text = path.read_text(encoding="utf-8")
        assert all(ord(c) < 128 for c in text), path
        assert [p for p in doclint.style_problems(text, path.name) if "non-inclusive" in p] == []
