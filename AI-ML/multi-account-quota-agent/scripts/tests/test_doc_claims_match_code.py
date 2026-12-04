# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Numbers, names and action lists that the published documents quote are read from the code and the templates, so a change on either side fails here.

The checks do not depend on the layout of a document: each reads a fact from the source (a constant, an action list, an alarm id, an output
name, a heading) and looks for it in the document, or looks at every sentence of a document that mentions a subject and compares the
numbers in it. They run on the development tree and on a published tree (``QS_REPO_ROOT``); the two files that only a published tree
holds, the README and docs/ARCHITECTURE.md, are judged only where they exist.
"""

import json
import re
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
from pathlib import Path
from typing import Dict, List, Set

import pytest

from docs_support import (LIB, ROOT, SRC, declared_parameters, generated_file, module_constants, published_documents, read, require_file, section,
                          table_rows)

NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 12: "twelve", 24: "twenty-four"}


def source(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def squeeze(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n\s*\n|\n\|", squeeze_lines(text)) if s.strip()]


def squeeze_lines(text: str) -> str:
    return re.sub(r"[ \t]*\n(?!\n|\|)[ \t]*", " ", text)


def generated_documents() -> Dict[str, str]:
    """The README and the reference architecture where the tree has them (a published tree), else nothing."""
    found = {}
    for relative in ("README.md", "docs/ARCHITECTURE.md"):
        text = generated_file(relative)
        if text is not None:
            found[relative] = text
    return found


# --- the request body cap ----------------------------------------------------------------------------------------------------------------


def test_the_request_body_cap_in_the_documents_is_the_cap_of_the_code():
    cap = module_constants("bodylimits.py", "api/http.py")["MAX_REQUEST_BODY_BYTES"]
    kib = cap // 1024
    assert f"{kib} KiB" in source("docs/OPERATIONS.md") and f"{cap:,}" in source("docs/OPERATIONS.md")
    documents = {"docs/OPERATIONS.md": read("docs/OPERATIONS.md"), "docs/SECURITY_SCOPE.md": read("docs/SECURITY_SCOPE.md"), **generated_documents()}
    for name, text in documents.items():
        assert "413" in text or "KiB" in text, name
        for sentence in sentences(text):
            if re.search(r"request body|a body|bodies|413", sentence) and "KiB" in sentence:
                found = {int(n) for n in re.findall(r"(\d+) KiB", sentence)}
                assert found <= {kib}, f"{name} says {sorted(found)} KiB for the request body, the cap is {kib} KiB: {sentence[:160]}"
            for number in re.findall(r"(\d[\d,]*) bytes", sentence):
                if re.search(r"request body|a body|413", sentence) and int(number.replace(",", "")) > 8192:
                    assert int(number.replace(",", "")) == cap, f"{name}: {sentence[:160]}"


# --- locks, limits and budgets in seconds --------------------------------------------------------------------------------------------------


def test_the_lock_durations_in_the_workloads_guide_are_those_of_the_code():
    constants = module_constants("workloads/store.py")
    request, run = constants["SCAN_REQUEST_LOCK_SECONDS"], constants["SCAN_LOCK_SECONDS"]
    text = read("docs/WORKLOADS.md")
    assert f"{request} seconds" in text and f"{run} seconds" in text
    for sentence in sentences(text):
        if "lock" in sentence:
            numbers = {int(n) for n in re.findall(r"(\d+) seconds", sentence)}
            assert numbers <= {request, run}, f"a lock lasts {request} seconds (request) or {run} seconds (run): {sentence[:200]}"


def test_the_chat_turn_budget_and_the_default_model_in_the_model_guide_are_those_of_the_code():
    budget = module_constants("agent/core.py")["MODEL_TURN_BUDGET_SECONDS"]
    models = read("docs/MODELS.md")
    assert f"{budget} seconds" in models
    for sentence in sentences(models):
        if "too_slow" in sentence or "chat answer" in sentence:
            numbers = {int(n) for n in re.findall(r"(\d+) seconds", sentence)}
            assert numbers <= {budget, 29}, f"a chat answer may take {budget} seconds (the gateway waits 29): {sentence[:200]}"
    default = declared_parameters()["ModelId"]["default"]
    assert f"`{default}`" in models and f"`{default}`" in read("docs/IMPLEMENTATION_GUIDE.md")
    opening = (section(models, "The default and why") or "")[:400]
    assert f"`{default}`" in opening, "the opening of 'The default and why' must name the default ModelId of the stack"


def test_the_scan_budget_and_the_metric_window_in_the_services_guide_are_those_of_the_code():
    scanner = source("source/lambda/services/quotaIntelligenceAgent/src/tools/live_quota_scanner.py")
    budget = int(float(re.search(r"^DEFAULT_SCAN_BUDGET_SECONDS\s*=\s*([\d.]+)", scanner, re.M).group(1)))
    hours = int(re.search(r"history_hours: int = (\d+)", scanner).group(1))
    period = int(re.search(r"period: int = (\d+)", scanner).group(1))
    text = squeeze(read("docs/SERVICES.md"))
    assert f"{budget}-second budget" in text, f"docs/SERVICES.md must give the interactive scan budget of the code, {budget} seconds"
    assert f"last {NUMBER_WORDS[hours]} hours" in text, f"the interactive read covers the last {hours} hours"
    assert ("hourly resolution" if period == 3600 else f"{period}-second") in text
    detect = source("source/lambda/services/quotaIntelligenceAgent/src/fleet/detect.py")
    fleet_hours = int(re.search(r"METRIC_WINDOW = timedelta\(hours=(\d+)\)", detect).group(1))
    fleet_period = int(re.search(r"METRIC_PERIOD_SECONDS = (\d+)", detect).group(1))
    assert f"{NUMBER_WORDS[fleet_hours]} hours at five-minute resolution" in text and fleet_period == 300
    assert not re.search(r"20-second budget|last three hours at five-minute resolution\b(?! \()", text) or "scheduled fleet scan reads" in text


# --- the number of checks of the verification script ---------------------------------------------------------------------------------------


def test_the_number_of_checks_in_the_scripts_readme_is_the_number_the_tool_lists():
    from qs_verify import checks_core, checks_model, checks_r2, checks_tier2  # noqa: F401  (importing registers the checks)
    from qs_verify.framework import REGISTRY

    text = read("scripts/README.md")
    counts = {int(n) for n in re.findall(r"\((\d+) checks\)", text)}
    assert counts == {len(REGISTRY)}, f"scripts/README.md says {sorted(counts)} checks, the registry holds {len(REGISTRY)}"
    listed = subprocess.run([sys.executable, str(ROOT / "scripts/verify_deployment.py"), "--list"], capture_output=True, text=True, cwd=ROOT)  # nosec B603 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
    if listed.returncode == 0:
        assert len([line for line in listed.stdout.splitlines() if line.strip()]) == len(REGISTRY)


# --- the alarms ------------------------------------------------------------------------------------------------------------------------------


def alarm_ids() -> Set[str]:
    found = set()
    for path in sorted(LIB.glob("*.ts")):
        found.update(re.findall(r'"([A-Za-z]+Alarm)"', path.read_text(encoding="utf-8")))
    return found


def test_every_alarm_of_the_stack_is_named_in_the_operations_guide():
    ids = alarm_ids()
    assert len(ids) >= 16, f"only {len(ids)} alarm ids found in source/resources/lib: {sorted(ids)}"
    operations = read("docs/OPERATIONS.md")
    missing = sorted(a for a in ids if f"`{a}`" not in operations)
    assert missing == [], f"docs/OPERATIONS.md does not name these alarms in backticks: {missing}"


def test_the_audit_guide_mentions_the_tamper_alarm():
    audit = read("docs/AUDIT.md")
    assert "AuditTamperSuspectedAlarm" in audit and "AuditTamperSuspected" in source("source/lambda/services/quotaIntelligenceAgent/src/audit/exporter.py")
    assert not re.search(r"correlation id joins[^.]*access log entry", squeeze(audit)), "the access log of API Gateway does not carry the correlation id"


# --- IAM tables ------------------------------------------------------------------------------------------------------------------------------


def constant_arrays() -> Dict[str, List[str]]:
    found = {}
    for path in sorted(LIB.glob("*.ts")):
        for name, body in re.findall(r"export const ([A-Z_]+)\s*=\s*\[(.*?)\]", path.read_text(encoding="utf-8"), re.S):
            found[name] = re.findall(r'"([a-z0-9-]+:[A-Za-z*]+)"', body)
    return found


def statement_actions() -> Dict[str, List[str]]:
    """{sid: actions} of the PolicyStatements of the CDK sources whose actions are a literal list or a named constant."""
    arrays, found = constant_arrays(), {}
    for path in sorted(LIB.glob("*.ts")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'\bsid:\s*"([A-Za-z0-9]+)"', text):
            tail = text[match.end(): match.end() + 900]
            nxt = re.search(r'\bsid:|new (?:iam\.)?PolicyStatement', tail)
            tail = tail[: nxt.start()] if nxt else tail
            literal = re.search(r"\bactions:\s*\[(.*?)\]", tail, re.S)
            named = re.search(r"\bactions:\s*\[?\s*\.{0,3}([A-Z][A-Z_]+)\s*\]?", tail)
            if literal and re.search(r'"[a-z0-9-]+:', literal.group(1)):
                found[match.group(1)] = re.findall(r'"([a-z0-9-]+:[A-Za-z*]+)"', literal.group(1))
            elif named and named.group(1) in arrays:
                found[match.group(1)] = arrays[named.group(1)]
    return found


def documented_actions() -> Dict[str, List[Set[str]]]:
    """{sid: [action set of each row that names the id]}: the hub tables and the spoke role may use the same id for different statements."""
    rows: Dict[str, List[Set[str]]] = {}
    for cells in table_rows(read("docs/PERMISSIONS.md")):
        sid = re.fullmatch(r"`([A-Za-z0-9]+)`", cells[0]) if len(cells) >= 2 else None
        actions = set(re.findall(r"`(?:[a-z0-9-]+:)?([A-Za-z*]+)`", cells[1])) if sid else set()
        if sid and actions:
            rows.setdefault(sid.group(1), []).append(actions)
    return rows


def test_the_actions_in_the_permission_tables_are_the_actions_of_the_policies():
    code, documented = statement_actions(), documented_actions()
    compared = 0
    for sid, actions in sorted(code.items()):
        if not documented.get(sid):        # not documented with an action column (the key policies are described in words)
            continue
        compared += 1
        expected = {a.split(":", 1)[1] for a in actions}
        assert expected in documented[sid], f"docs/PERMISSIONS.md lists {[sorted(r) for r in documented[sid]]} for {sid}, the policy grants {sorted(expected)}"
    assert compared >= 8, f"only {compared} policy statements could be compared with the permissions document"
    assert {"StateTable", "ManageAccountParameters", "OrganizationsReadInHubAccount"} <= set(code), "the statement parser lost a statement that the guards need"


# --- outputs of the templates and headings the documents link to -----------------------------------------------------------------


def template_outputs() -> Dict[str, Set[str]]:
    found = {}
    for path in sorted((ROOT / "spoke").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        body = re.search(r"^Outputs:\n(.*?)(?=^\S|\Z)", text, re.M | re.S)
        found[path.name] = set(re.findall(r"^  ([A-Za-z0-9]+):\s*$", body.group(1), re.M)) if body else set()
    return found


def test_every_output_of_the_spoke_templates_is_named_in_a_document_and_every_documented_output_exists():
    outputs = template_outputs()
    assert outputs and all(outputs.values()), f"no Outputs found in {sorted(outputs)}"
    text = "\n".join(path.read_text(encoding="utf-8") for path in published_documents())
    for template, names in outputs.items():
        for name in sorted(names):
            assert f"`{name}`" in text, f"the output {name} of {template} is named in no document"
    stack_sources = "\n".join(p.read_text(encoding="utf-8") for p in LIB.glob("*.ts"))
    known = set().union(*outputs.values()) | set(re.findall(r'\boutput\(\s*"([A-Za-z0-9]+)"', stack_sources)) \
        | set(re.findall(r'new CfnOutput\([^,]+,\s*"([A-Za-z0-9]+)"', stack_sources))
    for path in published_documents():
        for name in re.findall(r"[Oo]utput `([A-Z][A-Za-z0-9]+)`", path.read_text(encoding="utf-8")):
            assert name in known, f"{path.name} names the output {name}, which no template or stack defines"


def slug(heading: str) -> str:
    text = re.sub(r"[`*_]", "", heading.strip().lower())
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", text))


def anchors_of(text: str) -> Set[str]:
    cleaned = re.sub(r"```.*?```", "", text, flags=re.S)
    found, seen = set(), {}
    for heading in re.findall(r"^#{1,6}\s+(.+?)\s*$", cleaned, re.M):
        base = slug(heading)
        count = seen.get(base, 0)
        found.add(base if count == 0 else f"{base}-{count}")
        seen[base] = count + 1
    return found


def test_every_link_to_a_heading_resolves():
    documents = {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in published_documents() if path.suffix == ".md"}
    problems = []
    for name, text in documents.items():
        for target, fragment in re.findall(r"\]\(([^)#\s]*)#([^)\s]+)\)", re.sub(r"```.*?```", "", text, flags=re.S)):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path = (ROOT / name).parent / target if target else ROOT / name
            relative = path.resolve().relative_to(ROOT.resolve()).as_posix() if path.exists() else None
            if relative is None:
                continue                                # a missing file is the link checker's business
            body = documents.get(relative) or path.read_text(encoding="utf-8")
            if fragment not in anchors_of(body):
                problems.append(f"{name} links to {target or name}#{fragment}, which is not a heading")
    assert problems == [], "\n".join(problems)


# --- the Lambda concurrency prerequisite ---------------------------------------------------------------------------------------------


def test_the_lambda_concurrency_prerequisite_is_one_hundred_unreserved_plus_the_reservations():
    parameters = declared_parameters()
    reserved = int(parameters["AgentReservedConcurrency"]["default"])
    scanner = 1
    needed = 100 + reserved + scanner
    texts = {"docs/OPERATIONS.md": read("docs/OPERATIONS.md"), "docs/IMPLEMENTATION_GUIDE.md": read("docs/IMPLEMENTATION_GUIDE.md"), **generated_documents()}
    texts["AgentReservedConcurrency (stack parameter)"] = parameters["AgentReservedConcurrency"]["description"]
    for name, text in texts.items():
        for sentence in sentences(text):
            if re.search(r"concurrency", sentence, re.I) and re.search(r"(limit|account)", sentence, re.I):
                for number in re.findall(r"(?:at least|below|under|lower than)\s+(\d+)\b", sentence):
                    assert int(number) in {needed, 101}, f"{name} says {number} for the Lambda concurrency limit; the stack needs {needed}: {sentence[:200]}"
                assert "keeps 10 " not in sentence and "10 unreserved" not in sentence, f"{name}: Lambda keeps 100 executions unreserved: {sentence[:200]}"
    for name in ("docs/OPERATIONS.md", "docs/IMPLEMENTATION_GUIDE.md"):
        assert str(needed) in texts[name], f"{name} does not state the prerequisite of {needed}"


# --- commands: the spoke demo, the working directory and the clean-up -------------------------------------------------------------


def code_blocks(text: str) -> List[str]:
    """The fenced blocks of a document, found line by line (a closing fence must not be taken for the opening of the next block)."""
    blocks, current, inside = [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            if inside:
                blocks.append("\n".join(current))
                current = []
            inside = not inside
        elif inside:
            current.append(line)
    return blocks


def test_every_command_that_deploys_the_spoke_demo_names_both_stacks_and_qualifies_its_parameters():
    documents = {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in published_documents()}
    seen = 0
    for name, text in documents.items():
        for block in code_blocks(text):
            if "deploySpokeDemo=true" not in block:
                continue
            seen += 1
            command = squeeze(block.replace("\\\n", " "))
            for line in re.findall(r"(?:cdk|npm run) (?:deploy|destroy)[^\n]*", command):
                if "deploySpokeDemo=true" in line:
                    assert "--all" in line, f"{name}: the app has two stacks with the demo, so the command needs --all: {line[:200]}"
                    for parameter in re.findall(r"--parameters\s+(\S+)", line):
                        assert ":" in parameter.split("=")[0], f"{name}: with --all a parameter must be qualified with its stack (stack:Name=value): {parameter}"
    assert seen >= 1, "no document shows the command that deploys the spoke demo"


def test_the_commands_of_the_implementation_guide_say_where_they_run():
    """A bare `cd` in a block leaves the reader's shell in another directory, and the later blocks assume the root of the solution."""
    for block in code_blocks(read("docs/IMPLEMENTATION_GUIDE.md")):
        for line in block.splitlines():
            stripped = line.strip()
            assert not re.match(r"cd\s+\S+\s*($|#|&&)", stripped) or stripped.startswith("("), f"a bare cd in a block of the implementation guide: {stripped}"
    guide = read("docs/IMPLEMENTATION_GUIDE.md")
    assert "root of the solution" in guide and "npx cdk bootstrap" in guide and "(cd source/resources && npx cdk bootstrap)" in guide


