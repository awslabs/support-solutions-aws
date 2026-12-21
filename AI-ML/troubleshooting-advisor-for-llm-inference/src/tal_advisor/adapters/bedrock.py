# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Amazon Bedrock native CloudWatch metrics (namespace AWS/Bedrock, dimension ModelId) plus optional guardrail metrics."""
from __future__ import annotations

import datetime as dt

from ..signals import Series
from .base import get_series, metric_query

NS = "AWS/Bedrock"
GR_NS = "AWS/Bedrock/Guardrails"

# key -> (metric name, statistic)
MODEL_METRICS = {
    "requests": ("Invocations", "Sum"), "throttles": ("InvocationThrottles", "Sum"),
    "client_errors": ("InvocationClientErrors", "Sum"), "server_errors": ("InvocationServerErrors", "Sum"),
    "input_tokens": ("InputTokenCount", "Sum"), "output_tokens": ("OutputTokenCount", "Sum"),
    "p50": ("InvocationLatency", "p50"), "p95": ("InvocationLatency", "p95"),
    "ttft_p95": ("TimeToFirstToken", "p95"), "tpm_usage": ("EstimatedTPMQuotaUsage", "Sum"),
}
ZERO_FILL = {"requests", "throttles", "client_errors", "server_errors", "input_tokens", "output_tokens", "tpm_usage",
             "guardrail_checks", "guardrail_blocks", "throttles_rpm", "throttles_tpm", "cold_starts"}


class BedrockAdapter:
    """Watches one model id (or inference profile id). ``guardrails`` is a list of (guardrail ARN, version)."""

    def __init__(self, cw, model_id: str, guardrails: list[tuple[str, str]] | None = None):
        self.cw, self.subject, self.guardrails = cw, model_id, guardrails or []

    def fetch(self, start: dt.datetime, end: dt.datetime) -> Series:
        queries, keymap = [], {}
        for i, (key, (name, stat)) in enumerate(MODEL_METRICS.items()):
            qid = f"m{i}"
            keymap[qid] = key
            queries.append(metric_query(qid, NS, name, {"ModelId": self.subject}, stat))
        for j, (arn, ver) in enumerate(self.guardrails):
            dims = {"GuardrailArn": arn, "GuardrailVersion": ver}
            for key, name in (("guardrail_checks", "Invocations"), ("guardrail_blocks", "InvocationsIntervened")):
                qid = f"g{j}{key[10]}"  # g0c / g0b
                keymap[qid] = f"{key}#{j}"
                queries.append(metric_query(qid, GR_NS, name, dims, "Sum"))
        raw = get_series(self.cw, queries, start, end, keymap, ZERO_FILL | {f"{k}#{j}" for j in range(len(self.guardrails))
                                                                          for k in ("guardrail_checks", "guardrail_blocks")})
        # fold guardrail series (one per guardrail) into a single sum
        for key in ("guardrail_checks", "guardrail_blocks"):
            parts = [raw.pop(f"{key}#{j}") for j in range(len(self.guardrails)) if f"{key}#{j}" in raw]
            if parts:
                folded: dict[int, float] = {}
                for p in parts:
                    for m, v in p.items():
                        folded[m] = folded.get(m, 0.0) + v
                raw[key] = folded
        return raw
