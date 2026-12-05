# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Additions to measure_cost.py for the second round of features: any model id, prices from the command line, tokens only, the model-class table and the scale estimate."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import measure_cost as mc

PRICING = mc.load_pricing()
GLOBAL_SONNET = "global.anthropic.claude-sonnet-4-6"
UNLISTED = "amazon.nova-pro-v1:0"
TOKENS = mc.Tokens(input_tokens=1000, output_tokens=100, cache_read_tokens=0, cache_write_tokens=0, invocations=2)


# --- fakes for main() --------------------------------------------------------------------------------------------------


class FakeCloudFormation:
    def __init__(self, outputs):
        self.outputs = outputs

    def describe_stacks(self, StackName):
        return {"Stacks": [{"Outputs": [{"OutputKey": k, "OutputValue": v} for k, v in self.outputs.items()]}]}


class FakeLambda:
    def get_function_configuration(self, FunctionName):
        return {"LoggingConfig": {"LogGroup": "/aws/lambda/agent"}, "Architectures": ["x86_64"], "MemorySize": 1024}


class FakeCloudWatch:
    """Serves AWS/Bedrock series for the model ids in ``series`` ({model_id: {metric: value}}); records the ids asked for."""

    def __init__(self, series):
        self.series = series
        self.asked = []

    def get_metric_statistics(self, Namespace, MetricName, Dimensions, StartTime, EndTime, Period, Statistics):
        model_id = Dimensions[0]["Value"]
        self.asked.append(model_id)
        value = self.series.get(model_id, {}).get(MetricName)
        return {"Datapoints": [{"Sum": value, "Timestamp": StartTime}] if value is not None else []}


class FakeLogs:
    def get_paginator(self, name):
        class Pages:
            def paginate(self, **kwargs):
                return [{"events": [{"message": "REPORT RequestId: a Duration: 1000 ms Billed Duration: 1000 ms Memory Size: 1024 MB "
                                                "Max Memory Used: 100 MB"}]}]
        return Pages()


class FakeSession:
    def __init__(self, outputs, series):
        self.cloudwatch = FakeCloudWatch(series)
        self.clients = {"cloudformation": FakeCloudFormation(outputs), "lambda": FakeLambda(), "cloudwatch": self.cloudwatch, "logs": FakeLogs()}

    def client(self, name):
        return self.clients[name]


def run_main(monkeypatch, argv, outputs=None, series=None):
    session = FakeSession(outputs if outputs is not None else {"AgentFunctionName": "agent"}, series or {})
    import boto3
    monkeypatch.setattr(boto3, "Session", lambda **kwargs: session)
    base = ["--stack", "s", "--region", "us-east-1", "--start", "2026-10-09T10:00:00Z", "--end", "2026-10-09T10:10:00Z"]
    return mc.main(base + argv), session


# --- model ids and prices ----------------------------------------------------------------------------------------------


def test_the_default_model_id_is_the_global_sonnet_profile_of_the_stack_parameter():
    assert mc.DEFAULT_MODEL_ID == GLOBAL_SONNET
    assert GLOBAL_SONNET in PRICING["models"]


def test_model_id_defaults_to_the_effective_model_id_output_of_the_stack(monkeypatch, capsys):
    outputs = {"AgentFunctionName": "agent", "EffectiveModelId": "us.anthropic.claude-sonnet-4-6"}
    status, session = run_main(monkeypatch, ["--questions", "1"], outputs, {"us.anthropic.claude-sonnet-4-6": {"InputTokenCount": 10.0}})
    assert status == 0
    assert set(session.cloudwatch.asked) == {"us.anthropic.claude-sonnet-4-6"}


def test_without_the_output_or_a_flag_the_default_model_id_is_used(monkeypatch):
    status, session = run_main(monkeypatch, ["--questions", "1"])
    assert status == 0 and set(session.cloudwatch.asked) == {GLOBAL_SONNET}


def test_an_explicit_model_id_wins_over_the_stack_output(monkeypatch):
    outputs = {"AgentFunctionName": "agent", "EffectiveModelId": GLOBAL_SONNET}
    status, session = run_main(monkeypatch, ["--questions", "1", "--model-id", "us.anthropic.claude-haiku-4-5-20251001-v1:0"], outputs)
    assert status == 0 and set(session.cloudwatch.asked) == {"us.anthropic.claude-haiku-4-5-20251001-v1:0"}


