# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What the spoke watches (workloads) and what it creates for each (alarm specs)."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

TAG_WORKLOAD, TAG_OWNER, TAG_TIER, TAG_WATCH = "tal:workload", "tal:owner", "tal:tier", "tal:watch"
TIERS = ("prod", "dev")          # dev: throttle and server-error alarms only (no latency anomaly alarm, which costs more)
MANAGED = "spoke"                # marker value that says "created and owned by the reconciler"
NS, GR_NS = "AWS/Bedrock", "AWS/Bedrock/Guardrails"


def slug(s: str, limit: int = 80) -> str:
    out = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    if len(out) > limit:       # keep names unique when truncated
        out = f"{out[:limit - 9]}-{hashlib.sha1(s.encode(), usedforsecurity=False).hexdigest()[:8]}"
    return out


@dataclass(frozen=True)
class Workload:
    name: str
    model_id: str                 # the value of the ModelId dimension (model id, inference profile id or ARN)
    owner: str = ""
    tier: str = "prod"
    source: str = "discovered"    # discovered | static | tag
    guardrails: tuple = ()        # ((arn, version), ...)

    def to_dict(self) -> dict:
        return {"name": self.name, "model_id": self.model_id, "owner": self.owner, "tier": self.tier, "source": self.source}


@dataclass
class Thresholds:
    throttle: float = 5
    server_error: float = 3
    guardrail_block_pct: float = 25
    latency: bool = True


@dataclass
class AlarmSpec:
    name: str
    kind: str                      # throttles | server-errors | latency | guardrail | composite
    kwargs: dict = field(default_factory=dict)      # put_metric_alarm / put_composite_alarm arguments (without description)
    workload: str = ""
    model_id: str = ""
    what: str = ""
    owner: str = ""
    tier: str = "prod"

    @property
    def is_composite(self) -> bool:
        return self.kind == "composite"

    def fingerprint(self) -> str:
        return hashlib.sha1(json.dumps([self.name, self.kwargs, self.owner, self.tier], sort_keys=True, default=str).encode(), usedforsecurity=False).hexdigest()[:12]

    def description(self) -> str:
        d = {"tal": 1, "managed": MANAGED, "model_id": self.model_id, "workload": self.workload, "owner": self.owner, "tier": self.tier,
             "kind": self.kind, "what": self.what, "fp": self.fingerprint()}
        text = json.dumps(d)
        if len(text) > 1024:                                  # CloudWatch limit
            d["what"] = ""
            text = json.dumps(d)
        return text

    def put_args(self) -> dict:
        return {**self.kwargs, "AlarmName": self.name, "AlarmDescription": self.description()}


def parse_marker(description: str) -> dict | None:
    try:
        d = json.loads(description or "")
        return d if isinstance(d, dict) and d.get("tal") else None
    except (ValueError, TypeError):
        return None


def _metric(model: str, name: str) -> dict:
    return {"Namespace": NS, "MetricName": name, "Dimensions": [{"Name": "ModelId", "Value": model}]}


def specs_for(prefix: str, w: Workload, th: Thresholds) -> list[AlarmSpec]:
    sl = slug(w.model_id)
    common = dict(EvaluationPeriods=3, DatapointsToAlarm=2, TreatMissingData="notBreaching", ComparisonOperator="GreaterThanOrEqualToThreshold")
    ctx = dict(workload=w.name, model_id=w.model_id, owner=w.owner, tier=w.tier)
    out = [
        AlarmSpec(f"{prefix}-{sl}-throttles", "throttles", dict(**_metric(w.model_id, "InvocationThrottles"), Statistic="Sum", Period=60, Threshold=th.throttle, **common),
                  what="Bedrock is throttling requests", **ctx),
        AlarmSpec(f"{prefix}-{sl}-server-errors", "server-errors", dict(**_metric(w.model_id, "InvocationServerErrors"), Statistic="Sum", Period=60, Threshold=th.server_error, **common),
                  what="Bedrock server errors (5xx)", **ctx)]
    if th.latency and w.tier != "dev":
        out.append(AlarmSpec(f"{prefix}-{sl}-latency", "latency", dict(
            Metrics=[{"Id": "m1", "ReturnData": True, "MetricStat": {"Metric": {k: v for k, v in _metric(w.model_id, "InvocationLatency").items()}, "Period": 60, "Stat": "p95"}},
                     {"Id": "band", "Expression": "ANOMALY_DETECTION_BAND(m1, 3)", "Label": "expected range", "ReturnData": True}],
            ThresholdMetricId="band", ComparisonOperator="GreaterThanUpperThreshold", EvaluationPeriods=5, DatapointsToAlarm=4, TreatMissingData="notBreaching"),
            what="Latency above the learned normal band", **ctx))
    for i, (arn, ver) in enumerate(w.guardrails):
        dims = [{"Name": "GuardrailArn", "Value": arn}, {"Name": "GuardrailVersion", "Value": ver}]
        q = lambda qid, metric: {"Id": qid, "ReturnData": False, "MetricStat": {"Metric": {"Namespace": GR_NS, "MetricName": metric, "Dimensions": dims}, "Period": 300, "Stat": "Sum"}}  # noqa: E731
        out.append(AlarmSpec(f"{prefix}-{sl}-guardrail-{i}", "guardrail", dict(
            Metrics=[q("b", "InvocationsIntervened"), q("c", "Invocations"), {"Id": "e", "Expression": "IF(c>=10, 100*b/c, 0)", "Label": "% blocked", "ReturnData": True}],
            Threshold=th.guardrail_block_pct, EvaluationPeriods=3, DatapointsToAlarm=2, TreatMissingData="notBreaching", ComparisonOperator="GreaterThanOrEqualToThreshold"),
            what="Guardrail is blocking an unusual share of traffic", **ctx))
    return out


def composite_for(prefix: str, name: str, members: list[AlarmSpec]) -> AlarmSpec:
    rule = " OR ".join(f'ALARM("{m.name}")' for m in sorted(members, key=lambda m: m.name))
    first = sorted(members, key=lambda m: m.name)[0]
    return AlarmSpec(f"{prefix}-wl-{slug(name)}", "composite", {"AlarmRule": rule}, workload=name, model_id=first.model_id, owner=first.owner,
                     tier=first.tier, what="Overall state of the workload (any of its alarms)")
