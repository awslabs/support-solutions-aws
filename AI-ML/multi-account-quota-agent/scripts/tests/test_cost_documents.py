# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The cost document quotes the data file scripts/pricing.json, never a figure typed by hand.

The estimate is found at docs/COST_ESTIMATE.md; sections 12 to 15 of it carry the method behind the figures. The model-class table of
section 9.2 and the scale table of section 10 are compared with what ``measure_cost.py`` prints; no price is invented for a model the
data file does not hold.
"""

import json
import os
import re
from pathlib import Path

import pytest

import measure_cost as mc
from docs_support import SRC, module_constants, published_documents, section

REPO = Path(os.environ.get("QS_REPO_ROOT", Path(__file__).resolve().parents[2]))
ESTIMATE = "docs/COST_ESTIMATE.md"


def read(relative: str) -> str:
    """A document of the repository; ``COST_ESTIMATE.md`` resolves to wherever the estimate lives in this tree."""
    return (REPO / (ESTIMATE if relative == "COST_ESTIMATE.md" else relative)).read_text(encoding="utf-8")


def require(relative: str) -> str:
    """The same, with a failure that names the document when this tree does not hold it."""
    path = REPO / (ESTIMATE if relative == "COST_ESTIMATE.md" else relative)
    if not path.exists():
        pytest.fail(f"{relative} is missing from this tree")
    return path.read_text(encoding="utf-8")


def fixed_data() -> dict:
    return json.loads((REPO / "scripts/pricing.json").read_text(encoding="utf-8"))["fixed"]


def stack_schedule_default() -> str:
    source = (REPO / "source/resources/lib/multi-account-quota-agent-parameters.ts").read_text(encoding="utf-8")
    return re.search(r'text\("FleetScanSchedule",.*?default:\s*"([^"]+)"', source, re.S).group(1)


def test_cost_documents_quote_the_fixed_total_and_the_free_tier_total_of_the_data_file():
    import measure_cost as mc  # the same function the script uses, so rounding cannot differ

    pricing = mc.load_pricing()
    total = mc.fixed_monthly_usd(pricing)
    with_free_tier = mc.fixed_monthly_usd(pricing, free_tier=True)
    text = read("COST_ESTIMATE.md")
    assert f"{total:.2f}" in text
    assert f"{with_free_tier:.2f}" in text
    split = mc.fixed_monthly_by_kind(pricing)
    assert f"{split['template']:.2f}" in text and f"{split['assumed']:.2f}" in text


def test_no_cost_document_tells_the_history_of_an_earlier_build():
    """The published documents state the present figures; the total of an earlier build and its poller are not part of them."""
    for document in ("COST_ESTIMATE.md", "README.md", "docs/OPERATIONS.md", "docs/MODELS.md", "scripts/README.md"):
        text = read(document)
        assert "21.59" not in text, document
        assert not re.search(r"first build|earlier build|history, removed|\(history\)|current build", text, re.I), (document, re.search(r"first build|earlier build|history, removed|\(history\)|current build", text, re.I).group(0))
    estimate = read("COST_ESTIMATE.md")
    section = estimate[estimate.index("## 2. Fixed monthly cost"): estimate.index("## 3. Cost of one answer")]
    assert "poller" not in section.lower()


def test_the_fixed_table_has_one_row_per_data_line_with_the_same_monthly_usd():
    estimate = read("COST_ESTIMATE.md")
    section = estimate[estimate.index("## 2. Fixed monthly cost"): estimate.index("## 3. Cost of one answer")]
    rows = [
        line for line in section.splitlines()
        if line.startswith("| ") and not line.startswith("| Item") and "Total" not in line
    ]
    items = fixed_data()["items"]
    assert len(rows) == len(items)
    for row, item in zip(rows, items):
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        assert float(cells[3]) == pytest.approx(item["monthly_usd"], abs=0.0051), (cells[0], item["id"])


def test_operations_documents_every_alarm_the_stack_creates():
    operations = read("docs/OPERATIONS.md").lower()
    for phrase in ("api gateway 5xx", "api gateway latency", "agent duration", "25 seconds", "has no queue"):
        assert phrase in operations, phrase
    assert "agent and scanner queues" not in operations


def test_the_fleet_scan_default_is_the_same_in_the_stack_the_data_file_and_the_documents():
    default = stack_schedule_default()
    assert default == "rate(3 hours)"
    assert fixed_data()["schedule"]["fleet_scan_schedule"] == default
    readme = read("README.md")                  # the parameter table of the README carries the default
    assert re.search(rf"`FleetScanSchedule`[^\n]*`{re.escape(default)}`", readme)
    operations_row = next(line for line in read("docs/OPERATIONS.md").splitlines() if "`FleetScanSchedule`, `FLEET_SCAN_MODEL_MAX_PER_DAY`" in line)
    assert f"`{default}`" in operations_row
    assert f"FleetScanSchedule={default}" in read("COST_ESTIMATE.md")


def test_the_schedule_table_in_the_estimate_equals_the_data_file():
    estimate = read("COST_ESTIMATE.md")
    section = estimate[estimate.index("## 5. The scheduled fleet scan"): estimate.index("## 6. What is free")]
    for alternative in fixed_data()["schedule"]["alternatives"]:
        row = next(line for line in section.splitlines() if line.startswith(f"| `{alternative['schedule']}`"))
        together = alternative["getmetricdata_usd"] + alternative["lambda_usd"]
        for expected in (str(alternative["scans_per_month"]), f"{alternative['getmetricdata_usd']:.2f} USD",
                         f"{alternative['lambda_usd']:.2f} USD", f"{together:.2f} USD"):
            assert expected in row, (alternative["schedule"], expected)


def test_no_document_still_calls_the_fleet_scan_hourly_or_quotes_the_old_totals():
    for document in ("README.md", "COST_ESTIMATE.md", "docs/OPERATIONS.md", "docs/SERVICES.md", "scripts/README.md"):
        text = read(document)
        assert not re.search(r"hourly (fleet )?scan|every hour by default|720 (scans|runs|times)|runs hourly", text, re.I), document
        assert "29.84" not in text and "22.98" not in text, document
        assert "default `rate(6 hours)`" not in text and "`rate(1 hour)`, 4" not in text, document


def test_cost_documents_quote_the_per_answer_figures_of_the_recorded_measurement():
    import measure_cost as mc

    bands = mc.answer_cost_bands(mc.load_pricing())
    # The figures of the recorded measurement (a stack deployed from the default build of the code as it stood before this release), pinned:
    # Bedrock, Bedrock plus Lambda, all in warm, cold, high.
    assert [f"{bands[name]:.4f}" for name in ("bedrock_low", "measured", "low", "cold", "high")] == ["0.0193", "0.0194", "0.0232", "0.0463", "0.0836"]
    assert (f"{bands['lambda']:.6f}", f"{bands['guardrail']:.4f}") == ("0.000106", "0.0038")
    text = read("COST_ESTIMATE.md")
    for name in ("bedrock_low", "measured", "low", "cold", "high"):
        assert f"{bands[name]:.4f}" in text, name
    assert f"{bands['lambda']:.6f}" in text
    assert f"{bands['guardrail']:.4f}" in text


def test_the_cold_cache_figure_is_the_prefix_written_instead_of_read_and_the_one_measured_cold_question_is_the_cross_check():
    """A cold question writes the whole cached prefix (6,686 tokens) at the cache-write price instead of reading it: Modelled from the
    prefix size that the recorded measurement holds, never a typed number or the per-question average of another run. The one cold question
    that was measured (a light one, 0.0391 USD) is quoted beside it as Measured, and the documents say why it costs less."""
    pricing = mc.load_pricing()
    bands = mc.answer_cost_bands(pricing)
    check = mc.cold_question_check(pricing)
    prefix = f"{mc.cache_prefix_tokens(pricing):,}"
    default, cold_record = pricing["measured"][mc.PRIMARY_BUILD], pricing["measured"][mc.COLD_QUESTION]
    cold, extra, measured_cold = f"{bands['cold']:.4f}", f"{bands['cold_extra']:.4f}", f"{check['all_in']:.4f}"
    assert (prefix, cold, extra, measured_cold) == ("6,686", "0.0463", "0.0231", "0.0391")     # Modelled average, its extra, and the one measured cold question
    estimate = read("COST_ESTIMATE.md")
    paragraph = re.sub(r"\s+", " ", estimate[estimate.index("### A cold prompt cache"): estimate.index("## 4. Monthly totals")])     # the lines wrap
    for fragment in (prefix, f"{default['tokens_total']['cache_read_tokens']:,}", f"{default['model_calls']} model calls", cold, extra, "(Modelled",
                     f"{cold_record['tokens_total']['input_tokens']:,} input", f"{cold_record['tokens_total']['output_tokens']:,} output",
                     f"{measured_cold} USD all in (Measured)", f"{check['bedrock']:.4f} USD of Bedrock"):
        assert fragment in paragraph, f"the cold prompt cache paragraph does not state {fragment}"
    row = next(line for line in estimate.splitlines() if line.startswith("| Cold prompt cache"))
    assert prefix in row and f"| {cold} USD all in |" in row and row.rstrip().endswith("| modelled |"), row
    measured_row = next(line for line in estimate.splitlines() if line.startswith("| First question after more than five quiet minutes"))
    assert f"| {measured_cold} USD all in (" in measured_row and measured_row.rstrip().endswith("| measured |"), measured_row
    method = section(estimate, "13. How per-question cost was measured")
    assert method is not None, "the estimate has no section '## 13. How per-question cost was measured'"
    assert prefix in method and cold in method and measured_cold in method
    assert f"{bands['cold']:.3f}" in estimate, "the estimate does not quote the cold question to three decimals"
    assert f"{check['all_in']:.3f}" in estimate, "the estimate does not quote the measured cold question to three decimals"
    # A cold write averaged over five questions (1,017 tokens, 0.0261 USD) is not the cost of one cold question: no published document may quote it.
    for path in published_documents():
        text = path.read_text(encoding="utf-8")
        assert "1,017" not in text and not re.search(r"(?<![\d.])0\.026(?:1)?(?!\d)", text), path.name


def test_the_documents_say_that_the_measurement_ran_on_a_build_older_than_this_release():
    """The per-answer figures were measured on 2026-10-15 on a stack deployed on 2026-10-14, from the code as it stood before the 1.0.0
    release; the rename changed the solution name in the system prompt afterwards. Section 3 of the estimate dates that stack and that
    window once and says the build predates the release; every other section points at section 3 instead of repeating the dates. No
    document may claim the measurement was taken on the released build or that the prompt was untouched."""
    false_claim = re.compile(r"the system prompt did not change|changed (?:after that deployment )?only in comments"
                             r"|default build of version 1\.0\.0|default build \(version 1\.0\.0\)|default build, version 1\.0\.0"
                             r"|us-west-2 \(version 1\.0\.0\)", re.I)
    for path in published_documents():
        found = false_claim.search(re.sub(r"\s+", " ", path.read_text(encoding="utf-8")))     # the documents wrap their lines
        assert not found, (path.name, found and found.group(0))
    estimate = re.sub(r"\s+", " ", read("COST_ESTIMATE.md"))        # the document wraps its lines
    assert "stack deployed on 2026-10-14 in us-west-2, before this release (version 1.0.0)" in estimate, \
        "section 3 no longer says that the measured stack predates this release"
    assert "the agent code changed after it, including the name of the solution in the system prompt" in estimate \
        and "the five questions were not asked again on the released code" in estimate, \
        "section 3 no longer says what changed after the measured deployment"
    assert "on the stack of section 3 in us-west-2 whose questions selected the hub account only" in estimate, \
        "section 12 no longer states the conditions of the measurement"
    # Section 3 is the one place that dates the measurement; no other section repeats a run date.
    dated = [line for line in read("COST_ESTIMATE.md").splitlines() if re.search(r"(?:Measured|measured|deployed|scans?|turn|profile) on 20\d\d-\d\d-\d\d", line)]
    assert dated == ["Measured on 2026-10-15 between 08:11 and 08:13 UTC on a stack deployed on 2026-10-14 in us-west-2, before this release (version 1.0.0):"], dated


def test_the_scan_call_tokens_are_a_ceiling_and_the_documents_state_the_bounds_of_the_code():
    """About 8,000 input and 1,000 output tokens are priced for a scan call; the code puts at most 25 findings in the prompt and caps the answer."""
    if not (SRC / "fleet/summary.py").exists() or not (SRC / "agent/model_capabilities.py").exists():
        pytest.skip("the agent source is not part of this tree (a model tree of the documentation tests holds documents and data only)")
    constants = module_constants("fleet/summary.py", "agent/model_capabilities.py")
    findings, output = constants["MAX_FINDINGS_IN_PROMPT"], constants["SCAN_MAX_OUTPUT_TOKENS"]
    assert output < 1_000, "the answer cap of the scan call is no longer below the 1,000 output tokens that the estimate prices"
    estimate = read("COST_ESTIMATE.md")
    body = section(estimate, "9.3 The scan summary call (Assumed)", 3)
    scan = section(estimate, "13.2 The scheduled fleet scan", 3)
    assert body is not None and scan is not None
    for text in (body, scan):
        assert "ceiling" in text and f"at most {findings} findings" in text and f"{output} tokens" in text
    item = next(i for i in fixed_data()["items"] if i["id"] == "fleet_scan_model_ceiling")
    assert "ceiling" in item["basis"] and f"at most {findings} findings" in item["basis"] and f"{output} tokens" in item["basis"]


def test_the_query_counts_of_the_two_recorded_scans_are_quoted_alike_in_the_documents_and_the_data_file():
    """The audit record of a scan carries metric_queries; the two single scans recorded 421 and 2,949, which the 1,200 assumed figure lies between."""
    basis = next(i for i in fixed_data()["items"] if i["id"] == "fleet_scan_cloudwatch_reads")["basis"]
    assert fixed_data()["schedule"]["usage_metric_queries_per_scan"] == 1200
    assert 421 < 1200 < 2949 / 2
    for name, text in (("COST_ESTIMATE.md", read("COST_ESTIMATE.md")), ("pricing.json", basis)):
        assert "421" in text and "2,949" in text, name
        assert not re.search(r"(?:publish a usage metric|among the 23 default services) was not measured", re.sub(r"\s+", " ", text)), name
    assert "`metric_queries`" in read("COST_ESTIMATE.md"), "COST_ESTIMATE.md does not name the field metric_queries of the scan record"


def test_the_session_sentence_of_the_estimate_follows_the_low_case():
    """A 40-question session is 40 times the all-in low case (warm cache, default profile), on Sonnet and on Haiku 4.5."""
    pricing = mc.load_pricing()
    sonnet = 40 * mc.answer_cost_bands(pricing)["low"]
    haiku = 40 * mc.answer_cost_for_model(pricing, "global.anthropic.claude-haiku-4-5-20251001-v1:0")["all_in"]
    sentence = next(line for line in read("COST_ESTIMATE.md").splitlines() if "40-question session" in line or "A 40-question session" in line)
    assert f"{sonnet:.2f} USD on Sonnet" in sentence and f"{haiku:.2f} USD" in sentence, sentence


def test_the_default_models_answer_is_the_measured_one_and_the_documents_say_so():
    """The default model is the one that was measured (warm cache): its row is labelled Measured, the other rows Modelled."""
    pricing = mc.load_pricing()
    default = mc.answer_cost_for_model(pricing)
    assert pricing["measured"][mc.PRIMARY_BUILD]["model_id"] == mc.DEFAULT_MODEL_ID
    estimate = read("COST_ESTIMATE.md")
    assert f"{default['bedrock']:.4f}" in estimate
    assert f"{default['all_in']:.4f}" in estimate
    table = between(estimate, MODEL_CLASS_MARKERS)
    row = next(line for line in table.splitlines() if "(the default)" in line)
    assert "Measured" in row and "warm cache" in row and "Modelled" not in row
    assert "Measured tokens with a Modelled price" not in estimate, "the default row is measured now"
    for line in table.splitlines()[2:-1]:
        if "(the default)" not in line:
            assert "Modelled" in line, line


def test_the_projection_table_equals_the_data_file():
    import measure_cost as mc

    pricing = mc.load_pricing()
    bands = mc.answer_cost_bands(pricing)
    fixed = mc.fixed_monthly_usd(pricing)
    with_free_tier = mc.fixed_monthly_usd(pricing, free_tier=True)
    estimate = read("COST_ESTIMATE.md")
    section = estimate[estimate.index("## 4. Monthly totals"): estimate.index("### One stack per account")]
    rows = [line for line in section.splitlines() if re.match(r"\| [\d,]+ \|", line)]
    assert len(rows) == 4
    for row, per_day in zip(rows, (10, 50, 200, 1000)):
        cells = [cell.strip().replace("*", "").replace(",", "") for cell in row.strip("|").split("|")]
        month = per_day * mc.DAYS_PER_MONTH
        total_low = fixed + month * bands["low"]
        expected = [per_day, fixed, month * bands["low"], total_low, fixed + month * bands["high"],
                    month * bands["bedrock_low"] / total_low * 100, with_free_tier + month * bands["low"]]
        for index, value in enumerate(expected):
            cell = float(cells[index].split()[0])
            assert cell == pytest.approx(value, abs=0.5 if index == 5 else 0.006), (per_day, index, cells[index], value)


def test_the_token_cap_sentences_use_the_current_profile():
    import measure_cost as mc

    profile = mc.measured_profile(mc.load_pricing())
    tokens = sum(round(profile[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))   # the sum of the numbers the documents print
    questions = round(1_500_000 / tokens)
    assert questions == 96 and f"{tokens:,}" == "15,656"
    for document in ("docs/OPERATIONS.md", "COST_ESTIMATE.md"):
        text = read(document)
        assert f"about {questions} questions" in text, document
        assert f"{tokens:,} tokens" in text, document
        assert "14,350" not in text and "about 105" not in text, document
        assert "14,400 tokens" not in text.replace("default 14,400", ""), document
        assert "17,300" not in text and "about 87" not in text, document


# Every published document that quotes how long a 1,000-account fleet takes to cover.
COVERAGE_DOCUMENTS = ("COST_ESTIMATE.md", "docs/WORKLOADS.md", "docs/ORGANIZATIONS.md", "README.md", "docs/ARCHITECTURE.md",
                      "docs/IMPLEMENTATION_GUIDE.md")
# A run count next to the hours it takes: "8 runs, 24 hours", "8 runs (24 hours at ...", "23 runs\n(about 70 hours)".
RUNS_AND_HOURS = re.compile(r"(\d[\d,]*) runs?[\s,(]*(?:about\s+)?(\d[\d,]*) hours")
# Any other run count of prose, so that a figure no formula produces cannot hide by standing away from an hours figure. The
# lookahead keeps "section 4 runs it after the install" out: there "runs" is a verb.
RUN_COUNT = re.compile(r"(\d[\d,]*) runs?(?=\s*[,.;:)]|\s*\(|\s+a month|\s+of a month|\s+about)")


def _count(figure: str) -> int:
    return int(figure.replace(",", ""))


def test_coverage_time_is_given_with_the_formula_the_regions_and_the_cost_cap_as_a_curve():
    """Runs and hours follow from the 3,000-unit run capacity and the unit account x Region x service; the 376 USD cap is shown as a curve."""
    import math

    pricing = mc.load_pricing()
    assumed = pricing["scale"]["assumed"]
    tasks, services = assumed["tasks_per_run"], assumed["default_services"]
    # The capacity figure the documents quote is the one measure_cost.py computes and prints for the same fleet.
    one_region_runs = mc.scale_estimate(pricing, 1000, 1)["runs_to_cover_the_fleet"]
    three_region_runs = mc.scale_estimate(pricing, 1000, 3)["runs_to_cover_the_fleet"]
    assert (one_region_runs, three_region_runs) == (math.ceil(1000 * 1 * services / tasks), math.ceil(1000 * 3 * services / tasks))
    assert (one_region_runs, three_region_runs) == (8, 23)
    interval_hours = 3
    assert one_region_runs * interval_hours == 24 and round(three_region_runs * interval_hours, -1) == 70
    # The operational figure of the same fleet: the cursor moves by whole accounts, and the hub account is read first in every run
    # and sits outside the rotation (``_rotate`` of src/fleet/scanner.py), so a run covers one fewer of the others and a fleet of
    # 1,000 is covered in ceil((1,000 - 1) / (accounts a run - 1)) runs, the rotation formula of docs/WORKLOADS.md.
    accounts_per_run = tasks // (3 * services)
    rotation_runs = math.ceil((1000 - 1) / (accounts_per_run - 1))
    assert (accounts_per_run, rotation_runs, rotation_runs * interval_hours) == (43, 24, 72)
    # Both figures are published, each with its own hours; no document may carry a third.
    pairs = {(one_region_runs, one_region_runs * interval_hours), (three_region_runs, 70), (rotation_runs, rotation_runs * interval_hours)}
    both = {(three_region_runs, 70), (rotation_runs, rotation_runs * interval_hours)}
    counts = {runs for runs, _ in pairs} | {assumed["scans_per_month"]}
    capped = mc.scale_estimate(pricing, 1000, 1)["usd_capped_by_run_capacity"]
    documents = {name: require(name) for name in COVERAGE_DOCUMENTS}
    for name, document in documents.items():
        text = re.sub(r"\s+", " ", document)        # the README wraps its lines, so a sentence of it spans two
        assert "accounts x Regions x services / 3,000" in text, f"{name} gives no formula for the runs that cover a fleet"
        found = {(_count(runs), _count(hours)) for runs, hours in RUNS_AND_HOURS.findall(text)}
        assert both <= found, (
            f"{name} must give both figures for 1,000 accounts in three Regions: {three_region_runs} runs, about 70 hours from the "
            f"capacity formula, and {rotation_runs} runs, about {rotation_runs * interval_hours} hours in the rotation; it gives {sorted(found)}")
        assert found <= pairs, f"{name} states runs and hours that no formula produces: {sorted(found - pairs)}"
        stated = {_count(runs) for runs in RUN_COUNT.findall(text)}
        assert stated <= counts, f"{name} states a run count that no formula produces: {sorted(stated - counts)}"
        assert "23 to 24 runs" not in text, f"{name} hedges the two figures into one range instead of giving each with its reason"
    estimate = documents["COST_ESTIMATE.md"]
    for seconds, figure in ((2, capped), (1, capped * 2), (0.5, capped * 4)):
        assert f"{int(figure + 0.5):,}" in estimate, f"the cost cap at {seconds} second(s) a unit is {int(figure + 0.5):,} USD and is not quoted"      # rounded, not truncated
    assert "duration_ms / tasks_total" in estimate


def test_the_monthly_projection_names_the_profile_it_prices():
    estimate = read("COST_ESTIMATE.md")
    section_4 = estimate[estimate.index("## 4. Monthly totals"): estimate.index("### One stack per account")]
    assert "Priced on the default (global) profile" in section_4


# =================================================================================================================
# Model classes, scale, anchors, no invented price
# =================================================================================================================

MODEL_CLASS_MARKERS = ("<!-- model-class-table:start -->", "<!-- model-class-table:end -->")
SCALE_MARKERS = ("<!-- scale-table:start -->", "<!-- scale-table:end -->")
SECTION_HEADINGS = ("## 9. Choosing a model: token usage and cost by model class", "## 10. Many accounts, organizations and workloads: what scales",
                    "## 11. Evidence labels used in this document")


def between(text: str, markers) -> str:
    start, end = markers
    if start not in text or end not in text:
        return ""
    return text.split(start, 1)[1].split(end, 1)[0].strip()


def normalized(table: str) -> list:
    """The lines of a table without spacing differences and without case (a header may start with a capital letter)."""
    return [re.sub(r"\s+", " ", line.strip()).lower() for line in table.splitlines() if line.strip()]


def number(cell: str) -> float:
    return float(re.sub(r"[^\d.]", "", cell.split()[0]))


def parse_class_table(table: str) -> dict:
    """{model id: cells} of the priced rows of the model-class table, and the formula row under the key ``other``."""
    rows = {}
    for line in table.splitlines()[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        assert len(cells) == 9, f"a row of the model-class table has {len(cells)} cells, expected 9: {line[:80]}"
        ids = re.findall(r"`([^`]+)`", cells[1])
        rows[ids[0] if ids else "other"] = cells
    return rows


def test_model_class_table_equals_pricing_json():
    """The prices and the cost per answer of every priced model, and the formula row, equal what measure_cost.py computes from pricing.json."""
    text = read("COST_ESTIMATE.md")
    table = between(text, MODEL_CLASS_MARKERS)
    assert table, f"{ESTIMATE} section 9.2 has no table between {MODEL_CLASS_MARKERS[0]} and {MODEL_CLASS_MARKERS[1]}"
    assert normalized(table.splitlines()[0])[0].startswith("| class | profile | input | output | cache read | cache write | bedrock usd per answer with caching |")
    rows = parse_class_table(table)
    expected = {row["model_id"]: row for row in mc.model_classes(mc.load_pricing())}
    assert set(rows) - {"other"} == set(expected), f"the table lists {sorted(set(rows) - {'other'})}, pricing.json holds {sorted(expected)}; paste `measure_cost.py --print-model-classes`"
    for model_id, row in expected.items():
        cells = rows[model_id]
        assert cells[0].lower() == row["class"], model_id
        for index, key in ((2, "input"), (3, "output"), (4, "cache_read"), (5, "cache_write")):
            assert number(cells[index]) == pytest.approx(row[key], abs=1e-9), (model_id, key, cells[index])
        assert number(cells[6]) == pytest.approx(round(row["with_caching_usd"], 4), abs=1e-9), (model_id, "with caching", cells[6])
        assert number(cells[7]) == pytest.approx(round(row["without_caching_usd"], 4), abs=1e-9), (model_id, "without caching", cells[7])
        assert re.search(r"measured|modelled|assumed", cells[8], re.I), f"the label of {model_id} names no evidence class (Measured, Modelled, Assumed)"
    assert "other" in rows, "the table has no formula row for a model that pricing.json does not list"
    formula = " ".join(rows["other"])
    profile = mc.measured_profile(mc.load_pricing())
    input_side = sum(round(profile[k]) for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens"))     # the sum of the numbers the row prints
    for fragment in (f"{profile['input_tokens']:,.0f}", f"{profile['cache_read_tokens']:,.0f}", f"{profile['output_tokens']:,.0f}", f"{input_side:,}", "Pin", "Pout"):
        assert fragment in formula, f"the formula row does not show {fragment}"
    assert "assumed" in rows["other"][8].lower()


def test_scale_table_equals_pricing_json():
    pricing = mc.load_pricing()
    text = read("COST_ESTIMATE.md")
    body = section(text, "10. Many accounts, organizations and workloads: what scales")
    assert body is not None, f"{ESTIMATE} has no section '## 10. Many accounts, organizations and workloads: what scales'"
    table = between(body, SCALE_MARKERS)
    if table:   # the strict form: the table is the output of `measure_cost.py --print-scale-table`
        assert normalized(table) == normalized(mc.render_scale_table(pricing))
        return
    # Without markers the section must still quote the figures the data file produces (the two that must never be mixed up).
    one, three = mc.scale_estimate(pricing, 1000, 1), mc.scale_estimate(pricing, 1000, 3)
    for figure in (f"{one['usd_if_every_scan_completes']:,.0f}", f"{three['usd_if_every_scan_completes']:,.0f}", f"{one['usd_capped_by_run_capacity']:,.0f}"):
        assert figure in body, f"section 10 does not quote {figure} USD, which `measure_cost.py --scale` computes from pricing.json"
    assert "Assumed" in body


def test_scale_constants_equal_code():
    assumed = mc.load_pricing()["scale"]["assumed"]
    constants = module_constants("accounts/organizations.py")
    assert constants["SCAN_QUERIES_PER_ACCOUNT_REGION"] == assumed["usage_metric_queries_per_scan"]
    schedule = mc.load_pricing()["fixed"]["schedule"]
    assert (assumed["usage_metric_queries_per_scan"], assumed["scans_per_month"]) == (schedule["usage_metric_queries_per_scan"], schedule["scans_per_month"])
    assert "assumed until a live measurement" in assumed["basis"]


def test_cost_estimate_anchors():
    """The README quotes these lines and they are read with regular expressions; the estimate must keep them."""
    text = read("COST_ESTIMATE.md")
    assert re.search(r"All in, low case[^|]*\|\s*\*\*(\d\.\d+) USD\*\*", text), "the row 'All in, low case' with a bold USD figure is missing"
    assert re.search(r"\*\*Total at list price, no free tier\*\*[^\n]*?\*\*(\d+\.\d+)\*\*", text), "the bold 'Total at list price, no free tier' figure is missing"
    assert re.search(r"## 4\. Monthly totals.*?\n\| Questions per day.*?\n\n", text, re.S), "section 4 lacks the '| Questions per day' table"
    # The README repeats the same five facts (date, two times, version, number of questions): the words between "UTC" and "(version" may change.
    assert re.search(r"Measured on \d{4}-\d{2}-\d{2} between \d\d:\d\d and \d\d:\d\d UTC\b.{0,200}?\(version [\d.]+\):\s+\d+ demo questions", text, re.S), \
        "the dated measurement sentence 'Measured on YYYY-MM-DD between HH:MM and HH:MM UTC on a deployed stack of the default build (version X.Y.Z): N demo questions' is missing"
    missing = [h for h in SECTION_HEADINGS if h not in text]
    assert missing == [], f"{ESTIMATE} lacks the sections {missing}"
    assert "Older documents in this repository" not in text, "the sentence about older documents must be removed at the source"


PRICE_LIKE = re.compile(r"(\$\s*\d|\d\s*USD|USD\s*\d|per million)", re.I)
UNPRICED_FAMILY = re.compile(r"\b(opus|nova|llama|mistral|deepseek|qwen|gpt-oss|claude[ -]?5|sonnet[ -]?5|haiku[ -]?5\.5)\b", re.I)
NO_PRICE_WORDS = re.compile(r"(not priced|no price|price not set|unpriced|nothing is invented|no list price|read the price|you read|price you|not set)", re.I)


def test_no_invented_price():
    pricing = mc.load_pricing()
    assert pricing.get("fetched") and pricing.get("sources"), "pricing.json must record when and where its prices were read"
    for model_id, entry in pricing["models"].items():
        assert entry.get("basis"), f"the price of {model_id} has no recorded basis"
        assert entry.get("class") in {"sonnet", "haiku"}, f"{model_id} has no class"
        assert all(entry[k] > 0 for k in ("input_per_million", "output_per_million", "cache_read_per_million", "cache_write_per_million")), model_id
    table = between(read("COST_ESTIMATE.md"), MODEL_CLASS_MARKERS)
    if table:
        listed = set(re.findall(r"`([^`]+)`", "\n".join(line for line in table.splitlines()[2:-1])))
        assert listed == set(pricing["models"]), f"the class table lists {sorted(listed)} but pricing.json holds {sorted(pricing['models'])}"
    problems = []
    for name in (ESTIMATE, "docs/MODELS.md"):
        path = REPO / name
        if not path.exists():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if UNPRICED_FAMILY.search(line) and PRICE_LIKE.search(line) and not NO_PRICE_WORDS.search(line):
                problems.append(f"{name}:{number}: {line.strip()[:120]}")
    assert problems == [], "a price is quoted for a model the data file does not price:\n  " + "\n  ".join(problems)
