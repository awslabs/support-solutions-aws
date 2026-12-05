# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

import measure_cost as mc

PRICING = mc.load_pricing()
SONNET = "us.anthropic.claude-sonnet-4-6"

# The four demo questions of the first recorded measurement (docs/COST_ESTIMATE.md, section 13).
MEASURED = mc.Tokens(input_tokens=55571, output_tokens=1997, invocations=8)
REPORTS = [
    "REPORT RequestId: a Duration: 8112.77 ms Billed Duration: 10934 ms Memory Size: 1024 MB "
    "Max Memory Used: 164 MB Init Duration: 2820.94 ms",
    "REPORT RequestId: b Duration: 13056.01 ms Billed Duration: 13057 ms Memory Size: 1024 MB Max Memory Used: 168 MB",
    "REPORT RequestId: c Duration: 10188.35 ms Billed Duration: 10189 ms Memory Size: 1024 MB Max Memory Used: 169 MB",
    "REPORT RequestId: d Duration: 9138.94 ms Billed Duration: 9139 ms Memory Size: 1024 MB Max Memory Used: 169 MB",
]


def parsed_reports():
    return [mc.parse_report_line(line) for line in REPORTS]


def test_bedrock_cost_reproduces_the_measured_mean_per_question():
    cost = mc.bedrock_cost_usd(mc.model_price(PRICING, SONNET), MEASURED)
    assert cost / 4 == pytest.approx(0.0541, abs=0.0001)


def test_cache_tokens_are_priced_at_their_own_rates():
    price = mc.model_price(PRICING, SONNET)
    cost = mc.bedrock_cost_usd(price, mc.Tokens(cache_read_tokens=1_000_000, cache_write_tokens=1_000_000))
    assert cost == pytest.approx(0.33 + 4.125)


def test_unknown_model_id_is_a_clear_error():
    with pytest.raises(mc.MeasureError, match="No list price"):
        mc.model_price(PRICING, "anthropic.claude-unknown")


def test_parse_report_line_reads_duration_billed_and_init():
    parsed = mc.parse_report_line(REPORTS[0])
    assert parsed == {"duration_ms": 8112.77, "billed_ms": 10934.0, "memory_mb": 1024.0,
                      "max_memory_mb": 164.0, "init_ms": 2820.94}


def test_parse_report_line_without_init_has_no_init_key():
    assert "init_ms" not in mc.parse_report_line(REPORTS[1])


@pytest.mark.parametrize("line", ["START RequestId: x", "", "REPORT RequestId: x Duration: 1 ms", "plain text"])
def test_parse_report_line_ignores_other_lines(line):
    assert mc.parse_report_line(line) is None


def test_lambda_cost_matches_the_measured_cost_per_question():
    cost = mc.lambda_cost_usd(PRICING, parsed_reports(), "x86")
    assert cost["billed_gb_seconds"] == pytest.approx(43.319, abs=0.001)
    assert cost["total_usd"] / 4 == pytest.approx(0.000181, abs=0.000001)


def test_arm_is_cheaper_than_x86():
    reports = parsed_reports()
    assert mc.lambda_cost_usd(PRICING, reports, "arm")["total_usd"] < mc.lambda_cost_usd(PRICING, reports, "x86")["total_usd"]


def test_guardrail_cost_prices_each_policy_and_skips_unknown_ones():
    cost = mc.guardrail_cost_usd(PRICING, {"ContentPolicy": 2000, "SensitiveInformationPolicy": 1000, "TopicPolicy": 5000})
    assert cost == pytest.approx(2 * 0.15 + 0.10)


def test_project_monthly_adds_fixed_and_variable_cost():
    rows = mc.project_monthly(0.05, 20.0, [10, 1000])
    assert rows[0]["total_usd"] == 35.0 and rows[0]["variable_usd"] == 15.0
    assert rows[1]["total_usd"] == 1520.0 and rows[1]["variable_share_pct"] == 98.7


