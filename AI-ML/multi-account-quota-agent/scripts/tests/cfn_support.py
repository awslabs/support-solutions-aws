# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Offline evaluation of the Multi-Account Quota Agent spoke and organization onboarding templates, shared by test_org_template.py and test_security_scope.py.

Needs PyYAML (a dependency of cfn-lint). It evaluates the CloudFormation intrinsic functions that the two templates use
(Ref, Fn::If, Fn::Sub, Fn::Equals, Fn::Not, Fn::And, Fn::Or, Fn::Split, Fn::Join, Fn::GetAtt, AWS::NoValue) and a small
subset of IAM trust-policy evaluation. Trust semantics on AWS are not tested here.
"""

import os
import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(os.environ.get("QS_REPO_ROOT", Path(__file__).resolve().parents[2]))
SPOKE = REPO / "spoke" / "multi-account-quota-agent-spoke.template.yaml"
ONBOARDING = REPO / "spoke" / "multi-account-quota-agent-org-onboarding.template.yaml"
sys.path.insert(0, str(REPO / "scripts"))

NO_VALUE = object()


# ---------------------------------------------------------------- loading and resolving

class CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "Ref":
        return {"Ref": value}
    if suffix == "Condition":
        return {"Condition": value}
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {"Fn::" + suffix: value}


CfnLoader.add_multi_constructor("!", _tag)


def parse_template(text: str) -> dict:
    return yaml.load(text, Loader=CfnLoader)


def load_template(path: Path) -> dict:
    return parse_template(path.read_text(encoding="utf-8"))


class Resolver:
    PSEUDO = {"AWS::Partition": "aws", "AWS::AccountId": "444455556666", "AWS::Region": "us-east-1"}

    def __init__(self, template: dict, overrides=None):
        self.template = template
        self.params = {
            name: spec["Default"] for name, spec in template.get("Parameters", {}).items() if "Default" in spec
        }
        self.params.update(overrides or {})
        for name in template.get("Parameters", {}):
            assert name in self.params, f"parameter {name} has no default and no override"
        for name in self.params:
            assert name in template.get("Parameters", {}), f"unknown parameter {name}"
        check_parameters(template, self.params)

    def condition(self, expr) -> bool:
        if isinstance(expr, str):
            return self.condition(self.template["Conditions"][expr])
        if "Condition" in expr:
            return self.condition(self.template["Conditions"][expr["Condition"]])
        if "Fn::Equals" in expr:
            left, right = (self.value(item) for item in expr["Fn::Equals"])
            return left == right
        if "Fn::Not" in expr:
            return not self.condition(expr["Fn::Not"][0])
        if "Fn::And" in expr:
            return all(self.condition(item) for item in expr["Fn::And"])
        if "Fn::Or" in expr:
            return any(self.condition(item) for item in expr["Fn::Or"])
        raise AssertionError(f"unsupported condition {expr}")

    def value(self, node):
        if isinstance(node, list):
            return [item for item in (self.value(x) for x in node) if item is not NO_VALUE]
        if not isinstance(node, dict):
            return node
        if len(node) == 1:
            (key, arg), = node.items()
            if key == "Ref":
                if arg == "AWS::NoValue":
                    return NO_VALUE
                if arg in self.PSEUDO:
                    return self.PSEUDO[arg]
                return self.params[arg]
            if key == "Fn::If":
                name, yes, no = arg
                return self.value(yes if self.condition(name) else no)
            if key == "Fn::Sub":
                assert isinstance(arg, str)
                return re.sub(r"\$\{([^}]+)\}", lambda m: str(self.value({"Ref": m.group(1)})), arg)
            if key == "Fn::Split":
                return self.value(arg[1]).split(arg[0])
            if key == "Fn::Join":
                return arg[0].join(self.value(arg[1]))
            if key == "Fn::GetAtt":
                return "<GetAtt:" + ".".join(arg) + ">"
            if key in ("Fn::Equals", "Fn::Not", "Fn::And", "Fn::Or"):
                return self.condition(node)
        out = {}
        for key, item in node.items():
            resolved = self.value(item)
            if resolved is not NO_VALUE:
                out[key] = resolved
        return out

    def resource(self, name: str):
        spec = self.template["Resources"][name]
        if "Condition" in spec and not self.condition(spec["Condition"]):
            return None
        return self.value(spec["Properties"])


def check_parameters(template: dict, params: dict) -> None:
    for name, spec in template.get("Parameters", {}).items():
        value = params[name]
        assert isinstance(value, str), name
        if "AllowedValues" in spec:
            assert value in spec["AllowedValues"], f"{name}={value!r} is not an allowed value"
        if "AllowedPattern" in spec:
            assert re.fullmatch(spec["AllowedPattern"], value), f"{name}={value!r} does not match its pattern"
        if "MinLength" in spec:
            assert len(value) >= spec["MinLength"], name
        if "MaxLength" in spec:
            assert len(value) <= spec["MaxLength"], name


def parameter_accepts(template: dict, name: str, value: str) -> bool:
    try:
        check_parameters({"Parameters": {name: template["Parameters"][name]}}, {name: value})
    except AssertionError:
        return False
    return True


# ---------------------------------------------------------------- trust evaluation

def _values(raw):
    return raw if isinstance(raw, list) else [raw]


def _arn_match(pattern: str, value: str) -> bool:
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), value) is not None


def trust_allows(document: dict, *, action: str, principal_arn: str, external_id=None, tag_keys=None) -> bool:
    """Whether a trust policy lets this caller perform this action. Unknown elements raise: nothing passes silently."""
    account = principal_arn.split(":")[4]
    context = {
        "sts:ExternalId": None if external_id is None else [external_id],
        "aws:PrincipalAccount": [account],
        "aws:PrincipalArn": [principal_arn],
        "aws:TagKeys": list(tag_keys or []),
    }
    for statement in document["Statement"]:
        assert statement["Effect"] == "Allow"
        assert set(statement) <= {"Sid", "Effect", "Principal", "Action", "Condition"}, statement
        if action not in _values(statement["Action"]):
            continue
        assert set(statement["Principal"]) == {"AWS"}
        principals = _values(statement["Principal"]["AWS"])
        if not any(p == principal_arn or p == f"arn:aws:iam::{account}:root" for p in principals):
            continue
        holds = True
        for operator, tests in statement.get("Condition", {}).items():
            for key, wanted in tests.items():
                assert key in context, f"unsupported condition key {key}"
                found = context[key]
                wanted = _values(wanted)
                if operator == "StringEquals":
                    holds &= found is not None and any(v in wanted for v in found)
                elif operator == "ArnEquals":
                    holds &= found is not None and any(_arn_match(w, v) for w in wanted for v in found)
                elif operator == "ForAllValues:StringEquals":
                    holds &= all(v in wanted for v in found)
                else:
                    raise AssertionError(f"unsupported operator {operator}")
        if holds:
            return True
    return False




# ---------------------------------------------------------------- fixtures shared by the tests

HUB = "111122223333"
AGENT = f"arn:aws:iam::{HUB}:role/MultiAccountQuotaAgentRole"
SCANNER = f"arn:aws:iam::{HUB}:role/MultiAccountQuotaAgentScannerRole"
OTHER_HUB_ROLE = f"arn:aws:iam::{HUB}:role/SomeOtherRole"
OTHER_ACCOUNT_AGENT = "arn:aws:iam::999988887777:role/MultiAccountQuotaAgentRole"
EXTERNAL_ID = "0123456789abcdef0123456789abcdef"
SPOKE_PARAMS = {
    "HubAccountId": HUB,
    "HubAgentRoleArn": AGENT,
    "HubScannerRoleArn": SCANNER,
    "ExternalId": EXTERNAL_ID,
}
ONBOARDING_PARAMS = dict(SPOKE_PARAMS, TargetOrganizationalUnitIds="ou-ab12-11111111,ou-ab12-22222222")
TAGS = ["qs-actor", "qs-correlation"]


def require_template(path: Path) -> Path:
    """Fail with the reason when a template is missing (a tree that does not hold the organization onboarding template yet)."""
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: the organization onboarding template is not in this tree")
    return path


def spoke_role(spoke, **overrides):
    return Resolver(spoke, dict(SPOKE_PARAMS, **overrides)).resource("SpokeRole")


def trust(spoke, **overrides):
    return spoke_role(spoke, **overrides)["AssumeRolePolicyDocument"]


def policy_statements(role: dict) -> list:
    return [s for policy in role.get("Policies", []) for s in policy["PolicyDocument"]["Statement"]]


def actions_of(statements) -> set:
    found = set()
    for statement in statements:
        assert statement["Effect"] == "Allow"
        found.update(_values(statement["Action"]))
    return found
