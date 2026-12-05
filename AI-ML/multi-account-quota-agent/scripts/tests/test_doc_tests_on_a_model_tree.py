# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The documentation tests can be satisfied: they pass on a small model tree that follows the conventions of the documents.

The tree is built in a temporary directory from the real catalog, pricing data and audit constants plus short documents written here, and
test_published_docs.py, test_cost_documents.py and the documentation tests of test_security_scope.py are run on it in a subprocess with
QS_REPO_ROOT pointing at it. It is the executable form of the conventions (for example the ``### Limits`` and ``### Console labels``
sections, the markers around the model-class table, the state-key table); it also proves that each test can fail, by breaking one thing.
"""

import json
import os
import re
import shutil
import struct
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
import zlib
from pathlib import Path

import pytest

import measure_cost as mc
from qs_verify import checks_core, checks_model, checks_r2, checks_tier2  # noqa: F401  (registers the checks)
from qs_verify.framework import REGISTRY

REAL = Path(__file__).resolve().parents[2]
AGENT = "source/lambda/services/quotaAgent"
SELECTION = ["scripts/tests/test_published_docs.py", "scripts/tests/test_cost_documents.py",
             "scripts/tests/test_security_scope.py::test_permissions_doc_lists_every_policy_statement",
             "scripts/tests/test_security_scope.py::test_every_claim_of_the_security_scope_names_a_test_that_exists"]

PARAMETERS = '''
export function createParameters(stack: Stack) {
  const text = (id: string, description: string, options: CfnParameterProps = {}) => new CfnParameter(stack, id, { type: "String", description, ...options });
  const number = (id: string, description: string, def: number, minValue: number) => new CfnParameter(stack, id, { type: "Number", description, default: def, minValue });
  return {
    modelId: text("ModelId", "Amazon Bedrock model id or inference profile id for chat. Look up the id with aws bedrock list-inference-profiles. Your account needs model access to it.", {
      default: "global.anthropic.claude-sonnet-4-6",
      allowedPattern: "^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$",
      maxLength: 128 }),
    proactiveModelId: text("ProactiveModelId", "Optional. Model for the fleet scan summary. Leave empty to use ModelId. The model needs tool use if you send events to the agent.", {
      default: "",
      allowedPattern: "^$|^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$",
      maxLength: 128 }),
    inputUsdPerMillion: number("InputUsdPerMillion", "List price per million input tokens. 0 means the built-in price of the default model.", 0, 0),
    outputUsdPerMillion: number("OutputUsdPerMillion", "List price per million output tokens. 0 means the built-in price of the default model.", 0, 0),
    allowedOrganizationIds: text("AllowedOrganizationIds", "Optional organization ids (o-xxxxxxxxxx), at most 10.", { default: "", allowedPattern: "^$|^o-[a-z0-9]{10,32}$" }),
    allowedSpokeAccountIds: text("AllowedSpokeAccountIds", "Optional 12-digit account ids, at most 25.", { default: "", allowedPattern: "^$|^[0-9]{12}(,[0-9]{12}){0,24}$" }),
    fleetScanSchedule: text("FleetScanSchedule", "EventBridge schedule of the fleet scan.", { default: "rate(3 hours)" }),
    fleetScanModelMaxPerDay: number("FleetScanModelMaxPerDay", "Model calls a day of the scan.", 4, 0),
    bedrockHourlyUsdThreshold: number("BedrockHourlyUsdThreshold", "Alarm threshold.", 5, 0),
    agentReservedConcurrency: number("AgentReservedConcurrency", "Reserved concurrency.", 20, 0),
  };
}
'''

LABELS = ["Workloads", "Create workload", "Scan now", "Organizations", "Add account or organization", "Sync"]


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def png(path: Path, width: int = 3000, height: int = 1800) -> None:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + chunk(b"IEND", b""))


SIZES = {"architecture": (2892, 1777), "accounts-and-organizations": (2069, 1337), "scan-and-audit-flow": (2301, 1541)}
SCRIPTS = {"architecture": "architecture.py", "accounts-and-organizations": "accounts_and_organizations.py", "scan-and-audit-flow": "scan_and_audit_flow.py"}
ALT = "A diagram of the model tree that shows the hub account, its functions and tables, and the numbered steps of the flow"


def diagram(dst: Path) -> None:
    """The three pictures with the pixel sizes of their designs, the scripts that draw them (header, only the diagrams package) and their README."""
    for name, (width, height) in SIZES.items():
        png(dst / f"docs/images/{name}.png", width, height)
        write(dst, f"docs/images/diagrams/{SCRIPTS[name]}",
              "# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n# SPDX-License-Identifier: MIT-0\n"
              f'"""Draws {name}."""\n\nimport os\nimport sys\n\nfrom diagrams import Diagram\n\nNAME = "{name}"\n')
    write(dst, "docs/images/diagrams/README.md", "# Diagram generators\n\nInstall with pip install diagrams and Graphviz, then run " + ", ".join(
        f"{SCRIPTS[n]} to draw {n}.png" for n in SIZES) + ".\n")


def moved(text: str) -> str:
    """The links of the documents after the cost estimate moved into docs/."""
    return text.replace("(../COST_ESTIMATE.md)", "(COST_ESTIMATE.md)").replace("](docs/MULTI_ACCOUNT.md)", "](MULTI_ACCOUNT.md)")


COVERAGE = ("Runs to cover the fleet = ceil(accounts x Regions x services / 3,000): 1,000 accounts in three Regions need 23 runs, about 70 hours. "
            "In practice the rotation needs 24 runs, about 72 hours, because the hub account is read in every run and sits outside the rotation.")


def estimate_text() -> str:
    source = (REAL / "docs/COST_ESTIMATE.md") if (REAL / "docs/COST_ESTIMATE.md").exists() else (REAL / "COST_ESTIMATE.md")
    text = source.read_text(encoding="utf-8")
    text = moved(re.sub(r"\nOlder documents in this repository.*?reused\.\n", "\n", text, flags=re.S))
    # Sections 9 to 11 are written below, whatever the real estimate already holds; the method sections after them are kept as they are,
    # because the cost tests read the measurement method, the fleet-scan ceiling and the token cap out of them.
    head = re.split(r"\n## 9\. ", text)[0]
    method = ("\n## 12. " + text.split("\n## 12. ", 1)[1]) if "\n## 12. " in text else ""
    pricing = mc.load_pricing()
    capped = mc.scale_estimate(pricing, 1000, 1)["usd_capped_by_run_capacity"]
    return head.rstrip() + f"""