def test_summarize_combines_models_lambda_and_guardrail():
    summary = mc.summarize(PRICING, {SONNET: MEASURED}, parsed_reports(), 4, guardrail_units={"ContentPolicy": 124})
    assert summary["tokens_per_question"]["input"] == 13893
    assert summary["tokens_per_question"]["output"] == 499
    assert summary["model_calls_per_question"] == 2.0
    assert summary["lambda"]["cold_starts"] == 1
    assert summary["usd_per_question"] == pytest.approx(0.0541 + 0.000181 + 124 / 1000 * 0.15 / 4, abs=0.0001)
    json.dumps(summary)


def test_summarize_rejects_an_empty_window():
    with pytest.raises(mc.MeasureError, match="no questions"):
        mc.summarize(PRICING, {SONNET: mc.Tokens()}, [], 0)


def test_cloudwatch_period_stays_under_the_datapoint_cap():
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    assert mc.cloudwatch_period(start, start + timedelta(minutes=20)) == 60
    assert mc.cloudwatch_period(start, start + timedelta(days=7)) == 420
    assert 7 * 24 * 3600 / mc.cloudwatch_period(start, start + timedelta(days=7)) <= 1440


def test_parse_time_assumes_utc_without_offset():
    assert mc.parse_time("2026-10-08T07:30:00").tzinfo == timezone.utc
    assert mc.parse_time("2026-10-08T07:30:00Z") == mc.parse_time("2026-10-08T09:30:00+02:00")


@mock_aws
def test_fetch_model_tokens_sums_the_model_series_only():
    cw = boto3.client("cloudwatch", region_name="us-east-1")
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    for model, value in ((SONNET, 100.0), ("other-model", 7.0)):
        cw.put_metric_data(Namespace="AWS/Bedrock", MetricData=[
            {"MetricName": "InputTokenCount", "Dimensions": [{"Name": "ModelId", "Value": model}],
             "Timestamp": now - timedelta(minutes=2), "Value": value},
            {"MetricName": "InputTokenCount", "Dimensions": [{"Name": "ModelId", "Value": model}],
             "Timestamp": now - timedelta(minutes=1), "Value": value},
        ])
    tokens = mc.fetch_model_tokens(cw, SONNET, now - timedelta(minutes=10), now)
    assert tokens.input_tokens == 200
    assert tokens.output_tokens == 0


@mock_aws
def test_fetch_guardrail_units_uses_policy_series_and_ignores_per_guardrail_series():
    cw = boto3.client("cloudwatch", region_name="us-east-1")
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    ts = now - timedelta(minutes=1)
    cw.put_metric_data(Namespace="AWS/Bedrock/Guardrails", MetricData=[
        {"MetricName": "TextUnitCount", "Timestamp": ts, "Value": 31.0,
         "Dimensions": [{"Name": "GuardrailPolicyType", "Value": "ContentPolicy"},
                        {"Name": "Operation", "Value": "ApplyGuardrail"}]},
        {"MetricName": "TextUnitCount", "Timestamp": ts, "Value": 62.0,
         "Dimensions": [{"Name": "GuardrailArn", "Value": "arn:aws:bedrock:us-east-1:111122223333:guardrail/x"},
                        {"Name": "GuardrailVersion", "Value": "1"}]},
    ])
    units = mc.fetch_guardrail_units(cw, ["ContentPolicy", "SensitiveInformationPolicy"], now - timedelta(minutes=5), now)
    assert units == {"ContentPolicy": 31.0}


@mock_aws
def test_fetch_reports_returns_only_report_lines():
    logs = boto3.client("logs", region_name="us-east-1")
    logs.create_log_group(logGroupName="/aws/lambda/agent")
    logs.create_log_stream(logGroupName="/aws/lambda/agent", logStreamName="s")
    now = datetime.now(timezone.utc)
    ms = int(now.timestamp() * 1000)
    logs.put_log_events(logGroupName="/aws/lambda/agent", logStreamName="s", logEvents=[
        {"timestamp": ms, "message": "START RequestId: a"},
        {"timestamp": ms + 1, "message": REPORTS[0]},
        {"timestamp": ms + 2, "message": REPORTS[1]},
    ])
    found = mc.fetch_reports(logs, "/aws/lambda/agent", now - timedelta(minutes=5), now + timedelta(minutes=5))
    assert [r["billed_ms"] for r in found] == [10934.0, 13057.0]