def test_a_model_without_a_price_fails_with_a_clear_message_and_no_aws_read(monkeypatch, capsys):
    status, session = run_main(monkeypatch, ["--questions", "1", "--model-id", UNLISTED])
    assert status == 2
    assert session.cloudwatch.asked == []
    err = capsys.readouterr().err
    assert "No list price for model id" in err and "--price-in" in err and "--tokens-only" in err


def test_model_price_never_invents_a_price():
    with pytest.raises(mc.MeasureError, match="No list price for model id"):
        mc.model_price(PRICING, UNLISTED)
    with pytest.raises(mc.MeasureError, match="No list price for model id"):
        mc.model_price(PRICING, UNLISTED, {"input_per_million": 1.0})   # an output price is missing: still no price


def test_prices_from_the_command_line_complete_a_model_and_use_the_claude_cache_ratios(monkeypatch, capsys):
    price = mc.model_price(PRICING, UNLISTED, {"input_per_million": 0.8, "output_per_million": 3.2})
    assert price["cache_read_per_million"] == pytest.approx(0.08) and price["cache_write_per_million"] == pytest.approx(1.0)
    explicit = mc.model_price(PRICING, UNLISTED, {"input_per_million": 0.8, "output_per_million": 3.2,
                                                  "cache_read_per_million": 0.2, "cache_write_per_million": 0.9})
    assert (explicit["cache_read_per_million"], explicit["cache_write_per_million"]) == (0.2, 0.9)
    status, _ = run_main(monkeypatch, ["--questions", "1", "--model-id", UNLISTED, "--price-in", "0.8", "--price-out", "3.2"],
                         series={UNLISTED: {"InputTokenCount": 1_000_000.0, "OutputTokenCount": 1_000_000.0}})
    assert status == 0
    assert "Bedrock per question: $4.0000" in capsys.readouterr().out


def test_one_price_without_the_other_is_an_error(monkeypatch, capsys):
    status, _ = run_main(monkeypatch, ["--questions", "1", "--price-in", "1.0"])
    assert status == 2
    assert "--price-in and --price-out go together" in capsys.readouterr().err


def test_tokens_only_prints_tokens_and_price_not_set(monkeypatch, capsys, tmp_path):
    out = tmp_path / "m.json"
    status, _ = run_main(monkeypatch, ["--questions", "2", "--model-id", UNLISTED, "--tokens-only", "--json", str(out)],
                         series={UNLISTED: {"InputTokenCount": 2000.0, "OutputTokenCount": 200.0}})
    assert status == 0
    text = capsys.readouterr().out
    assert "1,000 in / 100 out" in text
    assert "Bedrock per question: price not set" in text and "All-in per question:  price not set" in text
    assert "Monthly projection" not in text
    data = json.loads(out.read_text())
    assert data["price_not_set"] == [UNLISTED]
    assert data["usd_per_question"] is None and data["models"][UNLISTED]["cost_usd"] is None


def test_tokens_only_still_prices_a_listed_model():
    summary = mc.summarize(PRICING, {GLOBAL_SONNET: TOKENS}, [], 1, tokens_only=True)
    assert summary["price_not_set"] == [] and summary["usd_per_question"] is not None


def test_a_mixed_run_shows_no_dollar_total_when_one_model_has_no_price():
    summary = mc.summarize(PRICING, {GLOBAL_SONNET: TOKENS, UNLISTED: TOKENS}, [], 1, tokens_only=True)
    assert summary["price_not_set"] == [UNLISTED]
    assert summary["usd_per_question"] is None and summary["monthly"] == []
    assert summary["models"][GLOBAL_SONNET]["cost_usd"] is not None


def test_summarize_without_tokens_only_still_raises_for_an_unpriced_model():
    with pytest.raises(mc.MeasureError, match="No list price"):
        mc.summarize(PRICING, {UNLISTED: TOKENS}, [], 1)


# --- absent cache metrics -----------------------------------------------------------------------------------------------


def test_absent_cache_metrics_count_as_zero_and_are_reported(monkeypatch, capsys, tmp_path):
    out = tmp_path / "m.json"
    status, _ = run_main(monkeypatch, ["--questions", "1", "--json", str(out)],
                         series={GLOBAL_SONNET: {"InputTokenCount": 100.0, "OutputTokenCount": 10.0}})
    assert status == 0
    assert "CacheReadInputTokenCount, CacheWriteInputTokenCount" in capsys.readouterr().out
    data = json.loads(out.read_text())
    assert data["tokens_total"]["cache_read_tokens"] == 0
    assert set(data["missing_metrics"][GLOBAL_SONNET]) >= {"CacheReadInputTokenCount", "CacheWriteInputTokenCount"}


