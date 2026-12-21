# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Rule-based diagnosis. Deterministic, explainable, and conservative: every conclusion carries its evidence,
what was ruled out, and a confidence. Output is advisory ("likely", "potential"), never a certification."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .signals import Window

RPM_THROTTLE = "RPM_THROTTLE"
TPM_THROTTLE = "TPM_THROTTLE"
CAPACITY_5XX = "CAPACITY_5XX"
COLD_START = "COLD_START"
LATENCY_REGRESSION = "LATENCY_REGRESSION"
GUARDRAIL_FP = "GUARDRAIL_FP"
UNKNOWN = "UNKNOWN"
HEALTHY = "HEALTHY"

LABELS = {
    RPM_THROTTLE: "Request-rate throttling (requests per minute)",
    TPM_THROTTLE: "Token-rate throttling (tokens per minute)",
    CAPACITY_5XX: "Service capacity or availability errors (5xx)",
    COLD_START: "Cold starts (slow first call, no errors)",
    LATENCY_REGRESSION: "Latency regression without errors",
    GUARDRAIL_FP: "Guardrail blocking legitimate traffic (potential false positives)",
    UNKNOWN: "Anomaly with no matching pattern",
    HEALTHY: "No anomaly detected",
}


@dataclass
class Thresholds:
    min_errors: float = 5            # ignore error classes below this many events in the window
    throttle_rate: float = 0.05      # share of attempts throttled to call it throttling
    server_error_rate: float = 0.05
    quota_util: float = 0.80         # quota utilisation at which a quota is the likely limiter
    growth: float = 1.5              # "grew" means current >= growth x baseline
    latency_factor: float = 2.0
    latency_min_delta_ms: float = 500.0
    cold_start_min: float = 3
    block_rate: float = 0.15
    block_growth: float = 3.0
    guardrail_min_checks: float = 10
    quiet_error_rate: float = 0.05   # "no errors" ceiling for latency / guardrail classes


@dataclass
class Quotas:
    """Optional per-minute quotas for the watched model (None = unknown)."""
    rpm: Optional[float] = None
    tpm: Optional[float] = None
    rpm_name: str = ""
    tpm_name: str = ""


@dataclass
class Evidence:
    metric: str
    current: str
    baseline: str
    note: str = ""


@dataclass
class Candidate:
    cls: str
    confidence: float
    reason: str


@dataclass
class Diagnosis:
    cls: str
    confidence: float
    summary: str
    evidence: list[Evidence] = field(default_factory=list)
    ruled_out: list[str] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LABELS[self.cls]

    @property
    def anomalous(self) -> bool:
        return self.cls != HEALTHY

    def to_dict(self) -> dict:
        return {"class": self.cls, "label": self.label, "confidence": round(self.confidence, 2), "summary": self.summary,
                "evidence": [e.__dict__ for e in self.evidence], "ruled_out": self.ruled_out,
                "candidates": [c.__dict__ for c in self.candidates], "caveats": self.caveats}


def _f(v: Optional[float], unit: str = "", digits: int = 0) -> str:
    return "n/a" if v is None else f"{v:,.{digits}f}{unit}"


def _pct(v: float) -> str:
    return f"{100 * v:.1f}%"


def _ratio(cur: Optional[float], base: Optional[float]) -> Optional[float]:
    if cur is None or not base:
        return None
    return cur / base


def _grew(cur: Optional[float], base: Optional[float], factor: float) -> bool:
    r = _ratio(cur, base)
    return r is not None and r >= factor