class FakeCloudFormation:
    def __init__(self, outputs):
        self.outputs = outputs

    def describe_stacks(self, StackName):
        return {"Stacks": [{"Outputs": self.outputs}]}


class FakeLambda:
    def __init__(self, config):
        self.config = config

    def get_function_configuration(self, FunctionName):
        return self.config


def test_resolve_function_reads_the_stack_output_and_the_configured_log_group():
    cfn = FakeCloudFormation([{"OutputKey": "AgentFunctionName", "OutputValue": "fn-1"}])
    lam = FakeLambda({"LoggingConfig": {"LogGroup": "/custom/group"}, "Architectures": ["arm64"], "MemorySize": 512})
    resolved = mc.resolve_function(cfn, lam, "stack", None)
    assert resolved == {"function_name": "fn-1", "log_group": "/custom/group", "memory_mb": 512, "architecture": "arm"}


def test_resolve_function_falls_back_to_the_default_log_group():
    resolved = mc.resolve_function(None, FakeLambda({"Architectures": ["x86_64"]}), None, "fn-2")
    assert resolved["log_group"] == "/aws/lambda/fn-2" and resolved["architecture"] == "x86"


def test_resolve_function_needs_a_stack_or_a_function_name():
    with pytest.raises(mc.MeasureError, match="--stack or --function-name"):
        mc.resolve_function(None, None, None, None)


def test_resolve_function_reports_a_stack_without_the_output():
    with pytest.raises(mc.MeasureError, match="AgentFunctionName"):
        mc.resolve_function(FakeCloudFormation([]), None, "stack", None)


def test_render_mentions_the_basis_and_every_scenario():
    text = mc.render(mc.summarize(PRICING, {SONNET: MEASURED}, parsed_reports(), 4))
    assert "not a bill" in text and "1000 questions/day" in text and "13,893 in" in text


# ---------------------------------------------------------------------------------------------------------------------
# Fixed monthly cost: data in pricing.json, never a constant in the script.
# ---------------------------------------------------------------------------------------------------------------------
FIXED = PRICING["fixed"]
ITEM_FIELDS = {"id", "item", "quantity", "unit", "unit_price_usd", "monthly_usd", "kind", "basis", "source", "read"}


def test_every_fixed_line_has_item_quantity_unit_price_monthly_source_and_date():
    assert FIXED["items"], "the fixed section must list the lines"
    for item in FIXED["items"]:
        assert ITEM_FIELDS <= set(item), item["id"]
        assert item["kind"] in {"template", "modelled", "assumed"}, item["id"]
        assert "https://" in item["source"], item["id"]
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", item["read"]), item["id"]


def test_monthly_usd_is_quantity_times_unit_price_for_every_line():
    for item in FIXED["items"]:
        assert item["monthly_usd"] == pytest.approx(item["quantity"] * item["unit_price_usd"], abs=0.0001), item["id"]


def test_line_ids_are_unique():
    ids = [item["id"] for item in FIXED["items"]]
    assert len(ids) == len(set(ids))


def test_default_fixed_monthly_is_computed_from_the_file_not_typed_in():
    total = round(sum(item["monthly_usd"] for item in FIXED["items"]), 2)
    assert mc.fixed_monthly_usd(PRICING) == total
    assert mc.DEFAULT_FIXED_MONTHLY_USD == total
    assert total != 21.59  # the first build's figure, which still carried the removed self-poller
    assert not re.search(r"21\.59", Path(mc.__file__).read_text(encoding="utf-8"))


def test_fixed_total_can_be_recomputed_from_a_changed_file():
    changed = json.loads(json.dumps(PRICING))
    changed["fixed"]["items"][0]["monthly_usd"] += 10
    assert mc.fixed_monthly_usd(changed) == pytest.approx(mc.fixed_monthly_usd(PRICING) + 10, abs=0.01)