def test_the_cleanup_lists_what_the_destroy_leaves_behind():
    retained = 0
    for path in sorted(LIB.glob("*.ts")):
        retained += len(re.findall(r"RemovalPolicy\.RETAIN", path.read_text(encoding="utf-8")))
    assert retained >= 3, "the audit table, the archive bucket and the archive key are retained; the stack no longer says so"
    documents = {"docs/IMPLEMENTATION_GUIDE.md": section(read("docs/IMPLEMENTATION_GUIDE.md"), "10. Clean up") or "", **{
        name: section(text, "Clean up") or "" for name, text in generated_documents().items() if name == "README.md"}}
    assert documents["docs/IMPLEMENTATION_GUIDE.md"], "docs/IMPLEMENTATION_GUIDE.md has no section '10. Clean up'"
    for name, text in documents.items():
        squeezed = squeeze(text)
        for needed in ("audit table", "archive bucket", "schedule-key-deletion", "/service-quota-agent/<stack>/accounts/", "spoke-demo"):
            assert needed in squeezed, f"the clean-up of {name} does not mention '{needed}'"


# --- organizations: the commands that enable StackSets trusted access ------------------------------------------------------------


def test_the_organization_guides_give_the_commands_for_trusted_access():
    organizations, guide = read("docs/ORGANIZATIONS.md"), read("docs/IMPLEMENTATION_GUIDE.md")
    for command in ("describe-organizations-access", "activate-organizations-access", "deactivate-organizations-access"):
        assert command in organizations and command in guide, command
    assert "register-delegated-administrator" in organizations
    assert "You must enable organizations access to operate a service managed stack set" in organizations
    assert "service-linked role" in organizations and "service-linked role" in guide