## 9. Choosing a model: token usage and cost by model class

<!-- model-class-table:start -->
{mc.render_model_classes(pricing)}
<!-- model-class-table:end -->

## 10. Many accounts, organizations and workloads: what scales

Assumed figures, see `scripts/pricing.json`. {COVERAGE} The cap is {int(capped + 0.5):,} USD at 2 seconds a unit, {int(capped * 2 + 0.5):,} at 1 second and {int(capped * 4 + 0.5):,} at 0.5 seconds; replace the 2 seconds with `duration_ms / tasks_total`.

<!-- scale-table:start -->
{mc.render_scale_table(pricing)}
<!-- scale-table:end -->

## 11. Evidence labels used in this document

Measured, Modelled or Assumed.
""" + method


def build(dst: Path) -> Path:
    events = (REAL / AGENT / "src/audit/events.py").read_text(encoding="utf-8")
    actions = sorted(set(re.findall(r"^[A-Z_]+ = '([a-z_.]+)'$", events, re.M)))
    for rel in ("scripts/pricing.json", "scripts/README.md", f"{AGENT}/src/catalog/services.json", f"{AGENT}/src/audit/events.py"):
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL / rel, dst / rel)
    for name in ("ISOLATION", "MULTI_ACCOUNT", "OPERATIONS", "PLUGINS", "SERVICES"):
        write(dst, f"docs/{name}.md", moved((REAL / "docs" / f"{name}.md").read_text(encoding="utf-8")))
    write(dst, "docs/AUDIT.md", (REAL / "docs/AUDIT.md").read_text(encoding="utf-8") + "\n| " + ", ".join(f"`{a}`" for a in actions) + " | actions of the published version | success |\n")
    write(dst, "docs/COST_ESTIMATE.md", estimate_text())
    write(dst, "source/resources/lib/multi-account-quota-agent-parameters.ts", PARAMETERS)
    write(dst, f"{AGENT}/src/accounts/organizations.py", "MAX_ORGANIZATIONS = 10\nSCAN_QUERIES_PER_ACCOUNT_REGION = 1200\n")
    write(dst, f"{AGENT}/src/workloads/models.py", "MAX_WORKLOADS = 50\n")
    write(dst, f"{AGENT}/src/keys.py", "KEYS = ['REGISTRY', 'ACCOUNT#', 'ORG#', 'WORKLOAD', 'W#', 'WLSNAP#']\n")
    limitation = ("Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers "
                  "(the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. "
                  "A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. "
                  "Most of the AWS Elemental Media Services are in one of these two groups. "
                  "Check a service with the commands in docs/SERVICES.md before you rely on Multi-Account Quota Agent for it.")
    anchor = "services-that-publish-no-usage-data"
    linked = {"README.md": f"[docs/SERVICES.md](docs/SERVICES.md#{anchor})", "docs": f"[SERVICES.md](SERVICES.md#{anchor})"}

    def limitation_for(name):             # the pointer is a link in the README and in the documents of docs/, plain text in the console
        return limitation.replace("docs/SERVICES.md before", linked["README.md" if name == "README.md" else "docs"] + " before")

    write(dst, "frontend/src/pages/AboutPage.js", f"export const KNOWN_LIMITATION = '{limitation}';\n"
          + "\n".join(f"const l{i} = '{label}';" for i, label in enumerate(LABELS)))
    levers = "To limit the cost of an imported organization, create workloads and then turn the scan of All accounts off."
    labels = "\n".join(f"- `{label}`" for label in LABELS[:3])
    write(dst, "docs/SERVICES.md", (REAL / "docs/SERVICES.md").read_text(encoding="utf-8"))
    write(dst, "docs/MODELS.md", "# Models\n\n" + "\n\n".join(f"## {h}\n\nText." for h in (
        "What Multi-Account Quota Agent needs from a model", "The default and why", "The three id shapes", "Not supported in this release", "Look up an id",
        "Geography versus global", "Change the model", "Prices and the spend alarm", "Token usage and cost of the default",
        "Lifecycle and end of life", "Verify", "Troubleshooting", "Limits")).replace(
        "## The three id shapes\n\nText.", "## The three id shapes\n\nA foundation-model id, a geography profile id and a global profile id.").replace(
        "## Not supported in this release\n\nText.", "## Not supported in this release\n\nInference profile ARNs and application inference profiles are not supported.") + "\n")
    write(dst, "docs/ORGANIZATIONS.md", f"# Organizations\n\n{limitation_for('docs/ORGANIZATIONS.md')}\n\n{COVERAGE}\n\n{levers}\n\n### Limits\n\n| Label | Value | Constant |\n|---|---|---|\n"
          "| Organizations per hub | 10 | `MAX_ORGANIZATIONS` |\n| Metric queries per account and Region | 1,200 | `SCAN_QUERIES_PER_ACCOUNT_REGION` |\n\n"
          f"### Console labels\n\n{labels}\n")
    write(dst, "docs/WORKLOADS.md", f"# Workloads\n\n{limitation_for('docs/WORKLOADS.md')}\n\n{COVERAGE}\n\n### Limits\n\n| Label | Value | Constant |\n|---|---|---|\n| Workloads | 50 | `MAX_WORKLOADS` |\n\n"
          f"### Console labels\n\n{labels}\n")
    write(dst, "docs/IMPLEMENTATION_GUIDE.md", "# Guide\n\n" + limitation_for("docs/IMPLEMENTATION_GUIDE.md") + f"\n\n{COVERAGE}\n\nParameters: " + ", ".join(
        ("ModelId", "ProactiveModelId", "AllowedSpokeAccountIds", "AllowedOrganizationIds", "FleetScanSchedule", "FleetScanModelMaxPerDay",
         "BedrockHourlyUsdThreshold", "InputUsdPerMillion", "OutputUsdPerMillion")) + f".\n\n{levers}\n")
    write(dst, "docs/PERMISSIONS.md", "# Permissions\n\n| Sid | Actions |\n|---|---|\n| `ModelRead` | bedrock:InvokeModel |\n")
    write(dst, "source/resources/lib/policies.ts", 'new PolicyStatement({ sid: "ModelRead" });\n')
    write(dst, "docs/SECURITY_SCOPE.md", "# Security scope\n\n| # | Claim | Test |\n|---|---|---|\n| 1 | the registry test exists | `scripts/tests/test_x.py::test_the_claim` |\n"
          "| 2 | jest | jest `only /health is public` |\n| 3 | a check | verify check `model_probe` |\n")
    write(dst, "scripts/tests/test_x.py", "def test_the_claim():\n    pass\n")
    write(dst, "source/resources/__tests__/stack.test.ts", "it('only /health is public', () => {});\n")
    diagram(dst)
    write(dst, "docs/ARCHITECTURE.md", "# Architecture\n\n## State and data stores\n\n| Key | Holds |\n|---|---|\n| `ACCOUNT#` | accounts |\n| `W#` | workloads |\n\n"
          + "\n".join(f"- [{p}]({p})" for p in sorted(x.name for x in (dst / "docs").glob("*.md") if x.name != "ARCHITECTURE.md")) + f"\n\n" + f"![{ALT}](images/architecture.png)\n\n![{ALT}](images/scan-and-audit-flow.png)\n\n{limitation_for('docs/ARCHITECTURE.md')}\n\n{COVERAGE}\n")
    docs = sorted(x.name for x in (dst / "docs").glob("*.md"))
    write(dst, "README.md", "# Sample\n\nStart with docs/ARCHITECTURE.md, docs/IMPLEMENTATION_GUIDE.md and docs/COST_ESTIMATE.md.\n\n"
          + "\n".join(f"- [{p}](docs/{p})" for p in docs) + f"\n\n![{ALT}](docs/images/architecture.png)\n\n![{ALT}](docs/images/accounts-and-organizations.png)\n\n## Known limitations\n\n{limitation_for('README.md')}\n\n{levers}\n\n{COVERAGE}\n\n"
          + "| Parameter | Default | Allowed | Meaning |\n|---|---|---|---|\n" + "\n".join(f"| `{n}` | {'`rate(3 hours)`' if n == 'FleetScanSchedule' else 'x'} | | d |" for n in sorted(
              m for m in re.findall(r'(?:text|number)\("([A-Za-z]+)"', PARAMETERS))) + "\n")
    return dst


def run_selected(root: Path, *extra: str):
    environment = {**os.environ, "QS_REPO_ROOT": str(root)}
    return subprocess.run([sys.executable, "-m", "pytest", *(extra or SELECTION), "-q", "-p", "no:cacheprovider", "-x", "--no-header"],  # nosec B603 - fixed list, no shell  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit
                          capture_output=True, text=True, cwd=REAL, env=environment)


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    return build(tmp_path_factory.mktemp("model") / "export")


def test_the_documentation_tests_pass_on_the_model_tree(tree):
    result = run_selected(tree)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-1000:]
    assert "passed" in result.stdout and "failed" not in result.stdout


@pytest.mark.parametrize("breakage,expected", [
    (lambda r: (r / "docs/MODELS.md").write_text((r / "docs/MODELS.md").read_text().replace("## Verify", "## Check")), "test_models_doc_headings"),
    (lambda r: (r / "docs/WORKLOADS.md").write_text((r / "docs/WORKLOADS.md").read_text().replace("Most of the AWS Elemental Media Services", "Most services")), "test_known_limitation_everywhere"),
    (lambda r: (r / "docs/SERVICES.md").write_text((r / "docs/SERVICES.md").read_text() + "\nSee the commands in docs/SERVICES.md.\n"), "test_known_limitation_everywhere"),
    (lambda r: (r / "docs/ORGANIZATIONS.md").write_text((r / "docs/ORGANIZATIONS.md").read_text().replace("| 10 |", "| 11 |")), "test_limits_in_docs_equal_constants"),
    (lambda r: (r / "docs/ORGANIZATIONS.md").write_text((r / "docs/ORGANIZATIONS.md").read_text() + "- `No such label`\n"), "test_ui_labels_quoted_in_docs_exist_in_frontend"),
    (lambda r: (r / "docs/AUDIT.md").write_text((r / "docs/AUDIT.md").read_text().replace("`model.probe`", "`model_probe_x`")), "test_audit_actions_documented"),
    (lambda r: (r / "docs/IMPLEMENTATION_GUIDE.md").write_text("# Guide\n"), "test_docs_name_the_all_accounts_scan_switch"),
    (lambda r: (r / "docs/PERMISSIONS.md").write_text("# Permissions\n"), "test_permissions_doc_lists_every_policy_statement"),
    (lambda r: (r / "docs/SECURITY_SCOPE.md").write_text((r / "docs/SECURITY_SCOPE.md").read_text().replace("test_the_claim", "test_gone")),
     "test_every_claim_of_the_security_scope_names_a_test_that_exists"),
    (lambda r: (r / "docs/ARCHITECTURE.md").write_text((r / "docs/ARCHITECTURE.md").read_text().replace("`W#`", "`GHOST#`")), "test_state_key_prefixes_in_architecture_exist"),
    (lambda r: (r / "docs/ORGANIZATIONS.md").write_text((r / "docs/ORGANIZATIONS.md").read_text().replace("23 runs, about 70 hours", "25 runs, about 75 hours")),
     "test_coverage_time_is_given_with_the_formula_the_regions_and_the_cost_cap_as_a_curve"),
    (lambda r: (r / "docs/COST_ESTIMATE.md").write_text((r / "docs/COST_ESTIMATE.md").read_text().replace("| sonnet |", "| sonnet-x |", 1)), "test_model_class_table_equals_pricing_json"),
    (lambda r: (r / "docs/COST_ESTIMATE.md").write_text((r / "docs/COST_ESTIMATE.md").read_text().replace("Opus is not priced", "") + "\nClaude Opus costs 15 USD per million tokens.\n"), "test_no_invented_price"),
    (lambda r: png(r / "docs/images/architecture.png", 1200), "test_each_diagram_png_exists_and_has_the_size_of_its_design"),
    (lambda r: png(r / "docs/images/scan-and-audit-flow.png", 100, 100), "test_each_diagram_png_exists_and_has_the_size_of_its_design"),
    (lambda r: (r / "docs/images/diagrams/architecture.py").write_text("import os\nfrom diagrams import Diagram\nNAME = 'architecture'\n"),
     "test_each_diagram_has_a_generator_script_with_the_license_header_and_no_other_import"),
    (lambda r: (r / "docs/images/diagrams/scan_and_audit_flow.py").write_text(
        (r / "docs/images/diagrams/scan_and_audit_flow.py").read_text() + "import requests\n"),
     "test_each_diagram_has_a_generator_script_with_the_license_header_and_no_other_import"),
    (lambda r: (r / "docs/images/diagrams/README.md").unlink(), "test_the_generator_folder_has_a_readme_that_names_every_script_and_picture"),
    (lambda r: (r / "docs/images/architecture.dot").write_text("digraph G {}\n"), "test_no_graphviz_source_file_and_no_mention_of_one"),
    (lambda r: (r / "docs/ARCHITECTURE.md").write_text((r / "docs/ARCHITECTURE.md").read_text() + "\nThe picture is rendered from docs/images/architecture.dot.\n"),
     "test_no_graphviz_source_file_and_no_mention_of_one"),
    (lambda r: (r / "README.md").write_text((r / "README.md").read_text() + "\n![Short](docs/images/architecture.png)\n"),
     "test_every_markdown_image_points_to_an_existing_file_and_has_an_alt_text"),
    (lambda r: (r / "README.md").write_text((r / "README.md").read_text() + f"\n![{ALT}](https://example.com/picture.png)\n"),
     "test_every_markdown_image_points_to_an_existing_file_and_has_an_alt_text"),
    (lambda r: (r / "README.md").write_text((r / "README.md").read_text().replace(f"![{ALT}](docs/images/accounts-and-organizations.png)", "")),
     "test_the_published_documents_show_every_picture_with_its_alt_text"),
    (lambda r: (r / "README.md").write_text("# Sample\n\nNo priority documents here.\n"), "test_readme_names_the_three_priority_documents_in_the_first_40_lines"),
    (lambda r: (r / "docs/WORKLOADS.md").write_text((r / "docs/WORKLOADS.md").read_text() + "\nIt works!\n"), "test_style_rules"),
    (lambda r: (r / "docs/WORKLOADS.md").write_text((r / "docs/WORKLOADS.md").read_text() + "\nSee `tests/unit/workloads/test_workloads_access.py::test_ghost`.\n"),
     "test_every_test_that_a_document_names_exists"),
    (lambda r: (r / "docs/WORKLOADS.md").write_text((r / "docs/WORKLOADS.md").read_text() + "\nSee the check LIVE-99.\n"),
     "test_no_document_names_a_live_check_id"),
])
def test_each_documentation_test_fails_when_its_convention_is_broken(tmp_path, breakage, expected):
    root = build(tmp_path / "export")
    breakage(root)
    result = run_selected(root)
    assert result.returncode != 0 and expected in result.stdout, result.stdout[-2500:]


def test_the_scripts_readme_names_every_check_and_group_of_the_registry():
    text = (REAL / "scripts/README.md").read_text(encoding="utf-8")
    assert [s.id for s in REGISTRY if f"`{s.id}`" not in text] == []