def test_free_tier_total_is_lower_than_the_list_total_and_never_negative():
    assert 0 < mc.fixed_monthly_usd(PRICING, free_tier=True) < mc.fixed_monthly_usd(PRICING)
    for item in FIXED["items"]:
        assert 0 <= item.get("free_tier_usd", 0) <= item["monthly_usd"] + 1e-9, item["id"]


def test_the_removed_self_poller_has_no_fixed_line():
    text = json.dumps(FIXED["items"]).lower()
    assert "poller" not in text


def test_the_certain_part_of_the_fixed_cost_is_the_template_counts_times_list_price():
    by_id = {item["id"]: item for item in FIXED["items"]}
    counts = FIXED["template_counts"]
    assert by_id["kms_customer_managed_keys"]["quantity"] == counts["kms_keys"]
    assert by_id["cloudwatch_alarm_metrics"]["quantity"] == counts["cloudwatch_alarm_metrics"]
    assert by_id["cloudwatch_dashboard"]["quantity"] == counts["cloudwatch_dashboards"]
    assert by_id["waf_web_acl"]["quantity"] == counts["waf_web_acls"]
    assert by_id["waf_rules"]["quantity"] == counts["waf_rules"]
    assert by_id["apigateway_detailed_metrics"]["quantity"] == counts["api_gateway_detailed_metric_series"] == 0
    assert mc.fixed_monthly_by_kind(PRICING)["template"] == pytest.approx(3.00 + 1.90 + 3.00 + 5.00 + 3.00)


PARAMETERS_TS = Path(__file__).resolve().parents[2] / "source/resources/lib/multi-account-quota-agent-parameters.ts"
SCHEDULE = FIXED["schedule"]


def cdk_default_schedule() -> str:
    source = PARAMETERS_TS.read_text(encoding="utf-8")
    return re.search(r'text\("FleetScanSchedule",.*?default:\s*"([^"]+)"', source, re.S).group(1)


@pytest.mark.parametrize("schedule,expected", [
    ("rate(1 hour)", 720), ("rate(3 hours)", 240), ("rate(6 hours)", 120), ("rate(1 day)", 30), ("rate(30 minutes)", 1440),
])
def test_scans_per_month_of_rate_expressions(schedule, expected):
    assert mc.scans_per_month(schedule) == expected


def test_scans_per_month_rejects_cron_expressions():
    with pytest.raises(mc.MeasureError, match="rate"):
        mc.scans_per_month("cron(0 * * * ? *)")


def test_the_priced_schedule_is_the_default_of_the_stack_parameter():
    assert cdk_default_schedule() == "rate(3 hours)"
    assert SCHEDULE["fleet_scan_schedule"] == cdk_default_schedule()
    assert SCHEDULE["scans_per_month"] == mc.scans_per_month(cdk_default_schedule()) == 240


def test_fleet_scan_lines_follow_the_default_schedule():
    by_id = {item["id"]: item for item in FIXED["items"]}
    scans = SCHEDULE["scans_per_month"]
    assert by_id["fleet_scan_cloudwatch_reads"]["quantity"] == scans * SCHEDULE["usage_metric_queries_per_scan"] == 288000
    assert by_id["fleet_scan_cloudwatch_reads"]["monthly_usd"] == pytest.approx(2.88)
    assert by_id["fleet_scan_lambda"]["quantity"] == scans * SCHEDULE["seconds_per_scan"] * SCHEDULE["memory_gb"] == 14400
    assert by_id["fleet_scan_lambda"]["monthly_usd"] == pytest.approx(0.24, abs=0.001)
    # The model and Guardrail lines are daily ceilings, independent of the schedule.
    assert by_id["fleet_scan_model_ceiling"]["quantity"] == 4 * mc.DAYS_PER_MONTH
    # ProactiveModelId is empty by default, so the scan runs on ModelId: the default model id of the stack parameter.
    default_model = PRICING["models"]["global.anthropic.claude-sonnet-4-6"]
    assert by_id["fleet_scan_model_ceiling"]["unit_price_usd"] == pytest.approx(
        (8000 * default_model["input_per_million"] + 1000 * default_model["output_per_million"]) / 1_000_000, abs=0.00001)
    assert by_id["fleet_scan_model_ceiling"]["monthly_usd"] == pytest.approx(4.68, abs=0.001)
    # 120 calls x 33 text units x 2 policies, priced at the mean of the two Guardrail rates.
    assert by_id["fleet_scan_guardrail_ceiling"]["quantity"] == 4 * mc.DAYS_PER_MONTH * 33 * 2
    rates = PRICING["guardrails"]["per_1000_text_units"]
    assert by_id["fleet_scan_guardrail_ceiling"]["unit_price_usd"] == pytest.approx(sum(rates.values()) / len(rates) / 1000)
    # Free tier never removes more than the line costs.
    assert by_id["fleet_scan_lambda"]["free_tier_usd"] == pytest.approx(by_id["fleet_scan_lambda"]["monthly_usd"])


