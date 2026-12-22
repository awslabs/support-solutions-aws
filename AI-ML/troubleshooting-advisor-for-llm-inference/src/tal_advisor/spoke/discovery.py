# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Find the workloads to watch in one account and Region.

Three sources, merged:
  * discovered: every ``ModelId`` that has Amazon Bedrock metrics (unless auto discovery is off)
  * tagged: application inference profiles tagged ``tal:workload`` / ``tal:owner`` / ``tal:tier`` give a workload its name,
    owner and tier; ``tal:watch=false`` opts a profile out, ``tal:watch=true`` opts it in when auto discovery is off
  * static: model ids passed at deployment time, always watched
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import NS, TAG_OWNER, TAG_TIER, TAG_WATCH, TAG_WORKLOAD, TIERS, Workload


@dataclass
class Profile:
    id: str
    arn: str
    name: str
    tags: dict

    def matches(self, model_id: str) -> bool:
        return model_id in (self.id, self.arn) or model_id.endswith("/" + self.id)


@dataclass
class Discovery:
    workloads: list[Workload] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)       # problems that did not stop discovery (missing permission, API error)


def seen_model_ids(cw) -> list[str]:
    """Model ids with Bedrock invocation metrics (CloudWatch keeps listing a metric for two weeks after its last datapoint)."""
    out: set[str] = set()
    for page in cw.get_paginator("list_metrics").paginate(Namespace=NS, MetricName="Invocations"):
        for m in page["Metrics"]:
            dims = {d["Name"]: d["Value"] for d in m.get("Dimensions", [])}
            if set(dims) == {"ModelId"}:
                out.add(dims["ModelId"])
    return sorted(out)


def application_profiles(bedrock) -> list[Profile]:
    out = []
    for page in bedrock.get_paginator("list_inference_profiles").paginate(typeEquals="APPLICATION"):
        for p in page.get("inferenceProfileSummaries", []):
            tags = bedrock.list_tags_for_resource(resourceARN=p["inferenceProfileArn"]).get("tags", [])
            out.append(Profile(p["inferenceProfileId"], p["inferenceProfileArn"], p.get("inferenceProfileName", ""), {t["key"]: t["value"] for t in tags}))
    return out


def _tier(tags: dict) -> str:
    t = (tags.get(TAG_TIER) or "prod").lower()
    return t if t in TIERS else "prod"


def _is_tagged(tags: dict) -> bool:
    return bool(tags.get(TAG_WORKLOAD)) or (tags.get(TAG_WATCH) or "").lower() == "true"


def discover(cw, bedrock, *, static_models: list[str] = (), guardrails: list[list[str]] = (), auto: bool = True) -> Discovery:
    d = Discovery()
    try:
        seen = seen_model_ids(cw)
    except Exception as e:  # noqa: BLE001 - keep what we can, say what failed
        seen, _ = [], d.notes.append(f"could not list Bedrock metrics: {type(e).__name__}: {e}"[:300])
    try:
        profiles = application_profiles(bedrock)
    except Exception as e:  # noqa: BLE001
        profiles, _ = [], d.notes.append(f"could not read inference profile tags (add bedrock:ListInferenceProfiles and bedrock:ListTagsForResource): {type(e).__name__}"[:300])

    def gr(model: str) -> tuple:
        return tuple((arn, ver) for m, arn, ver in guardrails if m == model)

    found: dict[str, Workload] = {}
    for m in seen:
        p = next((p for p in profiles if p.matches(m)), None)
        tags = p.tags if p else {}
        if (tags.get(TAG_WATCH) or "").lower() == "false":
            continue
        if not auto and not (p and _is_tagged(tags)):
            continue
        name = tags.get(TAG_WORKLOAD) or (p.name if p else "") or m
        found[m] = Workload(name, m, tags.get(TAG_OWNER, ""), _tier(tags), "tag" if p and _is_tagged(tags) else "discovered", gr(m))
    for p in profiles:                       # tagged profiles that have no traffic yet are watched from the start
        if (p.tags.get(TAG_WATCH) or "").lower() == "false" or not _is_tagged(p.tags) or any(p.matches(m) for m in found):
            continue
        found[p.id] = Workload(p.tags.get(TAG_WORKLOAD) or p.name or p.id, p.id, p.tags.get(TAG_OWNER, ""), _tier(p.tags), "tag", gr(p.id))
    for m in static_models:
        if m not in found and not any(m in (w.model_id,) for w in found.values()):
            found[m] = Workload(m, m, "", "prod", "static", gr(m))
    d.workloads = sorted(found.values(), key=lambda w: (w.name, w.model_id))
    return d
