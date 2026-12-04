# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Check registry, runner, polling and report assembly. No AWS or HTTP in here."""

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

PASS, FAIL, SKIP, PENDING = "pass", "fail", "skip", "pending"


class CheckFailed(Exception):
    """The deployment does not meet the criterion; ``evidence`` goes into the report."""

    def __init__(self, message: str, evidence: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.evidence = evidence or {}


class CheckSkipped(Exception):
    """The check cannot run in this configuration (missing input, switched off)."""


class CheckPending(Exception):
    """The evidence has not arrived yet (for example CloudTrail delivery lag)."""


@dataclass
class CheckResult:
    id: str
    group: str
    title: str
    status: str
    detail: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    duration_s: float = 0.0


@dataclass(frozen=True)
class CheckSpec:
    id: str
    group: str
    title: str
    fn: Callable[[Any], Optional[Dict[str, Any]]]
    spends_model: bool = False


REGISTRY: List[CheckSpec] = []


def check(group: str, check_id: str, title: str, spends_model: bool = False):
    """Register a check. The function returns evidence (a dict) on success and raises on failure."""
    def decorator(fn):
        REGISTRY.append(CheckSpec(check_id, group, title, fn, spends_model))
        return fn
    return decorator


def poll(fn: Callable[[], Any], timeout_s: float, interval_s: float = 0.5,
         clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> Any:
    """Call ``fn`` until it returns something truthy or the timeout passes; returns the last value."""
    deadline = clock() + timeout_s
    value = fn()
    while not value and clock() < deadline:
        sleep(interval_s)
        value = fn()
    return value


def select(specs: List[CheckSpec], only: Optional[List[str]] = None, skip: Optional[List[str]] = None) -> List[CheckSpec]:
    """Filter by group or check id. Unknown names are an error so a typo cannot silently skip a check."""
    known = {s.id for s in specs} | {s.group for s in specs}
    unknown = [n for n in (only or []) + (skip or []) if n not in known]
    if unknown:
        raise ValueError(f"Unknown check or group: {', '.join(unknown)}. Known: {', '.join(sorted(known))}")
    chosen = [s for s in specs if not only or s.id in only or s.group in only]
    return [s for s in chosen if s.id not in (skip or []) and s.group not in (skip or [])]


def run_checks(specs: List[CheckSpec], ctx: Any, allow_model: bool = True,
               clock: Callable[[], float] = time.monotonic) -> List[CheckResult]:
    results = []
    for spec in specs:
        started = clock()
        if spec.spends_model and not allow_model:
            result = CheckResult(spec.id, spec.group, spec.title, SKIP, "model calls disabled (--no-model-calls)")
        else:
            result = _run_one(spec, ctx)
        result.duration_s = round(clock() - started, 2)
        results.append(result)
        print(f"[{result.status.upper():7}] {spec.group}/{spec.id}: {result.detail or spec.title}", flush=True)
    return results


def _run_one(spec: CheckSpec, ctx: Any) -> CheckResult:
    base = (spec.id, spec.group, spec.title)
    try:
        evidence = spec.fn(ctx) or {}
        return CheckResult(*base, PASS, evidence.pop("detail", ""), evidence)
    except CheckFailed as err:
        return CheckResult(*base, FAIL, str(err), err.evidence)
    except CheckSkipped as err:
        return CheckResult(*base, SKIP, str(err))
    except CheckPending as err:
        return CheckResult(*base, PENDING, str(err))
    except Exception as err:  # a crashing check is a failed check, not a crashed run
        return CheckResult(*base, FAIL, f"{type(err).__name__}: {err}")


def build_report(results: List[CheckResult], metadata: Dict[str, Any]) -> Dict[str, Any]:
    counts = {s: sum(1 for r in results if r.status == s) for s in (PASS, FAIL, SKIP, PENDING)}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        **metadata,
        "summary": {**counts, "total": len(results), "ok": counts[FAIL] == 0},
        "checks": [r.__dict__ for r in results],
    }


def exit_code(report: Dict[str, Any], strict: bool = False) -> int:
    """Non-zero on any failure. With ``strict``, checks still pending also fail the run."""
    summary = report["summary"]
    if summary[FAIL]:
        return 1
    return 1 if strict and summary[PENDING] else 0
