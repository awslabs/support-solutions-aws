# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Security claims of the published documents: the spoke and onboarding templates allow read actions only, docs/PERMISSIONS.md lists every
policy statement, and every claim of docs/SECURITY_SCOPE.md names a test that exists."""

import itertools
import re

import pytest

from cfn_support import (ONBOARDING, ONBOARDING_PARAMS, REPO, SPOKE, Resolver, _values, actions_of, load_template, parameter_accepts, policy_statements,
                         require_template, spoke_role)
from docs_support import ROOT, require_file, section, table_rows
from qs_verify.framework import REGISTRY

READ_VERB = re.compile(r"^[a-z0-9-]+:(Get|List|Describe|Lookup)[A-Za-z*]*$")
# Start and stop of a read-only Logs Insights query: they create no resource and change no data.
READ_ONLY_EXCEPTIONS = {"logs:StartQuery", "logs:StopQuery"}
INCREASE = "servicequotas:RequestServiceQuotaIncrease"


@pytest.fixture(scope="module")
def spoke():
    return load_template(require_template(SPOKE))


@pytest.fixture(scope="module")
def onboarding():
    return load_template(require_template(ONBOARDING))


def test_spoke_templates_allow_only_read_actions(spoke, onboarding):
    """Resolved for every combination of the four switches: no write action, except the opt-in quota increase when its switch is on."""
    toggles = ["AllowIncreaseRequests", "EnableTrustedAdvisor", "EnableLogsInsights", "EnableCloudTrailLookup"]
    for combo in itertools.product(["true", "false"], repeat=len(toggles)):
        overrides = dict(zip(toggles, combo))
        found = actions_of(policy_statements(spoke_role(spoke, **overrides)))
        write = {a for a in found if not READ_VERB.match(a) and a not in READ_ONLY_EXCEPTIONS}
        assert write == ({INCREASE} if overrides["AllowIncreaseRequests"] == "true" else set()), overrides
    for diagnostic in ("true", "false"):
        role = Resolver(onboarding, dict(ONBOARDING_PARAMS, EnableDiagnosticReads=diagnostic)).resource("OrgReaderRole")
        found = actions_of(policy_statements(role))
        assert found and all(re.match(r"^organizations:(Describe|List)[A-Za-z]+$", a) for a in found), found


def test_the_fleet_rollout_reaches_no_write_action(spoke, onboarding):
    """The StackSet passes AllowIncreaseRequests=false, so a member account never holds the increase action."""
    stack_set = Resolver(onboarding, ONBOARDING_PARAMS).resource("SpokeStackSet")
    passed = {item["ParameterKey"]: item["ParameterValue"] for item in stack_set["Parameters"]}
    assert passed["AllowIncreaseRequests"] == "false"
    member = Resolver(spoke, passed).resource("SpokeRole")
    assert INCREASE not in actions_of(policy_statements(member))


def increase_statement(template, **overrides):
    statements = policy_statements(spoke_role(template, AllowIncreaseRequests="true", **overrides))
    return next(s for s in statements if s.get("Sid") == "RequestQuotaIncrease")


def test_the_increase_statement_is_limited_to_the_quotas_of_the_account_and_to_the_registered_regions(spoke):
    """The action supports resource-level permissions on the quota resource type, so the Resource is the quota ARNs of this account and
    the Region comes from aws:RequestedRegion: the stack Region by default, the IncreaseRegions list when it is set."""
    default = increase_statement(spoke)
    assert default["Resource"] == "arn:aws:servicequotas:*:444455556666:*/*"
    assert default["Condition"] == {"StringEquals": {"aws:RequestedRegion": ["us-east-1"]}}
    listed = increase_statement(spoke, IncreaseRegions="eu-west-1,ap-south-1")
    assert listed["Resource"] == default["Resource"]
    assert listed["Condition"] == {"StringEquals": {"aws:RequestedRegion": ["eu-west-1", "ap-south-1"]}}


def test_the_increase_regions_parameter_has_no_pattern_that_can_backtrack(spoke):
    spec = spoke["Parameters"]["IncreaseRegions"]
    assert spec["Default"] == ""
    assert not re.search(r"\)[*+]", spec["AllowedPattern"]), "a quantified group in the pattern can backtrack"
    assert parameter_accepts(spoke, "IncreaseRegions", "us-east-1,eu-west-1")
    assert parameter_accepts(spoke, "IncreaseRegions", "")
    assert not parameter_accepts(spoke, "IncreaseRegions", "us-east-1, eu-west-1")
    for rejected in ("us-east-1 eu-west-1", "*", "US-EAST-1", "us-east-1;eu-west-1", "us_east_1", "'us-east-1'", '"us-east-1"'):
        assert not parameter_accepts(spoke, "IncreaseRegions", rejected), rejected
    assert parameter_accepts(spoke, "IncreaseRegions", ",".join(["ap-southeast-1"] * 40))
    assert not parameter_accepts(spoke, "IncreaseRegions", "a" * 601)


# --- docs/PERMISSIONS.md ---------------------------------------------------------------------------------------------------------


def code_sids() -> set:
    """Statement ids found in the CDK sources (`sid: "X"`, with ${slot} expanded to Chat and Scan) and in the YAML templates (`Sid: X`)."""
    found = set()
    for path in sorted((ROOT / "source/resources/lib").glob("*.ts")):
        for sid in re.findall(r"""\bsid:\s*[`"']([^`"']+)[`"']""", path.read_text(encoding="utf-8")):
            if "${" in sid:
                found.update(re.sub(r"\$\{[^}]*\}", slot, sid) for slot in ("Chat", "Scan"))
            else:
                found.add(sid)
    for path in sorted((ROOT / "spoke").glob("*.yaml")):
        found.update(re.findall(r"^\s*-?\s*Sid:\s*([A-Za-z0-9]+)\s*$", path.read_text(encoding="utf-8"), re.M))
    return found


def documented_sids(text: str) -> set:
    """The first cell of every table row of the permissions document, as a statement id (`Name`, with `{A,B}` expanded)."""
    found = set()
    for cells in table_rows(text):
        match = re.fullmatch(r"`([A-Za-z0-9{},.]+)`", cells[0]) if cells else None
        if not match:
            continue
        token = match.group(1)
        braces = re.search(r"\{([^}]+)\}", token)
        if braces:
            found.update(token.replace(braces.group(0), part) for part in braces.group(1).split(","))
        elif not token.startswith("..."):
            found.add(token)
    return found


def test_permissions_doc_lists_every_policy_statement():
    documented = documented_sids(require_file("docs/PERMISSIONS.md"))
    declared = code_sids()
    assert declared, "no statement ids found in source/resources/lib/*.ts or spoke/*.yaml"
    assert not declared - documented, f"statement ids in the code that docs/PERMISSIONS.md does not list: {sorted(declared - documented)}"
    assert not documented - declared, f"statement ids in docs/PERMISSIONS.md that no template or construct defines: {sorted(documented - declared)}"


def test_the_sid_extraction_handles_the_forms_the_stack_uses():
    assert documented_sids("| `BedrockInvoke{Chat,Scan}Model` | x |\n| `StateTable` | y |\n| Sid | z |\n| `...ModelRouted` | q |") == {
        "BedrockInvokeChatModel", "BedrockInvokeScanModel", "StateTable"}


# --- docs/SECURITY_SCOPE.md ------------------------------------------------------------------------------------------------------


def jest_titles() -> str:
    folder = ROOT / "source/resources/__tests__"
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.ts"))) if folder.exists() else ""


def test_every_claim_of_the_security_scope_names_a_test_that_exists():
    text = require_file("docs/SECURITY_SCOPE.md")
    claims = [cells for cells in table_rows(text) if len(cells) >= 3 and re.fullmatch(r"\d+", cells[0])]
    assert claims, "docs/SECURITY_SCOPE.md has no claim table (| # | Claim | Test |)"
    titles, checks = jest_titles(), {s.id for s in REGISTRY}
    problems = []
    for number, claim, test_cell in ((c[0], c[1], c[2]) for c in claims):
        references = re.findall(r"`([^`]+)`", test_cell)
        if not references:
            problems.append(f"claim {number}: the Test cell names nothing in backticks")
        for ref in references:
            if "::" in ref:
                path, name = ref.split("::", 1)
                target = ROOT / (path if path.startswith(("scripts/", "source/")) else f"source/lambda/services/quotaIntelligenceAgent/{path}")
                if not target.exists():
                    problems.append(f"claim {number}: {path} does not exist")
                elif target.suffix in (".ts", ".js"):
                    if name not in target.read_text(encoding="utf-8"):
                        problems.append(f"claim {number}: {path} has no test {name}")
                elif not re.search(rf"def {re.escape(name)}\b", target.read_text(encoding="utf-8")):
                    problems.append(f"claim {number}: {path} has no test {name}")
            elif ref in checks:
                continue
            elif ref not in titles and "jest" in test_cell.lower():
                problems.append(f"claim {number}: no jest test is titled '{ref}'")
            elif not re.fullmatch(r"[a-z_]+", ref) and "jest" not in test_cell.lower():
                problems.append(f"claim {number}: '{ref}' is neither a test, a jest title nor a verify check")
    assert problems == [], "\n".join(problems)
