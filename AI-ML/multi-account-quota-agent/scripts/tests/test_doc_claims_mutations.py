# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Each deliberate breakage of a published document turns a named test of test_doc_claims_match_code.py red.

Breaking a document by hand, one claim at a time, showed that most of the numbers and tables of the documents were checked by no shipped
test. This module keeps that experiment: it copies what the claim tests read into a scratch tree, breaks one claim, runs the claim tests
there and expects the test that owns the claim to fail (and skips a case when its test already fails on the pristine copy).
"""

import os
import shutil
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
from pathlib import Path

import pytest

from docs_support import ROOT, is_development_tree

COPIED = ("docs", "scripts", "spoke", "source/resources/lib", "source/lambda/services/quotaIntelligenceAgent/src", "CHANGELOG.md")
CLAIMS = "scripts/tests/test_doc_claims_match_code.py"


def replace(relative: str, old: str, new: str, count: int = -1):
    def mutate(root: Path):
        path = root / relative
        text = path.read_text(encoding="utf-8")
        assert old in text, f"{relative} does not contain {old!r}"
        path.write_text(text.replace(old, new, count), encoding="utf-8")
    return mutate


def run_claims(root: Path):
    environment = {**os.environ, "QS_REPO_ROOT": str(root)}
    return subprocess.run([sys.executable, "-m", "pytest", str(ROOT / CLAIMS), "-q", "-p", "no:cacheprovider", "--no-header", "-rf"],  # nosec B603 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                          capture_output=True, text=True, cwd=ROOT, env=environment)


@pytest.fixture(scope="module")
def pristine(tmp_path_factory):
    if not (ROOT / "docs/OPERATIONS.md").exists():
        pytest.skip("this tree has no documents")
    root = tmp_path_factory.mktemp("claims") / "tree"
    for relative in COPIED:
        source = ROOT / relative
        if source.is_dir():
            shutil.copytree(source, root / relative, ignore=shutil.ignore_patterns("design", "__pycache__", "node_modules", "tests", ".pytest_cache"))
        elif source.exists():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, root / relative)
    shutil.copytree(ROOT / "scripts/tests", root / "scripts/tests", ignore=shutil.ignore_patterns("__pycache__"))
    if is_development_tree():
        (root / "docs/design").mkdir(parents=True)          # the copy must look like the development tree: its README is not a published document
    else:
        for generated in ("README.md",):
            shutil.copy2(ROOT / generated, root / generated)
    return root


def failing_tests(result) -> set:
    return {line.split("::")[1].split(" ")[0] for line in result.stdout.splitlines() if line.startswith("FAILED") and "::" in line}


BREAKAGES = [
    ("the request body cap in OPERATIONS.md", replace("docs/OPERATIONS.md", "128 KiB (131,072 bytes)", "256 KiB (262,144 bytes)"),
     "test_the_request_body_cap_in_the_documents_is_the_cap_of_the_code"),
    ("the request lock in WORKLOADS.md", replace("docs/WORKLOADS.md", "120 seconds", "300 seconds"),
     "test_the_lock_durations_in_the_workloads_guide_are_those_of_the_code"),
    ("the number of checks in scripts/README.md", replace("scripts/README.md", "(48 checks)", "(40 checks)"),
     "test_the_number_of_checks_in_the_scripts_readme_is_the_number_the_tool_lists"),
    ("an extra Organizations action in PERMISSIONS.md", replace("docs/PERMISSIONS.md", "| `OrganizationsReadInHubAccount` | `organizations:DescribeOrganization`,",
                                                               "| `OrganizationsReadInHubAccount` | `organizations:ListChildren`, `DescribeOrganization`,"),
     "test_the_actions_in_the_permission_tables_are_the_actions_of_the_policies"),
    ("Scan listed for the state table in PERMISSIONS.md", replace("docs/PERMISSIONS.md", "| `StateTable` | `dynamodb:GetItem`,", "| `StateTable` | `dynamodb:Scan`, `GetItem`,"),
     "test_the_actions_in_the_permission_tables_are_the_actions_of_the_policies"),
    ("the default model id in MODELS.md", replace("docs/MODELS.md", "`ModelId` defaults to `global.anthropic.claude-sonnet-4-6`", "`ModelId` defaults to `us.anthropic.claude-sonnet-4-6`"),
     "test_the_chat_turn_budget_and_the_default_model_in_the_model_guide_are_those_of_the_code"),
    ("the chat budget in MODELS.md", replace("docs/MODELS.md", "22 seconds (reason `too_slow`)", "40 seconds (reason `too_slow`)"),
     "test_the_chat_turn_budget_and_the_default_model_in_the_model_guide_are_those_of_the_code"),
    ("an alarm missing from OPERATIONS.md", replace("docs/OPERATIONS.md", "`ScannerErrorAlarm`", "ScannerError"),
     "test_every_alarm_of_the_stack_is_named_in_the_operations_guide"),
    ("a broken anchor in ORGANIZATIONS.md", replace("docs/ORGANIZATIONS.md", "(#4-verify)", "(#3-verify)"), "test_every_link_to_a_heading_resolves"),
    ("an output that no document names", replace("docs/ORGANIZATIONS.md", "`OrgReaderRoleArn`", "`OrgReaderRole`"),
     "test_every_output_of_the_spoke_templates_is_named_in_a_document_and_every_documented_output_exists"),
    ("the old Lambda concurrency prerequisite in OPERATIONS.md", replace("docs/OPERATIONS.md", "at least 101 plus `AgentReservedConcurrency`, which is 111 by default", "at least 21"),
     "test_the_lambda_concurrency_prerequisite_is_one_hundred_unreserved_plus_the_reservations"),
    ("the scan budget in SERVICES.md", replace("docs/SERVICES.md", "12-second budget", "20-second budget"),
     "test_the_scan_budget_and_the_metric_window_in_the_services_guide_are_those_of_the_code"),
    ("the trusted access command in ORGANIZATIONS.md", replace("docs/ORGANIZATIONS.md", "activate-organizations-access", "enable-organizations-access"),
     "test_the_organization_guides_give_the_commands_for_trusted_access"),
    ("build history in a document", replace("docs/COST_ESTIMATE.md", "## 4. Monthly totals", "### First build's profile (history)\n\nx\n\n## 4. Monthly totals", 1),
     "test_no_document_tells_the_history_of_the_build_or_points_to_a_table_that_is_not_there"),
    ("the spoke demo command without --all", replace("docs/MULTI_ACCOUNT.md", "npx cdk deploy --all --context stackName", "npx cdk deploy --context stackName"),
     "test_every_command_that_deploys_the_spoke_demo_names_both_stacks_and_qualifies_its_parameters"),
    ("the clean-up no longer shows how to remove the retained key", replace("docs/IMPLEMENTATION_GUIDE.md", "aws kms schedule-key-deletion", "aws kms describe-key"),
     "test_the_cleanup_lists_what_the_destroy_leaves_behind"),
]


@pytest.fixture(scope="module")
def baseline(pristine):
    return failing_tests(run_claims(pristine))


@pytest.mark.parametrize("what,breakage,expected", BREAKAGES, ids=[b[0] for b in BREAKAGES])
def test_each_breakage_turns_the_named_claim_test_red(tmp_path, pristine, baseline, what, breakage, expected):
    if expected in baseline:
        pytest.skip(f"{expected} already fails on the pristine copy (it waits for code of another change)")
    root = tmp_path / "tree"
    shutil.copytree(pristine, root)
    breakage(root)
    result = run_claims(root)
    assert expected in failing_tests(result), f"breaking {what} did not turn {expected} red:\n{result.stdout[-1500:]}"
