# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""CloudWatch dashboards: an overview and an investigation view, for any number of monitored model ids."""
from __future__ import annotations

import json
import os

from aws_cdk import Duration, aws_cloudwatch as cw
from constructs import Construct

BEDROCK = "AWS/Bedrock"
GUARD = "AWS/Bedrock/Guardrails"
SELF_NS = "TalAdvisor"
_VIEW = {"table": cw.LogQueryVisualizationType.TABLE, "line": cw.LogQueryVisualizationType.LINE}


def load_queries() -> list[dict]:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "..", "config", "cloudwatch_queries.json")) as f:
        return json.load(f)["queries"]


def _search(metric: str, stat: str = "Sum") -> cw.MathExpression:
    """Every model that has this metric in this account and Region, now and in future: new models appear without redeploying."""
    return cw.MathExpression(expression=f"SEARCH('{{{BEDROCK},ModelId}} MetricName=\"{metric}\"', '{stat}', 60)", period=Duration.minutes(1))


def _self(name: str, stat: str = "Sum", label: str | None = None) -> cw.Metric:
    return cw.Metric(namespace=SELF_NS, metric_name=name, statistic=stat, period=Duration.minutes(1), label=label or name)


def _text(md: str, h: int = 3) -> cw.TextWidget:
    return cw.TextWidget(markdown=md, width=24, height=h)


def _per_model(name: str, models=None, stat: str = "Sum") -> list[cw.MathExpression]:
    return [_search(name, stat)]


def _guardrail_pct(models: list[str], guardrails: list[list[str]]) -> list[cw.MathExpression]:
    out = []
    for i, (model, arn, ver) in enumerate(guardrails):
        dims = {"GuardrailArn": arn, "GuardrailVersion": ver}
        b = cw.Metric(namespace=GUARD, metric_name="InvocationsIntervened", statistic="Sum", period=Duration.minutes(1), dimensions_map=dims)
        c = cw.Metric(namespace=GUARD, metric_name="Invocations", statistic="Sum", period=Duration.minutes(1), dimensions_map=dims)
        out.append(cw.MathExpression(expression=f"100*b{i}/IF(c{i}>0,c{i},1)", using_metrics={f"b{i}": b, f"c{i}": c},
                                     label=f"% blocked ({model})", period=Duration.minutes(1)))
    return out