def test_schedule_alternatives_price_the_same_assumptions_at_other_cadences():
    lambda_rate = PRICING["lambda"]["gb_second_x86"]
    by_schedule = {alt["schedule"]: alt for alt in SCHEDULE["alternatives"]}
    assert {"rate(1 hour)", "rate(3 hours)", "rate(6 hours)"} <= set(by_schedule)
    for alt in SCHEDULE["alternatives"]:
        scans = mc.scans_per_month(alt["schedule"])
        assert alt["scans_per_month"] == scans
        assert alt["getmetricdata_usd"] == pytest.approx(scans * SCHEDULE["usage_metric_queries_per_scan"] / 1000 * 0.01, abs=0.005)
        assert alt["lambda_usd"] == pytest.approx(scans * SCHEDULE["seconds_per_scan"] * SCHEDULE["memory_gb"] * lambda_rate, abs=0.005)
    assert by_schedule["rate(1 hour)"]["getmetricdata_usd"] == 8.64
    assert by_schedule["rate(6 hours)"]["getmetricdata_usd"] == 1.44
    default = by_schedule[SCHEDULE["fleet_scan_schedule"]]
    by_id = {item["id"]: item for item in FIXED["items"]}
    assert default["getmetricdata_usd"] == pytest.approx(by_id["fleet_scan_cloudwatch_reads"]["monthly_usd"], abs=0.005)
    assert default["lambda_usd"] == pytest.approx(by_id["fleet_scan_lambda"]["monthly_usd"], abs=0.005)


def test_missing_fixed_section_is_a_clear_error():
    with pytest.raises(mc.MeasureError, match="no 'fixed' section"):
        mc.fixed_monthly_usd({"models": {}})


def test_print_fixed_needs_no_aws_and_prints_the_total(capsys):
    assert mc.main(["--print-fixed"]) == 0
    out = capsys.readouterr().out
    assert f"{mc.fixed_monthly_usd(PRICING):.2f}" in out
    assert "Total with the free tiers of a clean account" in out


def test_region_and_start_are_required_without_print_fixed():
    with pytest.raises(SystemExit):
        mc.main([])


def test_summarize_uses_the_computed_fixed_total_by_default():
    summary = mc.summarize(PRICING, {SONNET: MEASURED}, parsed_reports(), 4)
    assert summary["fixed_monthly_usd_assumed"] == mc.fixed_monthly_usd(PRICING)
    assert summary["monthly"][0]["fixed_usd"] == round(mc.fixed_monthly_usd(PRICING), 2)


