# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""scripts/validate.sh: a missing core file fails the run, a missing community file only warns.

The script is generated with the rest of the solution, so these tests skip where the tree does not hold it. They copy it into a scratch
tree, which makes the result independent of what the real tree holds, and read the lines it prints.
"""

import os
import re
import shutil
import subprocess  # nosec B404 - fixed argument lists, no shell
from pathlib import Path

import pytest

from docs_support import ROOT

COMMUNITY = ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SECURITY.md", ".github/PULL_REQUEST_TEMPLATE.md", ".github/ISSUE_TEMPLATE/bug_report.md")


@pytest.fixture
def script():
    path = ROOT / "scripts/validate.sh"
    if not path.exists():
        pytest.skip("scripts/validate.sh is not in this tree; this check runs on a tree that holds it (QS_REPO_ROOT)")
    return path


def scratch_tree(tmp_path: Path, script: Path) -> Path:
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    (tree / "source/lambda").mkdir(parents=True)
    shutil.copy2(script, tree / "scripts/validate.sh")
    return tree


def run(tree: Path):
    result = subprocess.run(["bash", str(tree / "scripts/validate.sh")], capture_output=True, text=True, cwd=tree, env=dict(os.environ), timeout=120)  # nosec B603 B607 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
    return result.returncode, result.stdout


def lines_of(output: str, label: str):
    return re.findall(rf"^\s+{label}\s+(.*)$", output, re.M)


def test_missing_core_files_fail_and_missing_community_files_only_warn(tmp_path, script):
    status, output = run(scratch_tree(tmp_path, script))
    failed = {line.removeprefix("missing ") for line in lines_of(output, "FAIL")}
    warned = {line.removeprefix("missing ").removesuffix(" (optional)") for line in lines_of(output, "warn")}
    assert status == 1 and "validate.sh: FAILED" in output
    for core in ("README.md", "NOTICE", "THIRD-PARTY-LICENSES", "requirements.txt", "pyproject.toml", ".env.example",
                 "docs/ARCHITECTURE.md", "docs/IMPLEMENTATION_GUIDE.md", "spoke/multi-account-quota-agent-spoke.template.yaml"):
        assert core in failed, f"{core} must stay a required file"
    assert warned == set(COMMUNITY)
    assert not failed & set(COMMUNITY)

SOURCE_HEADER = "# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n# SPDX-License-Identifier: MIT-0\n"


def test_a_tree_without_community_files_passes_with_warnings(tmp_path, script):
    tree = scratch_tree(tmp_path, script)
    _, first = run(tree)
    for line in lines_of(first, "FAIL"):
        name = line.removeprefix("missing ")
        if name in COMMUNITY:
            continue
        created = tree / name
        created.parent.mkdir(parents=True, exist_ok=True)
        # A source file needs the two license header lines; the other required files may be empty.
        created.write_text(SOURCE_HEADER if created.suffix in {".py", ".sh"} else "", encoding="utf-8")
    status, output = run(tree)
    assert status == 0, output
    assert "validate.sh: all checks passed" in output
    assert len(lines_of(output, "warn")) == len(COMMUNITY)


def test_a_community_file_that_exists_is_reported_ok(tmp_path, script):
    tree = scratch_tree(tmp_path, script)
    (tree / "CONTRIBUTING.md").write_text("", encoding="utf-8")
    _, output = run(tree)
    assert "CONTRIBUTING.md" in lines_of(output, "ok")
    assert "missing CONTRIBUTING.md (optional)" not in lines_of(output, "warn")
