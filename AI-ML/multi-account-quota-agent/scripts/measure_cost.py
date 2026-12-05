#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Measure what a window of Multi-Account Quota Agent questions cost, from CloudWatch.

The method is the one of docs/COST_ESTIMATE.md, section 13:

1. Read the Bedrock token counters (``AWS/Bedrock``, dimension ``ModelId``) for
   the window, per minute, so a quiet window can be attributed to the questions
   you asked.
2. Read the Lambda ``REPORT`` lines of the agent function for the same window
   (duration, billed duration, memory, init duration).
3. Multiply by the list prices in ``pricing.json`` and divide by the number of
   questions.
4. Add the fixed monthly cost, which is the sum of the ``fixed`` lines of
   ``pricing.json`` (``--print-fixed`` shows them; nothing is typed in here).

Dollar figures are tokens times list price. They are not a bill: free tiers,
discounts, the support plan percentage and tax are not modelled. Run the window
on an otherwise idle stack, because every caller of a model id shares one
CloudWatch series.

A model that is not in ``pricing.json`` needs its prices on the command line (``--price-in`` and ``--price-out``, optionally
``--price-cache-read`` and ``--price-cache-write``) or ``--tokens-only``, which prints tokens and "price not set". Nothing
here invents a price. ``--print-model-classes`` prints the token and cost table by model class that docs/COST_ESTIMATE.md
quotes, and ``--scale`` prints the Assumed monthly cost of reading usage metrics for many accounts.

The script only reads. It needs ``cloudwatch:GetMetricStatistics``,
``cloudwatch:ListMetrics``, ``logs:FilterLogEvents``,
``lambda:GetFunctionConfiguration`` and, with ``--stack``,
``cloudformation:DescribeStacks``.
"""

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_PRICING = Path(__file__).with_name("pricing.json")
DEFAULT_MODEL_ID = "global.anthropic.claude-sonnet-4-6"
PRIMARY_BUILD = "default_build"        # the recorded measurement behind every per-answer figure of the documents, and the size of the cached prompt prefix
COLD_QUESTION = "cold_question"        # the one recorded first question after the prompt cache expired: a cross-check of the Modelled cold figure, not a price input
MEASURED_LABEL = "Measured (tokens and cache of the default build, warm cache; list price)"
CACHE_READ_RATIO = 0.1
CACHE_WRITE_RATIO = 1.25
DEFAULT_SCENARIOS = (10, 50, 200, 1000)
DAYS_PER_MONTH = 30
CLOUDWATCH_MAX_DATAPOINTS = 1440

TOKEN_METRICS = {
    "input_tokens": "InputTokenCount",
    "output_tokens": "OutputTokenCount",
    "cache_read_tokens": "CacheReadInputTokenCount",
    "cache_write_tokens": "CacheWriteInputTokenCount",
    "invocations": "Invocations",
}

_REPORT_FIELDS = {
    "duration_ms": re.compile(r"(?<!Billed )Duration:\s*([\d.]+)\s*ms"),
    "billed_ms": re.compile(r"Billed Duration:\s*([\d.]+)\s*ms"),
    "memory_mb": re.compile(r"Memory Size:\s*(\d+)\s*MB"),
    "max_memory_mb": re.compile(r"Max Memory Used:\s*(\d+)\s*MB"),
    "init_ms": re.compile(r"Init Duration:\s*([\d.]+)\s*ms"),
}


class MeasureError(Exception):
    """A condition the operator can fix (bad argument, missing model price)."""


@dataclass(frozen=True)
class Tokens:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    invocations: int = 0

    def __add__(self, other: "Tokens") -> "Tokens":
        return Tokens(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
            self.invocations + other.invocations,
        )


def load_pricing(path: Path = DEFAULT_PRICING) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def model_price(pricing: Dict[str, Any], model_id: str, overrides: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
    """The per-million prices of a model: the entry of pricing.json, or the prices given on the command line.

    ``overrides`` holds ``input_per_million`` and ``output_per_million`` and optionally the two cache prices; without the
    cache prices the Claude ratios (0.1 and 1.25 times the input price) are used. A model with neither an entry nor
    overrides raises: no price is ever invented.
    """
    if overrides and overrides.get("input_per_million") is not None and overrides.get("output_per_million") is not None:
        price_in, price_out = float(overrides["input_per_million"]), float(overrides["output_per_million"])
        return {
            "label": f"{model_id} (prices given on the command line)",
            "input_per_million": price_in,
            "output_per_million": price_out,
            "cache_read_per_million": float(overrides["cache_read_per_million"]) if overrides.get("cache_read_per_million") is not None
            else price_in * CACHE_READ_RATIO,
            "cache_write_per_million": float(overrides["cache_write_per_million"]) if overrides.get("cache_write_per_million") is not None
            else price_in * CACHE_WRITE_RATIO,
            "basis": "prices given on the command line",
        }
    try:
        return pricing["models"][model_id]
    except KeyError:
        known = ", ".join(sorted(pricing["models"]))
        raise MeasureError(
            f"No list price for model id {model_id!r}. Pass --price-in and --price-out (USD per million tokens, from the Amazon Bedrock "
            f"pricing page), add it to pricing.json with its source and date, or pass --tokens-only. Known: {known}") from None


def price_overrides_from(args: Any) -> Dict[str, float]:
    """The command-line prices as a mapping; empty when --price-in and --price-out were not both given."""
    given = {"input_per_million": args.price_in, "output_per_million": args.price_out,
             "cache_read_per_million": args.price_cache_read, "cache_write_per_million": args.price_cache_write}
    if args.price_in is None or args.price_out is None:
        if args.price_cache_read is not None or args.price_cache_write is not None or args.price_in is not None or args.price_out is not None:
            raise MeasureError("--price-in and --price-out go together; the two cache prices are optional on top of them.")
        return {}
    return {k: v for k, v in given.items() if v is not None}


def model_classes(pricing: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The priced rows of the model-class table: class, profile id, prices and the modelled USD of one default answer.

    The per-answer token profile is the recorded measurement ``measured.default_build`` (tokens Measured on the default model,
    warm prompt cache); the prices are the ones of the row (Modelled, except for the row of the measured model itself, where the
    list price meets the measured tokens). Order: the order of ``models`` in pricing.json.
    """
    profile = measured_profile(pricing)
    for model_id, price in pricing["models"].items():
        if not price.get("class"):
            raise MeasureError(f"pricing.json: model {model_id} has no 'class' (sonnet or haiku).")
    rows = []
    for model_id, price in pricing["models"].items():
        cls = price["class"]
        input_side = profile["input_tokens"] + profile["cache_read_tokens"] + profile["cache_write_tokens"]
        with_cache = (profile["input_tokens"] * price["input_per_million"] + profile["cache_read_tokens"] * price["cache_read_per_million"]
                      + profile["cache_write_tokens"] * price["cache_write_per_million"] + profile["output_tokens"] * price["output_per_million"]) / 1_000_000
        without_cache = (input_side * price["input_per_million"] + profile["output_tokens"] * price["output_per_million"]) / 1_000_000
        measured_id = pricing["measured"][PRIMARY_BUILD]["model_id"]
        measured_class = pricing["models"][measured_id].get("class")
        rows.append({
            "class": cls, "model_id": model_id, "input": price["input_per_million"], "output": price["output_per_million"],
            "cache_read": price["cache_read_per_million"], "cache_write": price["cache_write_per_million"],
            "with_caching_usd": with_cache, "without_caching_usd": without_cache,
            "label": (MEASURED_LABEL if model_id == measured_id
                      else "tokens Measured on the " + measured_id.split(".", 1)[0] + " profile, price Modelled" if cls == measured_class
                      else f"{measured_class.capitalize()} tokens reused, price Modelled, untested"),
        })
    return rows