# ---------------------------------------------------------------------------------------------------------------------
# Recorded measurements: the default build (headline, and the size of the cached prompt prefix) and the one cold question (a cross-check).
# ---------------------------------------------------------------------------------------------------------------------
def test_the_default_build_measurement_reproduces_the_recorded_per_question_figures():
    profile = mc.measured_profile(PRICING)
    assert profile["questions"] == 5
    assert profile["model_calls_per_question"] == pytest.approx(1.8)
    assert [round(profile[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")] == [3218, 403, 12035, 0]
    assert profile["bedrock_usd"] == pytest.approx(0.019308, abs=1e-6)
    assert profile["lambda_usd"] == pytest.approx(0.000106, abs=1e-6)
    assert profile["guardrail_usd"] == pytest.approx(0.0038, abs=1e-6)
    assert profile["measured_usd"] == pytest.approx(0.019414, abs=1e-6)


def test_the_default_build_was_measured_on_the_default_model_and_the_stack_default_agrees():
    record = PRICING["measured"][mc.PRIMARY_BUILD]
    assert record["model_id"] == mc.DEFAULT_MODEL_ID
    assert record["lambda"]["cold_starts"] == 0 and record["model_calls"] == 9 and record["window"].startswith("2026-10-15")
    tokens = mc.Tokens(**record["tokens_total"], invocations=record["model_calls"])
    assert mc.bedrock_cost_usd(mc.model_price(PRICING, record["model_id"]), tokens) == pytest.approx(0.096541, abs=1e-5)
    # The record names the stack it was measured on and says that build predates the release, so no reader takes it for the released code.
    assert "2026-10-14 from the default build of the code as it stood before the 1.0.0 release" in record["stack"]
    assert "the five questions were not asked again on the released code" in record["stack"]
    assert "the system prompt did not change" not in json.dumps(record)


def test_the_cold_question_is_the_only_other_record_and_it_wrote_the_prefix_that_the_warm_run_read():
    assert set(PRICING["measured"]) == {"note", "default_build", "cold_question", "modelled_per_answer"}
    cold = mc.measured_profile(PRICING, mc.COLD_QUESTION)
    # The first question after more than five quiet minutes: one light question, two model calls, one cache write and one cache read.
    assert [round(cold[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")] == [1206, 414, 6686, 6686]
    assert cold["questions"] == 1 and cold["model_calls_per_question"] == 2
    assert cold["bedrock_usd"] == pytest.approx(0.036906, abs=1e-6) and cold["lambda_usd"] == pytest.approx(0.000164, abs=1e-6)
    assert cold["guardrail_usd"] == pytest.approx(0.002, abs=1e-9) and cold["measured_usd"] + cold["guardrail_usd"] == pytest.approx(0.039071, abs=1e-6)
    record = PRICING["measured"][mc.COLD_QUESTION]
    assert record["model_id"] == mc.DEFAULT_MODEL_ID and record["window"].startswith("2026-10-15")
    assert record["model_calls"] == 2 and record["lambda"]["cold_starts"] == 1
    tokens = record["tokens_total"]
    assert mc.cache_prefix_tokens(PRICING, mc.COLD_QUESTION) == tokens["cache_write_tokens"] == tokens["cache_read_tokens"] == 6686


def test_every_model_call_of_a_recorded_run_read_or_wrote_the_whole_cached_prefix():
    """The prefix size is a recorded field; the totals of each record must agree with it (reads plus writes = calls x prefix)."""
    for build in (mc.PRIMARY_BUILD, mc.COLD_QUESTION):
        record = PRICING["measured"][build]
        totals = record["tokens_total"]
        assert totals["cache_read_tokens"] + totals["cache_write_tokens"] == record["model_calls"] * mc.cache_prefix_tokens(PRICING, build), build
    default = PRICING["measured"][mc.PRIMARY_BUILD]
    assert mc.cache_prefix_tokens(PRICING) == 6686 and default["tokens_total"]["cache_write_tokens"] == 0     # a warm run: reads only
    assert default["tokens_total"]["cache_read_tokens"] == 60174 == 9 * 6686
    assert mc.cache_prefix_tokens(PRICING, mc.COLD_QUESTION) == mc.cache_prefix_tokens(PRICING)               # the same prefix in both runs


def test_a_record_without_the_prefix_size_is_a_clear_error():
    with pytest.raises(mc.MeasureError, match="measured.default_build.cache_prefix_tokens"):
        mc.cache_prefix_tokens({"measured": {"default_build": {}}})


def test_answer_cost_bands_low_is_the_measurement_plus_the_request_charge_cold_writes_the_prefix_and_high_is_a_ceiling():
    bands = mc.answer_cost_bands(PRICING)
    modelled = PRICING["measured"]["modelled_per_answer"]
    profile = mc.measured_profile(PRICING)
    assert bands["low"] == pytest.approx(bands["measured"] + profile["guardrail_usd"] + modelled["requests_usd_per_answer"])
    input_side = profile["input_tokens"] + profile["cache_read_tokens"] + profile["cache_write_tokens"]
    price = mc.model_price(PRICING, mc.DEFAULT_MODEL_ID)
    assert bands["bedrock_high"] == pytest.approx((input_side * price["cache_write_per_million"] + 1500 * price["output_per_million"]) / 1_000_000)
    assert bands["input_side_tokens"] == pytest.approx(15252.4, abs=0.1)
    # A cold question writes the whole 6,686-token prefix at the cache-write price instead of reading it at the cache-read price.
    assert bands["cold_cache_write_tokens"] == 6686
    assert bands["cold_extra"] == pytest.approx(6686 * (price["cache_write_per_million"] - price["cache_read_per_million"]) / 1_000_000)
    assert bands["cold"] == pytest.approx(bands["low"] + bands["cold_extra"])
    assert round(bands["cold_extra"], 4) == 0.0231
    # The formula of docs/COST_ESTIMATE.md section 13 with the rounded tokens of one question: 3,218 input, 5,349 + 6,686 cached, 403 output.
    rounded = (3218 * 3.00 + (12035 - 6686) * 0.30 + 6686 * 3.75 + 403 * 15.00) / 1_000_000
    assert rounded == pytest.approx(0.04238, abs=1e-5) and bands["bedrock_cold"] == pytest.approx(rounded, abs=1e-5)
    assert round(bands["low"], 4) == 0.0232 and round(bands["cold"], 4) == 0.0463 and round(bands["high"], 4) == 0.0836
    assert bands["low"] < bands["cold"] < bands["high"]


def test_the_modelled_cold_figure_is_cross_checked_against_the_one_measured_cold_question():
    """The cold figure of the documents (0.0463 USD) is Modelled for an average question; the measured cold question (0.0391 USD) is a light one."""
    check = mc.cold_question_check(PRICING)
    bands = mc.answer_cost_bands(PRICING)
    assert round(check["all_in"], 4) == 0.0391 and round(check["bedrock"], 4) == 0.0369
    assert round(check["lambda"], 4) == 0.0002 and round(check["guardrail"], 4) == 0.002
    # The arithmetic of the Modelled figure, applied to the tokens of that question, gives its measured Bedrock cost: it wrote exactly the prefix.
    assert check["cache_write_tokens"] == check["prefix_tokens"] == 6686
    assert check["modelled_bedrock"] == pytest.approx(check["bedrock"], abs=1e-9)
    # The average question is dearer because it carries more input and output tokens (3,621 against 1,620), not because the arithmetic differs.
    assert check["average_cold_all_in"] == pytest.approx(bands["cold"]) and round(check["average_cold_all_in"], 4) == 0.0463
    assert check["input_plus_output_tokens"] == 1620 and round(check["average_input_plus_output_tokens"]) == 3621
    assert check["all_in"] < check["average_cold_all_in"] and bands["low"] < check["all_in"]


def test_the_cold_question_check_needs_the_guardrail_units_of_the_record():
    broken = json.loads(json.dumps(PRICING))
    del broken["measured"][mc.COLD_QUESTION]["guardrail_text_units"]
    with pytest.raises(mc.MeasureError, match="measured.cold_question holds no guardrail_text_units"):
        mc.cold_question_check(broken)


def test_prompt_caching_saves_more_than_half_of_the_bedrock_cost_of_the_measured_tokens():
    profile = mc.measured_profile(PRICING)
    price = mc.model_price(PRICING, mc.DEFAULT_MODEL_ID)
    input_side = profile["input_tokens"] + profile["cache_read_tokens"] + profile["cache_write_tokens"]
    without_cache = (input_side * price["input_per_million"] + profile["output_tokens"] * price["output_per_million"]) / 1_000_000
    assert without_cache == pytest.approx(0.0518, abs=0.0001)
    assert 1 - profile["bedrock_usd"] / without_cache == pytest.approx(0.627, abs=0.002)


def test_a_missing_measured_record_is_a_clear_error():
    with pytest.raises(mc.MeasureError, match="measured.default_build"):
        mc.measured_profile({"models": {}})