def build(scope: Construct, *, prefix: str, models: list[str], guardrails: list[list[str]], handler_log_group: str,
          handler_function: str, dlq_name: str) -> tuple[cw.Dashboard, cw.Dashboard]:
    overview = cw.Dashboard(scope, "Overview", dashboard_name=f"{prefix}-overview", default_interval=Duration.hours(1))
    inv = cw.Dashboard(scope, "Investigation", dashboard_name=f"{prefix}-investigation", default_interval=Duration.hours(1))
    handler_fn = lambda m, stat="Sum": cw.Metric(namespace="AWS/Lambda", metric_name=m, statistic=stat, period=Duration.minutes(1),  # noqa: E731
                                                  dimensions_map={"FunctionName": handler_function}, label=m)

    # ---------------- overview
    overview.add_widgets(_text(f"# Troubleshooting Advisor for LLM Inference: overview\nEvery Amazon Bedrock model with traffic in this account and Region (new ones appear by themselves). "
                               f"For a diagnosis open **{prefix}-investigation**. Other accounts and Regions: use the `list_workloads` tool or `tal-advisor workloads`."))
    overview.add_widgets(
        cw.GraphWidget(title="Invocations", left=_per_model("Invocations", models), stacked=True, width=8, height=6),
        cw.GraphWidget(title="Throttled calls", left=_per_model("InvocationThrottles", models), width=8, height=6),
        cw.GraphWidget(title="Server errors (5xx) and client errors (4xx)",
                       left=[_search("InvocationServerErrors"), _search("InvocationClientErrors")], width=8, height=6))
    overview.add_widgets(
        cw.GraphWidget(title="Latency p95 (ms)", left=_per_model("InvocationLatency", models, "p95"), width=8, height=6),
        cw.GraphWidget(title="Time to first token p95 (ms)", left=_per_model("TimeToFirstToken", models, "p95"), width=8, height=6),
        cw.GraphWidget(title="Tokens in / out", left=[_search("InputTokenCount"), _search("OutputTokenCount")], width=8, height=6))
    row = [cw.GraphWidget(title="Estimated token quota usage (per minute)", left=_per_model("EstimatedTPMQuotaUsage", models), width=8, height=6),
           cw.GraphWidget(title="Troubleshooting Advisor for LLM Inference incidents", left=[_self("IncidentsOpened"), _self("IncidentsRecovered")], width=8, height=6)]
    if guardrails:
        row.append(cw.GraphWidget(title="Guardrail block rate (%)", left=_guardrail_pct(models, guardrails), left_y_axis=cw.YAxisProps(min=0, max=100), width=8, height=6))
    else:
        row.append(cw.GraphWidget(title="Troubleshooting Advisor for LLM Inference emails", left=[_self("EmailsSent"), _self("EmailsFailed")], width=8, height=6))
    overview.add_widgets(*row)

    # ---------------- investigation
    inv.add_widgets(_text("# Troubleshooting Advisor for LLM Inference: investigation\nRead top to bottom. **1)** Which fingerprint moved? **2)** Open the matching evidence. "
                          "**3)** Check the handler log tables to see what the advisor concluded and who was emailed. **4)** Rule out the plumbing. "
                          f"Overview: [{prefix}-overview](#dashboards/dashboard/{prefix}-overview).", h=3))
    inv.add_widgets(_text("## 1. Failure fingerprints\n**Request-rate throttling**: throttles with high request volume. **Token-rate throttling**: throttles with large tokens per request or "
                          "quota usage near the limit. **Capacity**: 5xx at any volume. **Latency**: slow with no errors. **Guardrail**: blocks with no errors.", h=3))
    tok = [_search("InputTokenCount")]
    inv.add_widgets(
        cw.GraphWidget(title="Throttles vs input tokens", left=_per_model("InvocationThrottles", models), right=tok, right_y_axis=cw.YAxisProps(min=0, label="input tokens"), width=8, height=6),
        cw.GraphWidget(title="Throttles vs invocations (request rate)", left=_per_model("InvocationThrottles", models), right=_per_model("Invocations", models), right_y_axis=cw.YAxisProps(min=0), width=8, height=6),
        cw.GraphWidget(title="5xx vs invocations (capacity)", left=_per_model("InvocationServerErrors", models), right=_per_model("Invocations", models), right_y_axis=cw.YAxisProps(min=0), width=8, height=6))
    row = [cw.GraphWidget(title="Latency p50 / p95 and first token (ms)", left=[_search("InvocationLatency", "p50"), _search("InvocationLatency", "p95"), _search("TimeToFirstToken", "p95")], width=12, height=6)]
    row.append(cw.GraphWidget(title="Guardrail block rate (%)", left=_guardrail_pct(models, guardrails), left_y_axis=cw.YAxisProps(min=0, max=100), width=12, height=6) if guardrails
               else cw.GraphWidget(title="Estimated token quota usage (per minute)", left=_per_model("EstimatedTPMQuotaUsage", models), width=12, height=6))
    inv.add_widgets(*row)
    inv.add_widgets(_text("## 2. What the advisor did\nStructured logs from the incident handler: what it received, what it concluded, and who was emailed.", h=2))
    for q in load_queries():
        inv.add_widgets(cw.LogQueryWidget(title=q["title"], log_group_names=[handler_log_group], query_lines=q["query"].split("\n"),
                                          view=_VIEW[q["view"]], width=q["width"], height=q["height"]))
    inv.add_widgets(_text("## 3. Plumbing\nIf an expected email did not arrive, check handler errors, the dead-letter queue and SES delivery first.", h=2))
    dlq = cw.Metric(namespace="AWS/SQS", metric_name="ApproximateNumberOfMessagesVisible", statistic="Maximum", period=Duration.minutes(1),
                    dimensions_map={"QueueName": dlq_name}, label="undelivered alarm events (should be 0)")
    inv.add_widgets(
        cw.GraphWidget(title="Handler invocations and errors", left=[handler_fn("Invocations"), handler_fn("Errors")], width=8, height=6),
        cw.GraphWidget(title="Handler duration p95 (ms)", left=[handler_fn("Duration", "p95")], width=8, height=6),
        cw.GraphWidget(title="Dead-letter queue", left=[dlq], width=4, height=6),
        cw.GraphWidget(title="Emails", left=[_self("EmailsSent"), _self("EmailsFailed")], width=4, height=6))
    return overview, inv


def build_spoke_overview(scope: Construct, *, prefix: str) -> cw.Dashboard:
    """A small per-account dashboard for spoke-only deployments (the hub's dashboards live in the hub account)."""
    d = cw.Dashboard(scope, "SpokeOverview", dashboard_name=f"{prefix}-spoke-overview", default_interval=Duration.hours(1))
    d.add_widgets(_text("# Troubleshooting Advisor for LLM Inference: this account and Region\nEvery Amazon Bedrock model with traffic here. Incidents and reports are in the hub deployment."))
    d.add_widgets(
        cw.GraphWidget(title="Invocations", left=[_search("Invocations")], stacked=True, width=8, height=6),
        cw.GraphWidget(title="Throttled calls", left=[_search("InvocationThrottles")], width=8, height=6),
        cw.GraphWidget(title="Server errors (5xx)", left=[_search("InvocationServerErrors")], width=8, height=6))
    d.add_widgets(
        cw.GraphWidget(title="Latency p95 (ms)", left=[_search("InvocationLatency", "p95")], width=12, height=6),
        cw.GraphWidget(title="Estimated token quota usage (per minute)", left=[_search("EstimatedTPMQuotaUsage")], width=12, height=6))
    return d
