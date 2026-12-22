# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Metric adapters: turn a metric source into the normalised ``Series``."""
from .base import MetricAdapter, get_series  # noqa: F401
from .bedrock import BedrockAdapter  # noqa: F401
from .namespace import NamespaceAdapter  # noqa: F401


def build_adapter(cw, cfg, subject: str) -> MetricAdapter:
    """The metric source for ``subject``: Bedrock native metrics by default, or a custom namespace described in ``cfg.adapter``::

        {"type": "namespace", "namespace": "MyApp/Inference", "dimensions": {"Workload": "chat"},
         "mapping": {"requests": ["Requests", "Sum"], "p95": ["Latency", "p95"],
                     "server_errors": ["Errors", "Sum", {"ErrorKind": "capacity_503"}]}}
    """
    a = getattr(cfg, "adapter", None)
    if a and a.get("type") == "namespace":
        mapping = {k: (v[0], v[1], v[2] if len(v) > 2 else {}) for k, v in a["mapping"].items()}
        return NamespaceAdapter(cw, subject, a["namespace"], a.get("dimensions", {}), mapping, bool(a.get("requests_include_throttles")))
    gr = [(arn, ver) for model, arn, ver in cfg.guardrails if model == subject]
    return BedrockAdapter(cw, subject, gr)