def test_fetch_model_tokens_reporting_gaps_lists_only_the_absent_series():
    cw = FakeCloudWatch({GLOBAL_SONNET: {"InputTokenCount": 5.0, "OutputTokenCount": 1.0, "CacheReadInputTokenCount": 3.0,
                                         "CacheWriteInputTokenCount": 2.0, "Invocations": 1.0}})
    start = datetime(2026, 10, 9, tzinfo=timezone.utc)
    tokens, absent = mc.fetch_model_tokens_reporting_gaps(cw, GLOBAL_SONNET, start, start + timedelta(minutes=5))
    assert (tokens.input_tokens, tokens.cache_read_tokens, tokens.cache_write_tokens) == (5, 3, 2) and absent == []
    _, absent = mc.fetch_model_tokens_reporting_gaps(FakeCloudWatch({}), "other", start, start + timedelta(minutes=5))
    assert set(absent) == set(mc.TOKEN_METRICS.values())


# --- the model-class table -----------------------------------------------------------------------------------------------


def test_model_class_table_reproduces_the_per_answer_figures_of_the_cost_estimate():
    rows = {r["model_id"]: r for r in mc.model_classes(PRICING)}
    expected = {
        "global.anthropic.claude-sonnet-4-6": ("sonnet", 0.0193, 0.0518),
        "us.anthropic.claude-sonnet-4-6": ("sonnet", 0.0212, 0.0570),
        "global.anthropic.claude-haiku-4-5-20251001-v1:0": ("haiku", 0.0064, 0.0173),
        "us.anthropic.claude-haiku-4-5-20251001-v1:0": ("haiku", 0.0071, 0.0190),
    }
    assert set(rows) == set(expected)
    for model_id, (cls, with_cache, without_cache) in expected.items():
        assert rows[model_id]["class"] == cls
        assert round(rows[model_id]["with_caching_usd"], 4) == with_cache, model_id
        assert round(rows[model_id]["without_caching_usd"], 4) == without_cache, model_id


def test_every_model_of_the_data_file_has_a_class():
    assert {m["class"] for m in PRICING["models"].values()} <= {"sonnet", "haiku"}
    broken = json.loads(json.dumps(PRICING))
    del broken["models"][GLOBAL_SONNET]["class"]
    with pytest.raises(mc.MeasureError, match="no 'class'"):
        mc.model_classes(broken)


def test_the_rendered_class_table_has_the_documented_columns_and_a_formula_row():
    lines = mc.render_model_classes(PRICING).splitlines()
    assert lines[0] == ("| Class | Profile | Input | Output | Cache read | Cache write | Bedrock USD per answer with caching | "
                        "without caching | Label |")
    assert len(lines) == 2 + 4 + 1
    assert "| 3.00 | 15.00 | 0.30 | 3.75 | 0.0193 | 0.0518 |" in lines[3]
    assert "4.125" in lines[2] and "1.375" in lines[4]    # cache prices keep their third decimal
    assert "(3,218 Pin + 12,035 x 0.1 Pin + 0 x 1.25 Pin + 403 Pout) / 1e6" in lines[-1]
    assert "(15,253 Pin + 403 Pout) / 1e6" in lines[-1]
    assert "Assumed" in lines[-1] and "Modelled" in lines[2]
    assert all(line.count("|") == lines[0].count("|") for line in lines)


def test_print_model_classes_needs_no_aws(capsys):
    assert mc.main(["--print-model-classes"]) == 0
    assert capsys.readouterr().out.strip() == mc.render_model_classes(PRICING)


def test_the_class_table_marks_the_default_and_does_not_claim_measured_tokens_for_other_classes():
    lines = mc.render_model_classes(PRICING).splitlines()
    default_rows = [line for line in lines if "(the default)" in line]
    assert len(default_rows) == 1 and f"`{GLOBAL_SONNET}`" in default_rows[0]
    assert mc.MEASURED_LABEL in default_rows[0] and "warm cache" in default_rows[0]
    other_sonnet = next(line for line in lines if f"`us.anthropic.claude-sonnet-4-6`" in line)
    assert "tokens Measured on the global profile, price Modelled" in other_sonnet
    for line in lines:
        if "haiku" in line.split("|")[1]:
            assert "Sonnet tokens reused, price Modelled, untested" in line, line
            assert "Measured" not in line


