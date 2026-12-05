# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The published documents are checked against the code, the catalog and the wording rules.

Layout-agnostic: the repository is found from this file, or from QS_REPO_ROOT (point it at a tree that holds the README
and docs/ARCHITECTURE.md to check those as well). A document that is missing makes its tests fail with the name of
the missing file.
"""

import json
import re
from pathlib import Path

import pytest

import doclint
from docs_support import (AGENT, LIB, ROOT, SRC, backend_source, declared_parameters, docs_pages, headings, module_constants, png_size,
                          published_documents, read, require_file, section, table_rows)

LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)\s]+?)(?:#[^)]*)?\)")
# A copy of this solution inside a larger repository (<Category>/<name>/) links to the policy files at the root of that repository.
HOST_POLICY_FILES = ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md", "SECURITY.md")
# The known limitation, word for word in every place that states it (the first three sentences). The documents add a pointer to the
# commands of docs/SERVICES.md; SERVICES.md itself says "below". The About page of the console carries the same text.
KNOWN_LIMITATION = (
    "Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers "
    "(the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. "
    "A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. "
    "Most of the AWS Elemental Media Services are in one of these two groups."
)
KNOWN_LIMITATION_POINTER = "Check a service with the commands in docs/SERVICES.md before you rely on Multi-Account Quota Agent for it."
# The same sentence as a link: from the README the path is docs/SERVICES.md, from a document inside docs/ it is SERVICES.md, and the console
# page, which cannot link, keeps the plain path.
SERVICES_ANCHOR = "services-that-publish-no-usage-data"
KNOWN_LIMITATION_LINKED = {
    "README.md": f"Check a service with the commands in [docs/SERVICES.md](docs/SERVICES.md#{SERVICES_ANCHOR}) before you rely on Multi-Account Quota Agent for it.",
    "docs": f"Check a service with the commands in [SERVICES.md](SERVICES.md#{SERVICES_ANCHOR}) before you rely on Multi-Account Quota Agent for it.",
}


def known_limitation_pointer(name: str) -> str:
    if name == "README.md":
        return KNOWN_LIMITATION_LINKED["README.md"]
    return KNOWN_LIMITATION_LINKED["docs"] if name.startswith("docs/") else KNOWN_LIMITATION_POINTER
GUIDE_PARAMETERS = ("ModelId", "ProactiveModelId", "AllowedSpokeAccountIds", "AllowedOrganizationIds", "FleetScanSchedule",
                    "FleetScanModelMaxPerDay", "BedrockHourlyUsdThreshold", "InputUsdPerMillion", "OutputUsdPerMillion")
UNVERIFIED_PHRASES = (
    "works from every commercial Region", "can be called from every commercial Region", "masks the StackSet", "masked in the StackSet",
    "ResourceOrgID guard works", "ResourceOrgID restricts", "AWS documents a global profile for the Regions",
)
REMOVED_MODEL_CLAIMS = ("ALLOWED_MODEL_IDS", "/quota-monitor/", "allowlist of model", "no redeployment needed")
MODELS_HEADINGS = (
    "What Multi-Account Quota Agent needs from a model", "The default and why", "The three id shapes", "Not supported in this release", "Look up an id",
    "Geography versus global", "Change the model", "Prices and the spend alarm", "Token usage and cost of the default",
    "Lifecycle and end of life", "Verify", "Troubleshooting", "Limits",
)
STATE_KEY_PREFIXES = re.compile(r"`([A-Z][A-Z0-9]*#(?:[A-Z]+#)?)")


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


# --- links, diagrams, wording --------------------------------------------------------------------------------------------------


def test_every_doc_is_linked():
    readme, architecture = require_file("README.md"), require_file("docs/ARCHITECTURE.md")
    linked = set()
    for name, text in (("README.md", readme), ("docs/ARCHITECTURE.md", architecture)):
        for target in LINK.findall(text):
            linked.add((ROOT / name).parent.joinpath(target).resolve())
    unlinked = [relative(p) for p in docs_pages() if p.resolve() not in linked and p.name != "ARCHITECTURE.md"]
    assert unlinked == [], f"documents linked from neither README.md nor docs/ARCHITECTURE.md: {unlinked}"


def host_policy_file(resolved: Path) -> bool:
    """True for a policy file that sits at the root of a repository holding this solution at <Category>/<name>/, when the file is there."""
    return resolved.parent == ROOT.resolve().parent.parent and resolved.name in HOST_POLICY_FILES and resolved.exists()


def test_markdown_links_resolve_and_stay_inside_the_repo():
    broken = []
    root = ROOT.resolve()
    for path in published_documents():
        for target in LINK.findall(path.read_text(encoding="utf-8")):
            if re.search(r"[\[,*$^<>{}]", target):
                continue                            # a pattern inside prose, not a link
            resolved = (path.parent / target).resolve()
            if root not in (resolved, *resolved.parents):
                if not host_policy_file(resolved):
                    broken.append(f"{relative(path)} -> {target} (leaves the repository)")
            elif not resolved.exists():
                broken.append(f"{relative(path)} -> {target}")
    assert broken == [], "broken relative links:\n  " + "\n  ".join(broken)


def test_a_link_to_a_policy_file_of_the_host_repository_is_allowed_only_when_the_file_is_there(tmp_path, monkeypatch):
    solution = tmp_path / "AI-ML" / "sample"
    solution.mkdir(parents=True)
    monkeypatch.setitem(globals(), "ROOT", solution)
    link = (solution / "docs" / ".." / ".." / ".." / "CONTRIBUTING.md").resolve()
    assert not host_policy_file(link)
    (tmp_path / "CONTRIBUTING.md").write_text("Contributing\n", encoding="utf-8")
    (tmp_path / "NOTES.md").write_text("Notes\n", encoding="utf-8")
    assert host_policy_file(link)
    assert not host_policy_file((tmp_path / "NOTES.md").resolve())
    assert not host_policy_file((solution.parent / "CONTRIBUTING.md").resolve())


def test_mermaid_blocks_are_well_formed():
    problems = [f"{relative(p)}: {m}" for p in published_documents() for m in doclint.mermaid_problems(p.read_text(encoding="utf-8"))]
    assert problems == []


def test_style_rules():
    problems = [m for p in published_documents() for m in doclint.style_problems(p.read_text(encoding="utf-8"), relative(p))]
    assert problems == [], "wording problems:\n  " + "\n  ".join(problems)


BOX_ROW = re.compile(r"[|+]$")


def _fenced_blocks(text: str):
    """Every fenced block of a document, as the (line number, line) pairs between its fences."""
    numbered = list(enumerate(text.splitlines(), 1))
    fences = [number for number, line in numbered if line.lstrip().startswith("```")]
    for opening, closing in zip(fences[0::2], fences[1::2]):
        yield numbered[opening:closing - 1]


def test_every_ascii_box_closes_at_the_same_column():
    """A +-- drawing is read as a picture: a renamed label inside a box must not push its right edge out of line."""
    boxes, problems = 0, []
    for path in published_documents():
        for block in _fenced_blocks(path.read_text(encoding="utf-8")):
            if not any("+--" in line for _, line in block):
                continue
            group: list = []
            for number, line in list(block) + [(0, "")]:
                if line.strip() and BOX_ROW.search(line.rstrip()):
                    group.append((number, len(line.rstrip())))
                    continue
                if len(group) > 1:
                    boxes += 1
                    widths = sorted({width for _, width in group})
                    if len(widths) > 1:
                        problems.append(f"{relative(path)}: the box drawn on lines {group[0][0]} to {group[-1][0]} closes at columns "
                                        f"{widths}; every row must end at the same column: "
                                        + ", ".join(f"line {number} at {width}" for number, width in group))
                group = []
    assert problems == [], "misaligned ASCII boxes:\n  " + "\n  ".join(problems)
    assert boxes, "no ASCII box was found in the published documents, so this test checked nothing"


def test_model_docs_have_no_removed_claims():
    found = [f"{relative(p)}: {claim}" for p in published_documents() for claim in REMOVED_MODEL_CLAIMS if claim in p.read_text(encoding="utf-8")]
    assert found == [], "claims about the removed model allow-list or SSM parameter: " + "; ".join(found)


def test_no_unverified_claims():
    found = [f"{relative(p)}: {phrase}" for p in published_documents() for phrase in UNVERIFIED_PHRASES if phrase in p.read_text(encoding="utf-8")]
    assert found == [], "UNVERIFIED facts written as true: " + "; ".join(found)


TEST_REFERENCE = re.compile(r"`((?:tests|scripts|source)/[^`\s*]+\.(?:py|ts|js))::([^`]+)`")


def test_every_test_that_a_document_names_exists():
    """A document that cites path::test_name (the claim tables) cites a file and a test that are in the repository."""
    agent = ROOT / "source/lambda/services/quotaAgent"
    problems = []
    for path in published_documents():
        if path.name == "SECURITY_SCOPE.md":
            continue                       # its claim table has a test of its own (test_security_scope.py), which also reads jest titles and checks
        for file_ref, name in TEST_REFERENCE.findall(path.read_text(encoding="utf-8")):
            target = ROOT / file_ref if file_ref.startswith(("scripts/", "source/")) else agent / file_ref
            if not target.exists():
                problems.append(f"{relative(path)}: {file_ref} does not exist")
            elif name not in target.read_text(encoding="utf-8"):
                problems.append(f"{relative(path)}: {file_ref} has no test {name}")
    assert problems == [], "\n  ".join(problems)


LIVE_ID = re.compile(r"\bLIVE-\d\d\b")


def test_no_document_names_a_live_check_id():
    """No document may name a live check by an id of the form LIVE-23. Nothing in the repository defines those ids, so a document
    that names one leaves the reader with a reference that cannot be resolved; name what the check does instead."""
    named = [f"{relative(p)}: {ident}" for p in published_documents()
             for ident in sorted(set(LIVE_ID.findall(p.read_text(encoding="utf-8"))))]
    assert named == [], "documents name live-check ids that nothing in the repository defines: " + "; ".join(named)


HEDGE = re.compile(r"\b(only|not|until|after|once|unless|if|before|never|when|cannot|no)\b", re.I)


def affirms_delegation_policy_pattern(text: str) -> bool:
    """True when a sentence calls discovery through a resource-based delegation policy a 'supported pattern' without a condition."""
    for sentence in re.split(r"(?<=[.!?])\s", re.sub(r"\s+", " ", text)):
        if re.search(r"delegation policy", sentence, re.I) and re.search(r"supported pattern", sentence, re.I) and not HEDGE.search(sentence):
            return True
    return False


def test_the_delegation_policy_sentence_check_tells_a_claim_from_a_condition():
    assert affirms_delegation_policy_pattern("Discovery through a resource-based delegation policy is a supported pattern.")
    # The wording the documents use: a condition, not a claim.
    assert not affirms_delegation_policy_pattern("It is listed as a supported pattern only once that path has been checked on AWS, for a delegation policy.")
    assert not affirms_delegation_policy_pattern("A delegation policy is not yet a supported pattern.")
    assert not affirms_delegation_policy_pattern("Roles are a supported pattern. A delegation policy gives read access.")


def test_no_document_calls_discovery_through_a_delegation_policy_a_supported_pattern():
    """That path was never checked on AWS, so the claim may only appear with a condition on it."""
    found = [relative(p) for p in published_documents() if affirms_delegation_policy_pattern(p.read_text(encoding="utf-8"))]
    assert not found, (
        f"{found} call discovery through a resource-based delegation policy a supported pattern without a condition: "
        "call it supported only once that path has been checked on AWS")


# --- the README and the reference architecture ---------------------------------------------------------------------------------


def test_readme_names_the_three_priority_documents_in_the_first_40_lines():
    readme = require_file("README.md")
    head = "\n".join(readme.splitlines()[:40])
    missing = [d for d in ("docs/ARCHITECTURE.md", "docs/IMPLEMENTATION_GUIDE.md", "docs/COST_ESTIMATE.md") if d not in head]
    assert missing == [], f"the first 40 lines of the README do not name {missing}"
    assert "Start with" in head


def test_docs_name_the_all_accounts_scan_switch():
    phrase = "turn the scan of All accounts off"
    missing = [d for d in ("docs/IMPLEMENTATION_GUIDE.md", "docs/ORGANIZATIONS.md", "README.md") if phrase not in require_file(d)]
    assert missing == [], f"{missing} do not say '{phrase}' (the lever against the scan cost of an imported organization)"


def test_known_limitation_everywhere():
    places = {"docs/SERVICES.md": require_file("docs/SERVICES.md"), "docs/WORKLOADS.md": require_file("docs/WORKLOADS.md"),
              "docs/ORGANIZATIONS.md": require_file("docs/ORGANIZATIONS.md"), "docs/IMPLEMENTATION_GUIDE.md": require_file("docs/IMPLEMENTATION_GUIDE.md"),
              "frontend/src/pages/AboutPage.js": require_file("frontend/src/pages/AboutPage.js"),
              "README.md": require_file("README.md"), "docs/ARCHITECTURE.md": require_file("docs/ARCHITECTURE.md")}
    squeezed = {name: re.sub(r"\s+", " ", text) for name, text in places.items()}
    missing = [name for name, text in squeezed.items() if KNOWN_LIMITATION not in text]
    assert missing == [], f"the known limitation is missing or differs in {missing}: {KNOWN_LIMITATION}"
    unpointed = [name for name, text in squeezed.items() if name != "docs/SERVICES.md" and known_limitation_pointer(name) not in text]
    assert unpointed == [], f"{unpointed} do not point to the commands of docs/SERVICES.md after the limitation"
    assert "commands in docs/SERVICES.md" not in squeezed["docs/SERVICES.md"], "docs/SERVICES.md must say 'the commands below', not point to itself"
    assert not any(re.search(r"exposes no quota or usage data|Services reported to behave this way", text) for text in squeezed.values()), \
        "the earlier wording of the limitation is still present"


def test_state_key_prefixes_in_architecture_exist():
    architecture = require_file("docs/ARCHITECTURE.md")
    body = section(architecture, "State and data stores")
    assert body is not None, "docs/ARCHITECTURE.md has no section 'State and data stores'"
    prefixes = sorted(set(STATE_KEY_PREFIXES.findall(body)))
    assert prefixes, "the state table of docs/ARCHITECTURE.md names no key prefix (a backticked token such as `ACCOUNT#`)"
    source = backend_source()
    missing = [p for p in prefixes if p not in source]
    assert missing == [], f"key prefixes named in docs/ARCHITECTURE.md but absent from the backend source: {missing}"


# --- parameters ------------------------------------------------------------------------------------------------------------------


def test_every_parameter_description_is_one_literal():
    not_literal = [name for name, entry in declared_parameters().items() if entry["description"] == "<not a single literal>"]
    assert not_literal == [], f"parameter descriptions must be ONE double-quoted literal (the parameter table of the README quotes them): {not_literal}"


def test_parameter_wording():
    parameters = declared_parameters()
    model = parameters["ModelId"]["description"]
    for phrase in ("inference profile", "aws bedrock list-inference-profiles", "model access"):
        assert phrase in model, f"the ModelId description does not contain '{phrase}'"
    assert "AWS documents a global profile" not in model
    proactive = parameters["ProactiveModelId"]["description"]
    assert "Leave empty" in proactive and "tool use" in proactive, "the ProactiveModelId description needs 'Leave empty' and 'tool use'"
    assert "o-" in parameters["AllowedOrganizationIds"]["description"]
    for name in ("InputUsdPerMillion", "OutputUsdPerMillion"):
        assert "0 means" in parameters[name]["description"], f"the {name} description does not explain '0 means'"


def test_modelid_is_free_text():
    parameters = declared_parameters()
    model, proactive = parameters["ModelId"], parameters["ProactiveModelId"]
    for name, entry in (("ModelId", model), ("ProactiveModelId", proactive)):
        assert "allowedValues" not in entry, f"{name} must be free text, not a list of allowed values"
        assert entry.get("maxLength") == "128", f"{name} maxLength must be 128"
        assert "/" not in entry["allowedPattern"], f"{name} must not admit a slash (no ARN)"
    assert model["allowedPattern"] == "^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$"
    assert proactive["allowedPattern"] == "^$|" + model["allowedPattern"]
    assert model["default"] == "global.anthropic.claude-sonnet-4-6" and proactive["default"] == ""
    pattern = re.compile(model["allowedPattern"])
    for accepted in ("global.anthropic.claude-sonnet-4-6", "eu.anthropic.claude-haiku-4-5-20251001-v1:0", "amazon.nova-pro-v1:0", "deepseek.v3.2"):
        assert pattern.fullmatch(accepted), accepted
    for refused in ("", "arn:aws:bedrock:us-east-1:111122223333:inference-profile/x", "a" * 129, "has space"):
        assert not pattern.fullmatch(refused), refused
    for name in ("InputUsdPerMillion", "OutputUsdPerMillion"):
        assert parameters[name]["default"] == "0"


def test_template_parameters_documented():
    guide = require_file("docs/IMPLEMENTATION_GUIDE.md")
    declared = declared_parameters()
    absent = [name for name in GUIDE_PARAMETERS if name not in declared or name not in guide]
    assert absent == [], f"docs/IMPLEMENTATION_GUIDE.md section 3 must cover {absent} (declared in multi-account-quota-agent-parameters.ts)"
    readme = require_file("README.md")          # the parameter table of the README must name every parameter
    missing = [name for name in declared if f"`{name}`" not in readme]
    assert missing == [], f"the README parameter table lacks {missing}"


def test_audit_actions_documented():
    events = (SRC / "audit/events.py").read_text(encoding="utf-8")
    actions = sorted(set(re.findall(r"^[A-Z_]+ = '([a-z_.]+)'$", events, re.M)))
    assert actions, "no audit action constants found in audit/events.py"
    audit = read("docs/AUDIT.md")
    missing = [a for a in actions if a not in audit]
    assert missing == [], f"audit actions that docs/AUDIT.md does not list: {missing}"


# --- the services document, labels, limits, diagram ---------------------------------------------------------------------------------


def catalog():
    data = json.loads((SRC / "catalog/services.json").read_text(encoding="utf-8"))
    return data if isinstance(data, list) else data["services"]


def test_services_doc_counts_equal_catalog():
    entries = catalog()
    text = read("docs/SERVICES.md")
    total, categories = len(entries), len({e["category"] for e in entries})
    defaults = sum(1 for e in entries if e.get("default"))
    match = re.search(r"(\d+) service codes in (\d+) categories", text)
    assert match, "docs/SERVICES.md does not say '<n> service codes in <m> categories'"
    assert (int(match.group(1)), int(match.group(2))) == (total, categories)
    assert f"default scan set is {defaults} services" in text, f"docs/SERVICES.md must say 'The default scan set is {defaults} services'"
    by_category = {}
    for cells in table_rows(text):
        if len(cells) == 2 and cells[0] in {e["category"] for e in entries}:
            by_category[cells[0]] = [c.strip() for c in cells[1].split(",")]
    for category in {e["category"] for e in entries}:
        expected = {e["code"] + ("*" if e.get("default") else "") for e in entries if e["category"] == category}
        assert set(by_category.get(category, [])) == expected, f"the {category} row of docs/SERVICES.md differs from services.json"


def frontend_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "frontend/src").rglob("*.js"))


def test_ui_labels_quoted_in_docs_exist_in_frontend():
    ui = frontend_text()
    for required in ("docs/ORGANIZATIONS.md", "docs/WORKLOADS.md"):
        assert section(require_file(required), "Console labels", 3) is not None, f"{required} has no '### Console labels' section"
    missing = []
    for path in published_documents():
        labels = section(path.read_text(encoding="utf-8"), "Console labels", 3)
        for label in re.findall(r"`([^`\n]+)`", labels or ""):
            if label not in ui:
                missing.append(f"{relative(path)}: {label}")
    assert missing == [], "console labels quoted in documents but absent from frontend/src:\n  " + "\n  ".join(missing)


LIMIT_FILES = ("workloads/models.py", "accounts/models.py", "accounts/organizations.py", "accounts/factory.py", "settings.py")


def number_of(cell: str):
    match = re.search(r"\d[\d,]*(?:\.\d+)?", cell)
    return float(match.group(0).replace(",", "")) if match else None


def test_limits_in_docs_equal_constants():
    constants = module_constants(*LIMIT_FILES)
    rows, problems = 0, []
    for name in ("docs/ORGANIZATIONS.md", "docs/WORKLOADS.md"):
        assert section(require_file(name), "Limits", 3) is not None, f"{name} has no '### Limits' section"
    for path in published_documents():
        body = section(path.read_text(encoding="utf-8"), "Limits", 3)
        for cells in table_rows(body or ""):
            if len(cells) >= 3 and re.fullmatch(r"`[A-Z][A-Z0-9_]+`", cells[2]):
                rows += 1
                constant = cells[2].strip("`")
                value = number_of(cells[1])
                if constant not in constants:
                    problems.append(f"{relative(path)}: {constant} is not a module-level constant of {', '.join(LIMIT_FILES)}")
                elif value is None or float(constants[constant]) != value:
                    problems.append(f"{relative(path)}: {cells[0]} says {cells[1]}, {constant} is {constants[constant]}")
    assert rows, "no '| label | value | `CONSTANT` |' row found in a '### Limits' section"
    assert problems == [], "\n".join(problems)


def test_models_doc_headings():
    text = require_file("docs/MODELS.md")
    present = headings(text, 2)
    missing = [h for h in MODELS_HEADINGS if h not in present]
    assert missing == [], f"docs/MODELS.md lacks the H2 headings {missing}"
    shapes = (section(text, "The three id shapes") or "").lower()
    for shape, words in (("foundation-model id", ("foundation model", "foundation-model")), ("geography profile id", ("geograph",)), ("global profile id", ("global",))):
        assert any(w in shapes for w in words), f"'The three id shapes' does not describe the {shape}"
    unsupported = section(text, "Not supported in this release") or ""
    assert "inference profile arn" in unsupported.lower() and "application inference profile" in unsupported.lower()


# The three pictures, the script that draws each, and the pixel sizes the designs allow (width and height ranges, in pixels).
DIAGRAMS = {
    "architecture": {"script": "architecture.py", "width": (2400, 3600), "height": (1400, 2200), "shown_in": ("README.md", "docs/ARCHITECTURE.md")},
    "accounts-and-organizations": {"script": "accounts_and_organizations.py", "width": (1700, 2500), "height": (1100, 1700), "shown_in": ("README.md",)},
    "scan-and-audit-flow": {"script": "scan_and_audit_flow.py", "width": (1900, 2800), "height": (1200, 1900), "shown_in": ("docs/ARCHITECTURE.md",)},
}
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
MIN_ALT_TEXT = 40
SCRIPT_HEADER = ("# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.", "# SPDX-License-Identifier: MIT-0")
SCRIPT_IMPORTS = {"os", "sys", "diagrams"}          # the standard library modules the scripts need, and the diagrams package


@pytest.mark.parametrize("name", sorted(DIAGRAMS))
def test_each_diagram_png_exists_and_has_the_size_of_its_design(name):
    png = ROOT / f"docs/images/{name}.png"
    assert png.exists(), f"docs/images/{name}.png is missing (draw it with docs/images/diagrams/{DIAGRAMS[name]['script']})"
    width, height = png_size(png)
    (w_low, w_high), (h_low, h_high) = DIAGRAMS[name]["width"], DIAGRAMS[name]["height"]
    assert w_low <= width <= w_high, f"{name}.png is {width} px wide, expected {w_low} to {w_high}"
    assert h_low <= height <= h_high, f"{name}.png is {height} px high, expected {h_low} to {h_high}"


@pytest.mark.parametrize("name", sorted(DIAGRAMS))
def test_each_diagram_has_a_generator_script_with_the_license_header_and_no_other_import(name):
    import ast

    script = ROOT / "docs/images/diagrams" / DIAGRAMS[name]["script"]
    assert script.exists(), f"docs/images/diagrams/{script.name} is missing (it draws docs/images/{name}.png)"
    text = script.read_text(encoding="utf-8")
    assert tuple(text.splitlines()[:2]) == SCRIPT_HEADER, f"{script.name} must start with the copyright and SPDX MIT-0 header lines"
    imported = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= SCRIPT_IMPORTS, f"{script.name} imports {sorted(imported - SCRIPT_IMPORTS)}; only the diagrams package, os and sys are allowed"
    assert "diagrams" in imported and name in text, f"{script.name} does not draw the picture {name}"
    assert "architecture.dot" not in text


def test_the_generator_folder_has_a_readme_that_names_every_script_and_picture():
    text = require_file("docs/images/diagrams/README.md")
    for name, design in DIAGRAMS.items():
        assert design["script"] in text and f"{name}.png" in text, f"docs/images/diagrams/README.md does not name {design['script']} and {name}.png"
    assert "pip install diagrams" in text and "Graphviz" in text


def test_no_graphviz_source_file_and_no_mention_of_one():
    dots = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "docs/images").rglob("*.dot"))
    assert dots == [], f"Graphviz source files are not part of the repository: {dots}"
    found = [relative(p) for p in published_documents()
             if "architecture.dot" in p.read_text(encoding="utf-8") or "dot -T" in p.read_text(encoding="utf-8")]
    assert found == [], f"documents that still say the picture is rendered from architecture.dot: {found}"


def test_every_markdown_image_points_to_an_existing_file_and_has_an_alt_text():
    problems = []
    for path in published_documents():
        for alt, target in IMAGE.findall(path.read_text(encoding="utf-8")):
            where = f"{relative(path)} -> {target}"
            if re.match(r"[a-z][a-z0-9+.-]*:", target):
                problems.append(f"{where} (an image must be a file of the repository)")
                continue
            if not (path.parent / target.split("#")[0]).resolve().is_file():
                problems.append(f"{where} (the file does not exist)")
            if len(alt) < MIN_ALT_TEXT:
                problems.append(f"{where} (alt text of {len(alt)} characters, expected at least {MIN_ALT_TEXT})")
    assert problems == [], "images:\n  " + "\n  ".join(problems)


def test_the_published_documents_show_every_picture_with_its_alt_text():
    shown = {}
    for name in ("README.md", "docs/ARCHITECTURE.md"):
        shown[name] = {Path(target).name: alt for alt, target in IMAGE.findall(require_file(name))}
    missing = [f"{name}.png in {document}" for name, design in DIAGRAMS.items() for document in design["shown_in"] if f"{name}.png" not in shown[document]]
    assert missing == [], f"pictures that a published document does not show: {missing}"


def test_scripts_readme_lists_every_check_group():
    from qs_verify import checks_core, checks_model, checks_r2, checks_tier2  # noqa: F401  (importing registers the checks)
    from qs_verify.framework import REGISTRY

    text = read("scripts/README.md")
    groups = sorted({s.group for s in REGISTRY})
    missing = [g for g in groups if f"| {g} |" not in text]
    assert missing == [], f"scripts/README.md does not list the check groups {missing}"
    unlisted = [s.id for s in REGISTRY if f"`{s.id}`" not in text]
    assert unlisted == [], f"scripts/README.md does not name the checks {unlisted}"


def test_limits_resolve_environment_defaults_of_the_settings_table(tmp_path, monkeypatch):
    import docs_support
    source = tmp_path / "settings.py"
    source.write_text("KNOWN_ENVIRONMENT = {'ORG_MAX_MEMBERS': ('2000', 'organizations', 'cap'), 'TEXTUAL': ('abc', 'x', 'y')}\nLIMIT = 3 * 5\n")
    monkeypatch.setattr(docs_support, "SRC", tmp_path)
    found = docs_support.module_constants("settings.py")
    assert found["ORG_MAX_MEMBERS"] == 2000.0 and found["TEXTUAL"] == "abc" and found["LIMIT"] == 15
