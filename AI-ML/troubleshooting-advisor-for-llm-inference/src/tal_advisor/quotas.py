# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Best-effort lookup of per-minute Bedrock quotas for a model id. Never raises: unknown quotas degrade confidence."""
from __future__ import annotations

import re

from .classifier import Quotas

_VENDOR = {"anthropic", "amazon", "meta", "mistral", "cohere", "ai21", "deepseek", "openai", "qwen", "writer", "stability"}
_NOISE = {"v1", "v2", "v0", "instruct", "preview"}


def model_tokens(model_id: str) -> tuple[list[str], bool, bool]:
    """-> (identifying tokens, is_cross_region, is_global) for a model or inference profile id."""
    mid = model_id.split("/")[-1].lower()
    is_global = mid.startswith("global.")
    cross = is_global or bool(re.match(r"^(us|eu|apac|jp|au|ca|us-gov)\.", mid))
    mid = re.sub(r"^(global|us|eu|apac|jp|au|ca|us-gov)\.", "", mid)
    mid = re.sub(r":\d+$", "", mid)
    mid = re.sub(r"-v\d+$", "", mid)
    mid = re.sub(r"-\d{8}", "", mid)
    parts = [p for p in re.split(r"[.\-_]", mid) if p and p not in _VENDOR and p not in _NOISE]
    return parts, cross, is_global


def _score(name: str, tokens: list[str], cross: bool, is_global: bool) -> int:
    n = name.lower()
    if not all(t in re.split(r"[^a-z0-9]+", n) for t in tokens if not t.isdigit()):
        return -1
    digits = [t for t in tokens if t.isdigit()]
    if digits and not all(d in re.split(r"[^a-z0-9]+", n) for d in digits):
        return -1
    s = 1
    has_global, has_cross = "global" in n, "cross-region" in n
    if is_global:
        s += 4 if has_global else (1 if has_cross else 0)
    elif cross:
        s += 3 if (has_cross and not has_global) else (-1 if has_global else 0)
    elif has_cross or has_global:
        s -= 2
    if "invokemodel" in n or "converse" in n:
        s += 1
    return s


def lookup_quotas(sq, model_id: str) -> Quotas:
    """``sq`` is a boto3 service-quotas client."""
    try:
        tokens, cross, is_global = model_tokens(model_id)
        if not tokens:
            return Quotas()
        best = {"rpm": (-1, None), "tpm": (-1, None)}
        for page in sq.get_paginator("list_service_quotas").paginate(ServiceCode="bedrock"):
            for q in page["Quotas"]:
                name = q["QuotaName"]
                kind = "rpm" if "requests per minute" in name.lower() else "tpm" if "tokens per minute" in name.lower() else None
                if not kind:
                    continue
                sc = _score(name, tokens, cross, is_global)
                if sc > best[kind][0]:
                    best[kind] = (sc, q)
        out = Quotas()
        if best["rpm"][1]:
            out.rpm, out.rpm_name = float(best["rpm"][1]["Value"]), best["rpm"][1]["QuotaName"]
        if best["tpm"][1]:
            out.tpm, out.tpm_name = float(best["tpm"][1]["Value"]), best["tpm"][1]["QuotaName"]
        return out
    except Exception:  # noqa: BLE001 - advisory path must never fail the incident flow
        return Quotas()


def resolve_quotas(cfg, sq, model_id: str) -> Quotas:
    """Static quotas declared in the custom-namespace adapter config (``{"quotas": {"rpm": N, "tpm": M}}``) win;
    otherwise look the model's quotas up in Service Quotas."""
    declared = (getattr(cfg, "adapter", None) or {}).get("quotas")
    if declared:
        return Quotas(rpm=declared.get("rpm"), tpm=declared.get("tpm"), rpm_name=declared.get("rpm_name", "configured request quota"),
                      tpm_name=declared.get("tpm_name", "configured token quota"))
    return lookup_quotas(sq, model_id)