def test_the_default_model_answer_is_the_measured_one_and_costs_less_than_the_us_profile_on_the_same_tokens():
    us = mc.answer_cost_for_model(PRICING, "us.anthropic.claude-sonnet-4-6")
    default = mc.answer_cost_for_model(PRICING)
    assert default["all_in"] == pytest.approx(mc.answer_cost_bands(PRICING)["low"])      # the measured model reproduces the low band
    assert round(default["bedrock"], 4) == 0.0193 and round(default["all_in"], 4) == 0.0232
    assert default["all_in"] < us["all_in"] and default["lambda"] == us["lambda"] and default["extras"] == us["extras"]
    with pytest.raises(mc.MeasureError, match="No list price"):
        mc.answer_cost_for_model(PRICING, "someone.new-model-v1:0")


# --- the scale estimate --------------------------------------------------------------------------------------------------


def test_scale_assumptions_are_in_the_data_file_and_equal_the_fixed_schedule():
    assumed = PRICING["scale"]["assumed"]
    schedule = PRICING["fixed"]["schedule"]
    assert assumed["usage_metric_queries_per_scan"] == schedule["usage_metric_queries_per_scan"] == 1200
    assert assumed["scans_per_month"] == schedule["scans_per_month"] == 240
    assert (assumed["price_per_1000_metrics_usd"], assumed["tasks_per_run"], assumed["cache_item_kb"]) == (0.01, 3000, 10)
    assert "assumed until a live measurement" in assumed["basis"]


def test_scale_for_a_thousand_accounts_keeps_what_is_paid_apart_from_what_would_be_paid():
    est = mc.scale_estimate(PRICING, 1000, 1)
    assert est["usd_if_every_scan_completes"] == 2880.00
    assert est["usd_capped_by_run_capacity"] == pytest.approx(375.65, abs=0.01)
    assert est["runs_to_cover_the_fleet"] == 8 and est["tasks_per_scan"] == 23000
    assert est["cache_writes_usd_if_every_scan_completes"] == pytest.approx(34.5, abs=0.01)
    assert est["cache_writes_usd_capped_by_run_capacity"] == pytest.approx(4.5, abs=0.01)
    assert est["label"] == "Assumed"


def test_scale_in_three_regions_triples_what_would_be_paid():
    assert mc.scale_estimate(PRICING, 1000, 3)["usd_if_every_scan_completes"] == 8640.00
    assert mc.scale_estimate(PRICING, 1000, 3)["cache_writes_usd_if_every_scan_completes"] == pytest.approx(103.5, abs=0.01)


def test_a_small_fleet_that_fits_one_run_pays_what_it_scans():
    est = mc.scale_estimate(PRICING, 10, 1)
    assert est["usd_capped_by_run_capacity"] == est["usd_if_every_scan_completes"] == 28.80
    assert est["runs_to_cover_the_fleet"] == 1


def test_scale_follows_the_schedule_argument():
    daily = mc.scale_estimate(PRICING, 100, 1, "rate(12 hours)")
    assert daily["scans_per_month"] == 60 and daily["usd_if_every_scan_completes"] == 72.00
    with pytest.raises(mc.MeasureError, match="Only rate"):
        mc.scale_estimate(PRICING, 100, 1, "cron(0 * * * ? *)")


def test_scale_rejects_nonsense_and_a_missing_section():
    with pytest.raises(mc.MeasureError, match="at least 1"):
        mc.scale_estimate(PRICING, 0, 1)
    stripped = {k: v for k, v in PRICING.items() if k != "scale"}
    with pytest.raises(mc.MeasureError, match="scale.assumed"):
        mc.scale_estimate(stripped, 5, 1)


def test_scale_command_prints_the_assumed_labels_and_needs_accounts(capsys):
    assert mc.main(["--scale", "--accounts", "1000", "--regions", "3"]) == 0
    out = capsys.readouterr().out
    assert "Assumed" in out and "8,640.00 USD" in out and "capped by run capacity" in out
    with pytest.raises(SystemExit):
        mc.main(["--scale"])


def test_the_scale_table_has_four_assumed_fleets_and_equals_the_estimates():
    lines = mc.render_scale_table(PRICING).splitlines()
    assert lines[0].startswith("| Accounts | Regions | Schedule |") and len(lines) == 2 + 4
    assert "| 1,000 | 1 | `rate(3 hours)` | 2,880.00 | 375.65 | Assumed |" in lines
    assert "| 1,000 | 3 | `rate(3 hours)` | 8,640.00 |" in lines[5]
    assert all(line.endswith("| Assumed |") for line in lines[2:])


def test_print_scale_table_needs_no_aws(capsys):
    assert mc.main(["--print-scale-table"]) == 0
    assert capsys.readouterr().out.strip() == mc.render_scale_table(PRICING)