def test_the_external_id_is_described_as_readable_from_describe_stack_set_and_not_a_secret():
    text = squeeze(read("docs/ORGANIZATIONS.md"))
    assert "describe-stack-set" in text and "AWS does not document that CloudFormation hides" in text
    assert "masks the" not in text and "seen on 2026-10-13" not in text
    assert not re.search(r"visible to anyone who can describe the stack set", text)


def test_the_documents_say_the_ou_tree_is_walked_when_list_accounts_carries_no_paths():
    for name, text in {**{"docs/ORGANIZATIONS.md": read("docs/ORGANIZATIONS.md")}, **generated_documents()}.items():
        if "OU paths" in text or "Paths" in text:
            assert "tree" in text and "walk" in text, f"{name} mentions OU paths without the tree walk"
    architecture = generated_documents().get("docs/ARCHITECTURE.md")
    if architecture is not None:
        assert not re.search(r"R-->>O: accounts, OU paths, state", architecture)


# --- the first screens and the history of the build ------------------------------------------------------------------------------------


def test_the_readme_does_not_say_that_registering_an_organization_starts_an_import():
    for name, text in generated_documents().items():
        assert "Registering an organization starts" not in text, name
        assert "imports nothing" in text, f"{name}: step 6 of 'How it works' must say that registering imports nothing"
    for name in ("docs/ORGANIZATIONS.md", "docs/IMPLEMENTATION_GUIDE.md"):
        assert not re.search(r"Registering an organization starts", read(name)), name