def _price_cell(value: float) -> str:
    """A per-million price with at least two and at most four decimals (4.125 stays 4.125, 3.3 becomes 3.30)."""
    text = f"{value:.4f}".rstrip("0")
    return text + "0" * max(0, 2 - len(text.split(".")[1]))


MODEL_CLASS_HEADER = ["Class", "Profile", "Input", "Output", "Cache read", "Cache write",
                      "Bedrock USD per answer with caching", "without caching", "Label"]


def render_model_classes(pricing: Dict[str, Any]) -> str:
    """The Markdown table that docs/COST_ESTIMATE.md section 9.2 quotes between its two marker comments.

    One row per priced model of pricing.json, then the formula row for every model that is not listed: nothing is priced
    that has no source in the data file.
    """
    profile = measured_profile(pricing)
    cells = [f"{profile[k]:,.0f}" for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")]
    lines = ["| " + " | ".join(MODEL_CLASS_HEADER) + " |", "|" + "|".join("---" for _ in MODEL_CLASS_HEADER) + "|"]
    for row in model_classes(pricing):
        marker = " (the default)" if row["model_id"] == DEFAULT_MODEL_ID else ""
        lines.append(f"| {row['class']} | `{row['model_id']}`{marker} | {_price_cell(row['input'])} | {_price_cell(row['output'])} | "
                     f"{_price_cell(row['cache_read'])} | {_price_cell(row['cache_write'])} | {row['with_caching_usd']:.4f} | {row['without_caching_usd']:.4f} | {row['label']} |")
    total_input = sum(float(c.replace(",", "")) for c in cells[:3])
    lines.append(f"| other | any other model id | Pin | Pout | {CACHE_READ_RATIO:g} x Pin | {CACHE_WRITE_RATIO:g} x Pin | "
                 f"({cells[0]} Pin + {cells[1]} x {CACHE_READ_RATIO:g} Pin + {cells[2]} x {CACHE_WRITE_RATIO:g} Pin + {cells[3]} Pout) / 1e6 | "
                 f"({total_input:,.0f} Pin + {cells[3]} Pout) / 1e6 | Assumed (other tokenizers and models without caching differ) |")
    return "\n".join(lines)


def scale_estimate(pricing: Dict[str, Any], accounts: int, regions: int, schedule: Optional[str] = None) -> Dict[str, Any]:
    """The Assumed monthly cost of reading usage metrics for ``accounts`` accounts in ``regions`` Regions.

    Two figures, kept apart: what would be paid if every scan completed (``usd_if_every_scan_completes``) and what is paid
    today, which run capacity caps (``usd_capped_by_run_capacity``): one run completes ``tasks_per_run`` account-Region-service
    tasks, each of ``usage_metric_queries_per_scan / default_services`` queries. Every number is Assumed (a live measurement replaces them).
    """
    if accounts < 1 or regions < 1:
        raise MeasureError("--accounts and --regions must be at least 1.")
    try:
        assumed = pricing["scale"]["assumed"]
    except KeyError:
        raise MeasureError("pricing.json has no 'scale.assumed' section.") from None
    expression = schedule or pricing["fixed"]["schedule"]["fleet_scan_schedule"]
    scans = scans_per_month(expression)
    queries_per_scan = assumed["usage_metric_queries_per_scan"]
    price_per_query = assumed["price_per_1000_metrics_usd"] / 1000
    services = assumed["default_services"]
    queries_per_task = queries_per_scan / services
    tasks_per_scan = accounts * regions * services
    runs_per_scan = math.ceil(tasks_per_scan / assumed["tasks_per_run"])
    tasks_per_month_capped = min(tasks_per_scan, assumed["tasks_per_run"]) * scans
    complete = accounts * regions * queries_per_scan * scans * price_per_query
    capped = tasks_per_month_capped * queries_per_task * price_per_query
    cache_unit_price = assumed["dynamodb_write_usd_per_million_units"] / 1_000_000
    cache_units_per_item = math.ceil(assumed["cache_item_kb"])
    cache_complete = tasks_per_scan * scans * cache_units_per_item * cache_unit_price
    cache_capped = tasks_per_month_capped * cache_units_per_item * cache_unit_price
    return {
        "label": "Assumed", "schedule": expression, "scans_per_month": scans, "accounts": accounts, "regions": regions,
        "tasks_per_scan": tasks_per_scan, "tasks_per_run": assumed["tasks_per_run"], "runs_to_cover_the_fleet": runs_per_scan,
        "queries_per_scan_if_complete": accounts * regions * queries_per_scan,
        "usd_if_every_scan_completes": round(complete, 2), "usd_capped_by_run_capacity": round(capped, 2),
        "cache_writes_usd_if_every_scan_completes": round(cache_complete, 2), "cache_writes_usd_capped_by_run_capacity": round(cache_capped, 2),
        "basis": assumed.get("basis", ""),
    }


SCALE_TABLE_CASES = ((10, 1), (100, 1), (1000, 1), (1000, 3))
SCALE_TABLE_HEADER = ["Accounts", "Regions", "Schedule", "GetMetricData USD a month if every scan completes",
                      "GetMetricData USD a month paid today (capped by run capacity)", "Label"]


def render_scale_table(pricing: Dict[str, Any]) -> str:
    """The Markdown table that docs/COST_ESTIMATE.md section 10 may quote between ``scale-table`` marker comments.

    Four fleets at the default schedule; every figure is Assumed (``pricing.json scale.assumed``), so each row says so.
    """
    lines = ["| " + " | ".join(SCALE_TABLE_HEADER) + " |", "|" + "|".join("---" for _ in SCALE_TABLE_HEADER) + "|"]
    for accounts, regions in SCALE_TABLE_CASES:
        est = scale_estimate(pricing, accounts, regions)
        lines.append(f"| {accounts:,} | {regions} | `{est['schedule']}` | {est['usd_if_every_scan_completes']:,.2f} | "
                     f"{est['usd_capped_by_run_capacity']:,.2f} | Assumed |")
    return "\n".join(lines)


def render_scale(estimate: Dict[str, Any]) -> str:
    return "\n".join([
        f"Assumed cost of reading usage metrics: {estimate['accounts']:,} accounts x {estimate['regions']} Region(s), "
        f"{estimate['schedule']} ({estimate['scans_per_month']} scans a month)",
        f"  one full scan is {estimate['tasks_per_scan']:,} account-Region-service tasks and {estimate['queries_per_scan_if_complete']:,} metric "
        f"queries; one run completes about {estimate['tasks_per_run']:,} tasks, so a full pass needs {estimate['runs_to_cover_the_fleet']} run(s)",
        f"  GetMetricData if every scan completed: {estimate['usd_if_every_scan_completes']:,.2f} USD a month (needs a narrower scope or sharding)",
        f"  GetMetricData paid today, capped by run capacity: {estimate['usd_capped_by_run_capacity']:,.2f} USD a month",
        f"  cache item writes (DynamoDB): {estimate['cache_writes_usd_if_every_scan_completes']:,.2f} USD if every scan completed, "
        f"{estimate['cache_writes_usd_capped_by_run_capacity']:,.2f} USD capped",
        f"  basis: {estimate['basis']}. These are Assumed figures, not a bill; measure a real scan to replace them.",
    ])


def fixed_items(pricing: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The fixed-cost lines of pricing.json (item, quantity, unit price, monthly USD, source, date read)."""
    try:
        return pricing["fixed"]["items"]
    except KeyError:
        raise MeasureError("pricing.json has no 'fixed' section with the fixed monthly cost lines.") from None


def fixed_monthly_usd(pricing: Dict[str, Any], free_tier: bool = False) -> float:
    """Fixed monthly cost at list price: the sum of the monthly USD of every line.

    ``free_tier=True`` subtracts what the always-free and account-level free tiers remove on a clean account.
    """
    items = fixed_items(pricing)
    total = sum(item["monthly_usd"] for item in items)
    if free_tier:
        total -= sum(item.get("free_tier_usd", 0.0) for item in items)
    return round(total, 2)


def fixed_monthly_by_kind(pricing: Dict[str, Any]) -> Dict[str, float]:
    """Fixed monthly cost split by how sure the line is: template (counted), modelled, assumed (not measured)."""
    split: Dict[str, float] = {}
    for item in fixed_items(pricing):
        split[item["kind"]] = split.get(item["kind"], 0.0) + item["monthly_usd"]
    return {kind: round(value, 2) for kind, value in split.items()}


def measured_profile(pricing: Dict[str, Any], build: str = PRIMARY_BUILD) -> Dict[str, float]:
    """Per-question figures of a recorded measurement in pricing.json: tokens, Bedrock, Lambda and, when the record holds the
    Guardrail text units of its window, the Guardrail, all at list price."""
    try:
        record = pricing["measured"][build]
    except KeyError:
        raise MeasureError(f"pricing.json has no measured.{build} record.") from None
    questions = record["questions"]
    totals = record["tokens_total"]
    tokens = Tokens(**totals, invocations=record["model_calls"])
    price = model_price(pricing, record["model_id"])
    lam = record["lambda"]
    lambda_usd = (lam["billed_gb_seconds"] * pricing["lambda"]["gb_second_arm" if lam["architecture"] == "arm" else "gb_second_x86"]
                  + lam["reports"] * pricing["lambda"]["request"])
    units = record.get("guardrail_text_units")
    return {
        "questions": questions,
        "model_calls_per_question": tokens.invocations / questions,
        "input_tokens": totals["input_tokens"] / questions,
        "output_tokens": totals["output_tokens"] / questions,
        "cache_read_tokens": totals["cache_read_tokens"] / questions,
        "cache_write_tokens": totals["cache_write_tokens"] / questions,
        "bedrock_usd": bedrock_cost_usd(price, tokens) / questions,
        "lambda_usd": lambda_usd / questions,
        "measured_usd": (bedrock_cost_usd(price, tokens) + lambda_usd) / questions,
        "guardrail_usd": guardrail_cost_usd(pricing, units) / questions if units else None,
    }


def _extras(pricing: Dict[str, Any], profile: Dict[str, float]) -> Tuple[float, float]:
    """The Guardrail charge of one answer (Measured in the primary record) and the request charges (Modelled)."""
    if profile["guardrail_usd"] is None:
        raise MeasureError(f"measured.{PRIMARY_BUILD} holds no guardrail_text_units, so the Guardrail charge of an answer is unknown.")
    return profile["guardrail_usd"], pricing["measured"]["modelled_per_answer"]["requests_usd_per_answer"]


def cache_prefix_tokens(pricing: Dict[str, Any], build: str = PRIMARY_BUILD) -> int:
    """Tokens of the cached prompt prefix (system prompt and tool descriptions) that a recorded measurement read or wrote.

    The record states them as ``cache_prefix_tokens``: each model call of the measured run read (or, on a cold cache, wrote) the whole
    prefix, so ``cache_read_tokens + cache_write_tokens`` equals the model calls times the prefix. A record without the field raises:
    the size of the prefix is never guessed from the totals.
    """
    try:
        return int(pricing["measured"][build]["cache_prefix_tokens"])
    except KeyError:
        raise MeasureError(f"pricing.json has no measured.{build}.cache_prefix_tokens.") from None


def answer_cost_bands(pricing: Dict[str, Any]) -> Dict[str, float]:
    """All-in cost of one answer on the model of the primary measurement (the default model).

    low   the measurement itself (warm prompt cache) plus the request charges, which are Modelled;
    cold  the first question after the prompt cache expired, for an average question (Modelled): its first model call writes the whole
          cached prompt prefix at the cache-write price instead of reading it at the cache-read price, so the low case plus
          prefix x (cache write - cache read); the size of the prefix is measured.default_build.cache_prefix_tokens, and
          ``cold_question_check`` compares the figure with the one cold question that was measured (measured.cold_question);
    high  every input-side token at the cache-write price and a long answer (Modelled ceiling).
    """
    profile = measured_profile(pricing)
    guardrail, requests = _extras(pricing, profile)
    modelled = pricing["measured"]["modelled_per_answer"]
    price = model_price(pricing, pricing["measured"][PRIMARY_BUILD]["model_id"])
    input_side = profile["input_tokens"] + profile["cache_read_tokens"] + profile["cache_write_tokens"]
    high_bedrock = (input_side * price["cache_write_per_million"]
                    + modelled["high_case"]["output_tokens"] * price["output_per_million"]) / 1_000_000
    prefix = cache_prefix_tokens(pricing)
    cold_extra = prefix * (price["cache_write_per_million"] - price["cache_read_per_million"]) / 1_000_000
    cold_bedrock = profile["bedrock_usd"] + cold_extra
    extras = guardrail + requests
    return {
        "bedrock_low": profile["bedrock_usd"], "bedrock_high": high_bedrock, "bedrock_cold": cold_bedrock, "lambda": profile["lambda_usd"],
        "guardrail": guardrail, "requests": requests, "extras": extras,
        "measured": profile["measured_usd"],
        "low": profile["measured_usd"] + extras,
        "cold": cold_bedrock + profile["lambda_usd"] + extras,
        "cold_extra": cold_extra,
        "cold_cache_write_tokens": prefix,
        "high": high_bedrock + profile["lambda_usd"] + extras,
        "input_side_tokens": input_side,
    }


def cold_question_check(pricing: Dict[str, Any]) -> Dict[str, float]:
    """The one measured cold question (``measured.cold_question``) beside the Modelled cold figure of ``answer_cost_bands``.

    ``bedrock``, ``lambda``, ``guardrail`` and ``all_in`` are that question as recorded: its tokens, its REPORT line and its Guardrail text
    units at list price (the request charges, which are Modelled, are not added). ``modelled_bedrock`` is what the cold arithmetic gives for
    the same tokens: every cache-write token counted as a cache read (a warm question) plus ``cache_prefix_tokens`` x (cache write - cache
    read). The two agree when the question wrote exactly the prefix that every model call of the warm run read (``cache_write_tokens`` against
    ``prefix_tokens``). ``average_cold_all_in`` is the Modelled cold figure for the average question of the warm run, which is higher because
    that question carries more input and output tokens (``input_plus_output_tokens`` of both).
    """
    profile = measured_profile(pricing, COLD_QUESTION)
    if profile["guardrail_usd"] is None:
        raise MeasureError(f"measured.{COLD_QUESTION} holds no guardrail_text_units, so the Guardrail charge of that question is unknown.")
    warm = measured_profile(pricing)
    price = model_price(pricing, pricing["measured"][COLD_QUESTION]["model_id"])
    prefix = cache_prefix_tokens(pricing)
    warm_same_tokens = (profile["input_tokens"] * price["input_per_million"]
                        + (profile["cache_read_tokens"] + profile["cache_write_tokens"]) * price["cache_read_per_million"]
                        + profile["output_tokens"] * price["output_per_million"]) / 1_000_000
    extra = prefix * (price["cache_write_per_million"] - price["cache_read_per_million"]) / 1_000_000
    return {
        "bedrock": profile["bedrock_usd"], "lambda": profile["lambda_usd"], "guardrail": profile["guardrail_usd"],
        "all_in": profile["measured_usd"] + profile["guardrail_usd"],
        "modelled_bedrock": warm_same_tokens + extra,
        "cache_write_tokens": profile["cache_write_tokens"], "prefix_tokens": prefix,
        "average_cold_all_in": answer_cost_bands(pricing)["cold"],
        "input_plus_output_tokens": profile["input_tokens"] + profile["output_tokens"],
        "average_input_plus_output_tokens": warm["input_tokens"] + warm["output_tokens"],
    }


def answer_cost_for_model(pricing: Dict[str, Any], model_id: str = DEFAULT_MODEL_ID) -> Dict[str, float]:
    """All-in cost of one answer on a model of the data file: the tokens of the primary measurement at that model's prices, plus
    the measured Lambda and Guardrail charges and the modelled request charges. For the model of the measurement itself the
    result is the measured figure; for any other model the tokens are Measured and the prices Modelled, so the result is Modelled."""
    profile = measured_profile(pricing)
    price = model_price(pricing, model_id)
    guardrail, requests = _extras(pricing, profile)
    bedrock = (profile["input_tokens"] * price["input_per_million"] + profile["cache_read_tokens"] * price["cache_read_per_million"]
               + profile["cache_write_tokens"] * price["cache_write_per_million"] + profile["output_tokens"] * price["output_per_million"]) / 1_000_000
    extras = guardrail + requests
    return {"bedrock": bedrock, "lambda": profile["lambda_usd"], "extras": extras, "all_in": bedrock + profile["lambda_usd"] + extras}


_RATE_EXPRESSION = re.compile(r"rate\((\d+)\s+(minute|hour|day)s?\)")
_SECONDS_PER_UNIT = {"minute": 60, "hour": 3600, "day": 86400}


def scans_per_month(schedule: str) -> int:
    """Runs in a 30-day month of an EventBridge ``rate(n minutes|hours|days)`` expression."""
    match = _RATE_EXPRESSION.fullmatch(schedule.strip())
    if not match:
        raise MeasureError(f"Only rate(n minutes|hours|days) schedules can be priced, got {schedule!r}.")
    return round(DAYS_PER_MONTH * 86400 / (int(match.group(1)) * _SECONDS_PER_UNIT[match.group(2)]))


def render_fixed(pricing: Dict[str, Any]) -> str:
    """The fixed-cost table as text; docs/COST_ESTIMATE.md carries the same lines."""
    rows = [f"{'Item':<84} {'Qty':>9} {'Unit USD':>12} {'Monthly USD':>12}  Kind"]
    for item in fixed_items(pricing):
        rows.append(f"{item['item'][:84]:<84} {item['quantity']:>9,g} {item['unit_price_usd']:>12.7g} "
                    f"{item['monthly_usd']:>12.2f}  {item['kind']}")
    rows.append(f"{'Total at list price, no free tier':<84} {'':>9} {'':>12} {fixed_monthly_usd(pricing):>12.2f}")
    rows.append(f"{'Total with the free tiers of a clean account':<84} {'':>9} {'':>12} "
                f"{fixed_monthly_usd(pricing, free_tier=True):>12.2f}")
    by_kind = fixed_monthly_by_kind(pricing)
    rows.append("By kind: " + ", ".join(f"{kind} {value:.2f}" for kind, value in sorted(by_kind.items())))
    schedule = pricing["fixed"].get("schedule")
    if schedule:
        rows.append(f"Fleet scan priced at {schedule['fleet_scan_schedule']}: {schedule['scans_per_month']} scans a month, "
                    f"{schedule['usage_metric_queries_per_scan']} usage-metric queries each (assumed). Other cadences: "
                    + "; ".join(f"{alt['schedule']} reads {alt['getmetricdata_usd']:.2f} + Lambda {alt['lambda_usd']:.2f}"
                                for alt in schedule["alternatives"]))
    rows.append(f"Prices read {pricing['fixed']['read']}; sources are listed per line in pricing.json.")
    return "\n".join(rows)


# Computed from the data file, never typed in: edit the `fixed` section of pricing.json, not this module.
DEFAULT_FIXED_MONTHLY_USD = fixed_monthly_usd(load_pricing())


def bedrock_cost_usd(price: Dict[str, Any], tokens: Tokens) -> float:
    """Cost of ``tokens`` at the per-million rates in ``price``."""
    return (
        tokens.input_tokens * price["input_per_million"]
        + tokens.output_tokens * price["output_per_million"]
        + tokens.cache_read_tokens * price["cache_read_per_million"]
        + tokens.cache_write_tokens * price["cache_write_per_million"]
    ) / 1_000_000


def parse_report_line(message: str) -> Optional[Dict[str, float]]:
    """Parse one Lambda REPORT line; None when it is not a REPORT line."""
    if not message.startswith("REPORT RequestId"):
        return None
    parsed: Dict[str, float] = {}
    for name, pattern in _REPORT_FIELDS.items():
        match = pattern.search(message)
        if match:
            parsed[name] = float(match.group(1))
    if "billed_ms" not in parsed or "memory_mb" not in parsed:
        return None
    return parsed


def lambda_cost_usd(pricing: Dict[str, Any], reports: Sequence[Dict[str, float]], arch: str) -> Dict[str, float]:
    """List-price Lambda cost of the reports, without the free tier."""
    rate = pricing["lambda"]["gb_second_arm" if arch == "arm" else "gb_second_x86"]
    gb_seconds = sum(r["billed_ms"] / 1000 * r["memory_mb"] / 1024 for r in reports)
    compute = gb_seconds * rate
    requests = len(reports) * pricing["lambda"]["request"]
    return {"billed_gb_seconds": gb_seconds, "compute_usd": compute, "request_usd": requests, "total_usd": compute + requests}


def guardrail_cost_usd(pricing: Dict[str, Any], text_units_by_policy: Dict[str, float]) -> float:
    prices = pricing["guardrails"]["per_1000_text_units"]
    return sum(units / 1000 * prices[policy] for policy, units in text_units_by_policy.items() if policy in prices)


def project_monthly(per_question_usd: float, fixed_monthly_usd: float, scenarios: Iterable[int]) -> List[Dict[str, float]]:
    """Fixed cost plus per-question cost at each questions-per-day volume."""
    rows = []
    for per_day in scenarios:
        variable = per_question_usd * per_day * DAYS_PER_MONTH
        total = fixed_monthly_usd + variable
        rows.append({
            "questions_per_day": per_day,
            "variable_usd": round(variable, 2),
            "fixed_usd": round(fixed_monthly_usd, 2),
            "total_usd": round(total, 2),
            "variable_share_pct": round(100 * variable / total, 1) if total else 0.0,
        })
    return rows


def summarize(
    pricing: Dict[str, Any],
    model_tokens: Dict[str, Tokens],
    reports: Sequence[Dict[str, float]],
    questions: int,
    arch: str = "x86",
    guardrail_units: Optional[Dict[str, float]] = None,
    fixed_monthly_usd: float = DEFAULT_FIXED_MONTHLY_USD,
    scenarios: Iterable[int] = DEFAULT_SCENARIOS,
    price_overrides: Optional[Dict[str, float]] = None,
    tokens_only: bool = False,
    missing_metrics: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """Combine measured tokens and REPORT lines into per-question figures.

    ``price_overrides`` completes a model absent from pricing.json. With ``tokens_only`` a model without a price is reported
    in tokens and as "price not set" (``price_not_set``) and adds nothing to the dollar figures; without it the missing price
    raises. ``missing_metrics`` maps a model id to the token metrics that CloudWatch holds no datapoint for (counted as 0).
    """
    if questions <= 0:
        raise MeasureError("The window holds no questions; widen it or pass --questions.")
    totals = Tokens()
    bedrock_usd = 0.0
    per_model = {}
    price_not_set: List[str] = []
    for model_id, tokens in model_tokens.items():
        try:
            price = model_price(pricing, model_id, price_overrides)
        except MeasureError:
            if not tokens_only:
                raise
            price_not_set.append(model_id)
            per_model[model_id] = {**tokens.__dict__, "cost_usd": None}
            totals += tokens
            continue
        cost = bedrock_cost_usd(price, tokens)
        per_model[model_id] = {**tokens.__dict__, "cost_usd": round(cost, 6)}
        totals += tokens
        bedrock_usd += cost
    lam = lambda_cost_usd(pricing, reports, arch)
    guardrail_usd = guardrail_cost_usd(pricing, guardrail_units or {})
    unpriced = bool(price_not_set)   # one unpriced model makes every dollar figure incomplete, so none is shown
    per_question_usd = None if unpriced else (bedrock_usd + lam["total_usd"] + guardrail_usd) / questions
    return {
        "basis": "measured tokens and durations times list price; not a bill",
        "pricing_fetched": pricing["fetched"],
        "questions": questions,
        "model_calls": totals.invocations,
        "model_calls_per_question": round(totals.invocations / questions, 2),
        "tokens_total": {k: v for k, v in totals.__dict__.items()},
        "tokens_per_question": {
            "input": round(totals.input_tokens / questions),
            "output": round(totals.output_tokens / questions),
            "cache_read": round(totals.cache_read_tokens / questions),
            "cache_write": round(totals.cache_write_tokens / questions),
        },
        "models": per_model,
        "price_not_set": price_not_set,
        "missing_metrics": missing_metrics or {},
        "bedrock_usd": None if unpriced else round(bedrock_usd, 6),
        "bedrock_usd_per_question": None if unpriced else round(bedrock_usd / questions, 6),
        "lambda": {**{k: round(v, 6) for k, v in lam.items()}, "reports": len(reports),
                   "cold_starts": sum(1 for r in reports if "init_ms" in r),
                   "usd_per_question": round(lam["total_usd"] / questions, 6)},
        "guardrail_usd": round(guardrail_usd, 6),
        "guardrail_text_units": guardrail_units or {},
        "usd_per_question": None if unpriced else round(per_question_usd, 6),
        "monthly": [] if unpriced else project_monthly(per_question_usd, fixed_monthly_usd, scenarios),
        "fixed_monthly_usd_assumed": fixed_monthly_usd,
    }


def cloudwatch_period(start: datetime, end: datetime) -> int:
    """Smallest 60-second multiple that keeps the window under the datapoint cap."""
    seconds = max(1, int((end - start).total_seconds()))
    return max(60, math.ceil(seconds / CLOUDWATCH_MAX_DATAPOINTS / 60) * 60)


def metric_points(cloudwatch, namespace: str, metric: str, dimensions: List[Dict[str, str]],
                  start: datetime, end: datetime) -> List[Dict[str, Any]]:
    response = cloudwatch.get_metric_statistics(
        Namespace=namespace, MetricName=metric, Dimensions=dimensions,
        StartTime=start, EndTime=end, Period=cloudwatch_period(start, end), Statistics=["Sum"],
    )
    return response.get("Datapoints", [])


def sum_metric(cloudwatch, namespace: str, metric: str, dimensions: List[Dict[str, str]],
               start: datetime, end: datetime) -> float:
    return sum(point["Sum"] for point in metric_points(cloudwatch, namespace, metric, dimensions, start, end))


def fetch_model_tokens_reporting_gaps(cloudwatch, model_id: str, start: datetime, end: datetime) -> Tuple[Tokens, List[str]]:
    """Token counters of the window, and the names of the metrics CloudWatch holds no datapoint for.

    A model that does not use prompt caching publishes no cache metrics, and a model id that does not match the dimension value
    publishes nothing at all. Both count as 0 here, so the caller reports them instead of presenting a silent zero.
    """
    dims = [{"Name": "ModelId", "Value": model_id}]
    values: Dict[str, int] = {}
    absent: List[str] = []
    for field, metric in TOKEN_METRICS.items():
        points = metric_points(cloudwatch, "AWS/Bedrock", metric, dims, start, end)
        values[field] = int(sum(point["Sum"] for point in points))
        if not points:
            absent.append(metric)
    return Tokens(**values), absent


def fetch_model_tokens(cloudwatch, model_id: str, start: datetime, end: datetime) -> Tokens:
    return fetch_model_tokens_reporting_gaps(cloudwatch, model_id, start, end)[0]


def fetch_guardrail_units(cloudwatch, policies: Iterable[str], start: datetime, end: datetime) -> Dict[str, float]:
    """Sum TextUnitCount per policy type from the per-policy series (not the per-guardrail ones)."""
    units: Dict[str, float] = {}
    paginator = cloudwatch.get_paginator("list_metrics")
    wanted = set(policies)
    for page in paginator.paginate(Namespace="AWS/Bedrock/Guardrails", MetricName="TextUnitCount"):
        for metric in page["Metrics"]:
            dims = {d["Name"]: d["Value"] for d in metric["Dimensions"]}
            policy = dims.get("GuardrailPolicyType")
            if policy not in wanted or "GuardrailArn" in dims:
                continue
            total = sum_metric(cloudwatch, "AWS/Bedrock/Guardrails", "TextUnitCount", metric["Dimensions"], start, end)
            units[policy] = units.get(policy, 0.0) + total
    return units


def fetch_reports(logs, log_group: str, start: datetime, end: datetime) -> List[Dict[str, float]]:
    reports: List[Dict[str, float]] = []
    paginator = logs.get_paginator("filter_log_events")
    pages = paginator.paginate(
        logGroupName=log_group,
        startTime=int(start.timestamp() * 1000),
        endTime=int(end.timestamp() * 1000),
        filterPattern='"REPORT RequestId"',
    )
    for page in pages:
        for event in page["events"]:
            parsed = parse_report_line(event["message"])
            if parsed:
                reports.append(parsed)
    return reports


def resolve_function(cloudformation, lambda_client, stack: Optional[str], function_name: Optional[str]) -> Dict[str, str]:
    """Return the function name and the log group that holds its REPORT lines."""
    if not function_name:
        if not stack:
            raise MeasureError("Pass --stack or --function-name.")
        outputs = cloudformation.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
        by_key = {o["OutputKey"]: o["OutputValue"] for o in outputs}
        function_name = by_key.get("AgentFunctionName")
        if not function_name:
            raise MeasureError(f"Stack {stack} has no AgentFunctionName output; pass --function-name.")
    config = lambda_client.get_function_configuration(FunctionName=function_name)
    log_group = config.get("LoggingConfig", {}).get("LogGroup") or f"/aws/lambda/{function_name}"
    return {
        "function_name": function_name,
        "log_group": log_group,
        "memory_mb": config.get("MemorySize"),
        "architecture": "arm" if "arm64" in config.get("Architectures", []) else "x86",
    }


def stack_output(cloudformation, stack: str, key: str) -> Optional[str]:
    """One output value of a stack, or None when the stack has no such output."""
    outputs = cloudformation.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    return next((o["OutputValue"] for o in outputs if o["OutputKey"] == key), None)


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def render(summary: Dict[str, Any]) -> str:
    tpq = summary["tokens_per_question"]
    unpriced = bool(summary.get("price_not_set"))

    def usd(value: Optional[float], digits: int) -> str:
        return "price not set" if value is None else f"${value:.{digits}f}"

    lines = [
        f"Questions: {summary['questions']}   model calls: {summary['model_calls']} "
        f"({summary['model_calls_per_question']} per question)",
        f"Tokens per question: {tpq['input']:,} in / {tpq['output']:,} out "
        f"(cache read {tpq['cache_read']:,}, cache write {tpq['cache_write']:,})",
        f"Bedrock per question: {usd(summary['bedrock_usd_per_question'], 4)}",
        f"Lambda per question:  ${summary['lambda']['usd_per_question']:.6f} "
        f"({summary['lambda']['reports']} REPORT lines, {summary['lambda']['cold_starts']} cold starts)",
        f"Guardrail in window:  ${summary['guardrail_usd']:.4f}",
        f"All-in per question:  {usd(summary['usd_per_question'], 4)}   (list price, {summary['basis']})",
    ]
    for model_id in summary.get("price_not_set", []):
        lines.append(f"Price not set for {model_id}: tokens only. Pass --price-in and --price-out (USD per million tokens) for a cost.")
    for model_id, names in sorted(summary.get("missing_metrics", {}).items()):
        lines.append(f"No datapoints for {', '.join(names)} of {model_id}: counted as 0 (a model without prompt caching publishes no cache "
                     "metrics; if every series is absent, check that the model id equals the dimension value of AWS/Bedrock).")
    if not unpriced:
        lines += ["", f"Monthly projection, fixed ${summary['fixed_monthly_usd_assumed']:.2f} assumed (a model, not a measurement):"]
        for row in summary["monthly"]:
            lines.append(f"  {row['questions_per_day']:>5} questions/day  total ${row['total_usd']:>9,.2f}  "
                         f"variable share {row['variable_share_pct']}%")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack", help="CloudFormation stack name (reads the AgentFunctionName output)")
    parser.add_argument("--function-name", help="agent Lambda function name (alternative to --stack)")
    parser.add_argument("--region", help="Region of the stack and of the Bedrock metrics (required unless --print-fixed)")
    parser.add_argument("--start", help="window start, ISO 8601, UTC when no offset (required unless --print-fixed)")
    parser.add_argument("--end", help="window end, ISO 8601; defaults to now")
    parser.add_argument("--model-id", action="append",
                        help="Bedrock model id of the CloudWatch series; repeatable (default: the EffectiveModelId output of --stack, "
                             f"else {DEFAULT_MODEL_ID})")
    parser.add_argument("--price-in", type=float, help="USD per million input tokens of a model that pricing.json does not list")
    parser.add_argument("--price-out", type=float, help="USD per million output tokens (with --price-in)")
    parser.add_argument("--price-cache-read", type=float, help="USD per million cache-read tokens (default 0.1 x --price-in)")
    parser.add_argument("--price-cache-write", type=float, help="USD per million cache-write tokens (default 1.25 x --price-in)")
    parser.add_argument("--tokens-only", action="store_true",
                        help="a model without a price is reported in tokens and as 'price not set' instead of failing")
    parser.add_argument("--print-model-classes", action="store_true",
                        help="print the token and cost table by model class from --pricing and exit (reads nothing from AWS)")
    parser.add_argument("--scale", action="store_true",
                        help="print the Assumed monthly cost of reading usage metrics for --accounts and --regions and exit")
    parser.add_argument("--print-scale-table", action="store_true",
                        help="print the Assumed scale table (four fleet sizes at the default schedule) from --pricing and exit")
    parser.add_argument("--accounts", type=int, help="with --scale: number of accounts")
    parser.add_argument("--regions", type=int, default=1, help="with --scale: Regions per account (default 1)")
    parser.add_argument("--schedule", help="with --scale: rate(n minutes|hours|days) expression (default: the FleetScanSchedule default)")
    parser.add_argument("--questions", type=int, help="questions asked in the window; defaults to the REPORT line count")
    parser.add_argument("--fixed-monthly", type=float, default=None,
                        help="fixed monthly infrastructure cost in USD (default: the sum of the 'fixed' lines of --pricing)")
    parser.add_argument("--free-tier", action="store_true",
                        help="use the fixed cost of a clean account with free tiers instead of the list price")
    parser.add_argument("--print-fixed", action="store_true",
                        help="print the fixed monthly cost table from --pricing and exit (reads nothing from AWS)")
    parser.add_argument("--scenarios", default=",".join(map(str, DEFAULT_SCENARIOS)),
                        help="comma-separated questions per day for the monthly projection")
    parser.add_argument("--guardrail", action="store_true", help="read Guardrail TextUnitCount and price it")
    parser.add_argument("--pricing", type=Path, default=DEFAULT_PRICING)
    parser.add_argument("--profile", help="AWS profile name")
    parser.add_argument("--json", type=Path, dest="json_path", help="write the summary as JSON to this path")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.print_fixed or args.print_model_classes or args.print_scale_table or args.scale:
        try:
            pricing = load_pricing(args.pricing)
            if args.print_fixed:
                print(render_fixed(pricing))
            if args.print_model_classes:
                print(render_model_classes(pricing))
            if args.print_scale_table:
                print(render_scale_table(pricing))
            if args.scale:
                if not args.accounts:
                    parser.error("--scale needs --accounts")
                print(render_scale(scale_estimate(pricing, args.accounts, args.regions, args.schedule)))
        except MeasureError as err:
            print(f"error: {err}", file=sys.stderr)
            return 2
        return 0
    if not args.region or not args.start:
        parser.error("--region and --start are required unless --print-fixed, --print-model-classes, --print-scale-table or --scale is given")
    import boto3  # imported late so the pure functions need no AWS SDK

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    start = parse_time(args.start)
    end = parse_time(args.end) if args.end else datetime.now(timezone.utc)
    if end <= start:
        print("--end must be after --start", file=sys.stderr)
        return 2
    try:
        pricing = load_pricing(args.pricing)
        overrides = price_overrides_from(args)
        cloudformation = session.client("cloudformation")
        function = resolve_function(cloudformation, session.client("lambda"), args.stack, args.function_name)
        model_ids = args.model_id
        if not model_ids:
            effective = stack_output(cloudformation, args.stack, "EffectiveModelId") if args.stack else None
            model_ids = [effective or DEFAULT_MODEL_ID]
        if not args.tokens_only:
            for model_id in model_ids:
                model_price(pricing, model_id, overrides)
        cloudwatch = session.client("cloudwatch")
        tokens, missing = {}, {}
        for model_id in model_ids:
            tokens[model_id], absent = fetch_model_tokens_reporting_gaps(cloudwatch, model_id, start, end)
            if absent:
                missing[model_id] = absent
        reports = fetch_reports(session.client("logs"), function["log_group"], start, end)
        units = fetch_guardrail_units(cloudwatch, pricing["guardrails"]["per_1000_text_units"], start, end) \
            if args.guardrail else None
        fixed = args.fixed_monthly if args.fixed_monthly is not None else fixed_monthly_usd(pricing, args.free_tier)
        summary = summarize(
            pricing, tokens, reports, args.questions or len(reports), function["architecture"], units,
            fixed, [int(s) for s in args.scenarios.split(",")], price_overrides=overrides, tokens_only=args.tokens_only,
            missing_metrics=missing,
        )
    except MeasureError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    summary["window"] = {"start": start.isoformat(), "end": end.isoformat(), **function}
    print(render(summary))
    if args.json_path:
        args.json_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
