# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""S3 key layout for a fan-out run, shared by the worker and the aggregator.

Keeping the format in one place means the aggregator can tell which targets
produced a result file and which did not.
"""

from __future__ import annotations

from typing import Any


def result_key(run_id: str, account_id: str | None, region: str) -> str:
    """Key of one target's result file."""
    return f"runs/{run_id}/results/{account_id or 'self'}_{region}.json"


def results_prefix(run_id: str) -> str:
    """Prefix that holds every result file for a run."""
    return f"runs/{run_id}/results/"


def expected_result_keys(run_id: str, targets: list[dict[str, Any]]) -> set[str]:
    """Result keys that a complete run would contain for the given targets."""
    return {result_key(run_id, t.get("account_id"), t["region"]) for t in targets}