def classify(cur: Window, base: Window, quotas: Optional[Quotas] = None, th: Optional[Thresholds] = None, recent: Optional[Window] = None) -> Diagnosis:
    """``recent`` (the last couple of minutes) lets an error class that already stopped give way to one that is happening now."""
    th, quotas = th or Thresholds(), quotas or Quotas()
    cands: list[Candidate] = []
    evidence = [
        Evidence("Requests per minute", _f(cur.requests_per_min, digits=1), _f(base.requests_per_min, digits=1)),
        Evidence("Error rate", _pct(cur.error_rate), _pct(base.error_rate)),
        Evidence("Throttled calls", _f(cur.throttles), _f(base.throttles / base.minutes * cur.minutes if base.minutes else None, digits=1),
                 "baseline scaled to the same window length"),
        Evidence("Server errors (5xx)", _f(cur.server_errors), _f(base.server_errors / base.minutes * cur.minutes if base.minutes else None, digits=1)),
        Evidence("Latency p95", _f(cur.p95_ms, " ms"), _f(base.p95_ms, " ms"), "now = worst of the last 3 busy minutes; baseline = typical busy minute"),
        Evidence("Tokens per request", _f(cur.tokens_per_request), _f(base.tokens_per_request)),
    ]
    if cur.block_rate is not None:
        evidence.append(Evidence("Guardrail block rate", _pct(cur.block_rate), _pct(base.block_rate or 0.0)))
    if cur.cold_starts is not None:
        evidence.append(Evidence("Cold starts", _f(cur.cold_starts), _f(base.cold_starts)))
    caveats: list[str] = []
    if cur.attempts < th.min_errors:
        caveats.append("Very little traffic in the window; conclusions are low confidence.")

    quiet = cur.error_rate < th.quiet_error_rate

    # 1. guardrail blocking legitimate traffic: blocks up, errors quiet
    br = cur.block_rate
    if br is not None and (cur.guardrail_checks or 0) >= th.guardrail_min_checks and br >= th.block_rate:
        bb = base.block_rate or 0.0
        if bb < 0.02 or br >= th.block_growth * bb:
            conf = 0.9 if quiet else 0.6
            cands.append(Candidate(GUARDRAIL_FP, conf, f"guardrail block rate {_pct(br)} vs {_pct(bb)} baseline, error rate {_pct(cur.error_rate)}"))

    # 2. 5xx without a throttling story
    if cur.server_errors >= th.min_errors and cur.server_error_rate >= th.server_error_rate and cur.server_errors >= cur.throttles:
        cands.append(Candidate(CAPACITY_5XX, 0.85 if cur.throttles == 0 else 0.7,
                               f"{_f(cur.server_errors)} server errors ({_pct(cur.server_error_rate)} of attempts), throttles {_f(cur.throttles)}"))

    # 3. throttling: request-rate vs token-rate
    if cur.throttles >= th.min_errors and cur.throttle_rate >= th.throttle_rate and cur.throttles > cur.server_errors:
        cands.append(_throttle_candidate(cur, base, quotas, th, caveats))

    # 4. cold starts: slow, few errors, explicit signal required
    if (cur.cold_starts or 0) >= th.cold_start_min and quiet and _grew(cur.p95_ms, base.p95_ms, th.latency_factor):
        cands.append(Candidate(COLD_START, 0.85, f"{_f(cur.cold_starts)} cold starts and p95 {_f(cur.p95_ms, ' ms')} vs {_f(base.p95_ms, ' ms')}"))

    # 5. latency regression without errors
    if quiet and cur.p95_ms is not None and base.p95_ms and _grew(cur.p95_ms, base.p95_ms, th.latency_factor) \
            and cur.p95_ms - base.p95_ms >= th.latency_min_delta_ms and not any(c.cls == COLD_START for c in cands):
        longer = _grew(cur.output_per_request, base.output_per_request, th.growth)
        cands.append(Candidate(LATENCY_REGRESSION, 0.7 if longer else 0.55,
                               f"p95 {_f(cur.p95_ms, ' ms')} vs {_f(base.p95_ms, ' ms')}" + ("; replies are longer than usual" if longer else "")))

    cands.sort(key=lambda c: c.confidence, reverse=True)
    stale = _stopped_classes(cands, recent, th)
    if stale:                         # an earlier failure in this window has stopped and a different one is active: diagnose the latest minutes
        now = classify(recent, base, quotas, th)
        if now.anomalous and now.cls != UNKNOWN and now.cls not in stale:
            now.caveats.append(f"Earlier in the last {cur.minutes} minutes there was also {LABELS[next(iter(stale))].lower()}, but it has stopped; "
                               f"this diagnosis follows the last {recent.minutes} minutes.")
            return now
    if not cands:
        if cur.error_rate >= th.quiet_error_rate and cur.errors >= th.min_errors:
            return Diagnosis(UNKNOWN, 0.3, f"Error rate {_pct(cur.error_rate)} with no matching pattern.", evidence, [], [], caveats)
        return Diagnosis(HEALTHY, 0.9, "No anomaly versus the recent baseline.", evidence, [], [], caveats)
    top = cands[0]
    ruled = _ruled_out(top.cls, cur, base, th)
    return Diagnosis(top.cls, top.confidence, top.reason[0].upper() + top.reason[1:] + ".", evidence, ruled, cands, caveats)