def test_no_document_tells_the_history_of_the_build_or_points_to_a_table_that_is_not_there():
    banned = re.compile(r"\(history|first build|earlier build|earlier deployment|in an earlier|First public release|see the table in the README|history, removed", re.I)
    for path in published_documents():
        text = path.read_text(encoding="utf-8")
        if path.name == "CHANGELOG.md":
            text = re.sub(r"^## \[\d[^\n]*\n", "", text, flags=re.M)
        hit = banned.search(text)
        assert hit is None, f"{path.relative_to(ROOT)} contains '{hit.group(0)}'"


def test_the_static_analysis_sentence_of_the_readme_names_the_tree_the_scans_describe():
    """The scan document names the version of this tree, and no document says that the scanners were not run again for that version."""
    readme = generated_file("README.md")
    if readme is None:
        pytest.skip("the README is not in the development tree; this check runs on a published tree")
    if "SECURITY_SCAN_JUSTIFICATION.md" not in readme:
        return
    justification = require_file("docs/SECURITY_SCAN_JUSTIFICATION.md")
    version = json.loads(read("package.json"))["version"]
    assert version in justification, f"docs/SECURITY_SCAN_JUSTIFICATION.md does not name version {version}, the version of this tree"
    stale = re.compile(rf"\bnot\s+(?:been\s+)?(?:re-?run|run\s+again)\s+(?:for|on)\s+(?:the\s+tree\s+of\s+)?(?:version\s+)?{re.escape(version)}", re.I)
    for name, text in (("README.md", readme), ("docs/SECURITY_SCAN_JUSTIFICATION.md", justification)):
        assert not stale.search(text), f"{name} says that the scanners were not run again for {version}"