def _stopped_classes(cands: list[Candidate], recent: Optional[Window], th: Thresholds) -> set[str]:
    """Throttling and capacity errors that were in the window but are (nearly) absent from its latest minutes, while the
    latest minutes show a different error class. Only fires when there is something else active to prefer."""
    if recent is None or recent.attempts < th.min_errors:
        return set()
    gone = set()
    if recent.throttles < th.min_errors / 2 and recent.server_errors >= th.min_errors:
        gone |= {c.cls for c in cands if c.cls in (TPM_THROTTLE, RPM_THROTTLE)}
    if recent.server_errors < th.min_errors / 2 and recent.throttles >= th.min_errors:
        gone |= {c.cls for c in cands if c.cls == CAPACITY_5XX}
    return gone


def _throttle_candidate(cur: Window, base: Window, q: Quotas, th: Thresholds, caveats: list[str]) -> Candidate:
    base_note = f"{_f(cur.throttles)} throttled calls ({_pct(cur.throttle_rate)} of attempts)"
    # decisive when the source can attribute throttles to a limit (for example from the "Too many requests" / "Too many tokens" messages)
    r_t, t_t = cur.throttles_rpm or 0.0, cur.throttles_tpm or 0.0
    if (cur.throttles_rpm is not None or cur.throttles_tpm is not None) and r_t + t_t >= 0.5 * cur.throttles and r_t + t_t > 0:
        if t_t >= 2 * r_t:
            return Candidate(TPM_THROTTLE, 0.9, f"{base_note}; {_f(t_t)} of them were reported as token-rate throttles and {_f(r_t)} as request-rate throttles")
        if r_t >= 2 * t_t:
            return Candidate(RPM_THROTTLE, 0.9, f"{base_note}; {_f(r_t)} of them were reported as request-rate throttles and {_f(t_t)} as token-rate throttles")
        caveats.append("Both request-rate and token-rate throttles were reported in similar numbers; both limits may be involved.")
    rpm_util = cur.requests_per_min / q.rpm if q.rpm else None
    tpm_util = (cur.tpm_peak / q.tpm) if (q.tpm and cur.tpm_peak is not None) else None
    if rpm_util is not None or tpm_util is not None:
        r, t = rpm_util or 0.0, tpm_util or 0.0
        if t >= th.quota_util and t >= r:
            return Candidate(TPM_THROTTLE, 0.85, f"{base_note}; token usage peaked at {_pct(t)} of the per-minute token quota ({q.tpm_name or 'matched quota'}), request rate at {_pct(r)}")
        if r >= th.quota_util:
            return Candidate(RPM_THROTTLE, 0.85, f"{base_note}; request rate at {_pct(r)} of the per-minute request quota ({q.rpm_name or 'matched quota'}), token usage at {_pct(t)}")
    caveats.append("Quotas could not be matched for this model, so the request-rate vs token-rate call uses traffic shape versus baseline. Check the Service Quotas console to confirm.")
    tok_g = _ratio(cur.tokens_per_request, base.tokens_per_request) or 0.0
    req_g = _ratio(cur.requests_per_min, base.requests_per_min) or 0.0
    if tok_g >= th.growth and tok_g >= req_g:
        return Candidate(TPM_THROTTLE, 0.6, f"{base_note}; tokens per request are {tok_g:.1f}x baseline while request rate is {req_g:.1f}x")
    if req_g >= th.growth:
        return Candidate(RPM_THROTTLE, 0.6, f"{base_note}; request rate is {req_g:.1f}x baseline while tokens per request are {tok_g:.1f}x")
    return (Candidate(TPM_THROTTLE, 0.4, f"{base_note}; token-heavy traffic, but neither rate clearly grew") if tok_g >= req_g
            else Candidate(RPM_THROTTLE, 0.4, f"{base_note}; neither rate clearly grew"))


def _ruled_out(cls: str, cur: Window, base: Window, th: Thresholds) -> list[str]:
    out = []
    if cls in (RPM_THROTTLE, TPM_THROTTLE):
        out.append("Not a capacity problem: server (5xx) errors are %s." % ("absent" if cur.server_errors == 0 else f"only {_f(cur.server_errors)}"))
        out.append("Not a guardrail issue: " + ("no guardrail signal configured." if cur.block_rate is None else f"block rate is {_pct(cur.block_rate)}."))
    if cls == CAPACITY_5XX:
        out.append("Not a quota issue: throttling is %s." % ("absent" if cur.throttles == 0 else f"minor ({_f(cur.throttles)})"))
    if cls in (COLD_START, LATENCY_REGRESSION, GUARDRAIL_FP):
        out.append(f"Not an outage or throttling: error rate is {_pct(cur.error_rate)}.")
    if cls == GUARDRAIL_FP:
        out.append("Not a model problem: model errors and latency are normal.")
    return out
