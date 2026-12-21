# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Normalised inference signals.

Adapters turn provider metrics into a ``Series`` (metric key -> {epoch minute: value}); ``Window`` summarises a
slice of it. The classifier only ever sees ``Window`` objects, so any metric source can be plugged in.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Optional

# metric keys every adapter may provide
SUM_KEYS = ("requests", "throttles", "client_errors", "server_errors", "input_tokens", "output_tokens",
            "guardrail_checks", "guardrail_blocks", "cold_starts", "tpm_usage", "throttles_rpm", "throttles_tpm")
PCT_KEYS = ("p50", "p95", "ttft_p95")

Series = dict[str, dict[int, float]]


def minute(ts: float) -> int:
    return int(ts // 60)


@dataclass
class Window:
    """Aggregates over ``minutes`` one-minute buckets. ``None`` means the source does not provide that signal."""
    minutes: int
    requests: float = 0.0
    throttles: float = 0.0
    client_errors: float = 0.0
    server_errors: float = 0.0
    input_tokens: float = 0.0
    output_tokens: float = 0.0
    p50_ms: Optional[float] = None
    p95_ms: Optional[float] = None
    ttft_p95_ms: Optional[float] = None
    tpm_peak: Optional[float] = None
    guardrail_checks: Optional[float] = None
    guardrail_blocks: Optional[float] = None
    cold_starts: Optional[float] = None
    throttles_rpm: Optional[float] = None    # throttles the source can attribute to the request-rate limit (optional)
    throttles_tpm: Optional[float] = None    # ... and to the token-rate limit (optional)

    @property
    def attempts(self) -> float:
        """Throttled calls are not counted as invocations by the provider, so add them back."""
        return self.requests + self.throttles

    @property
    def errors(self) -> float:
        return self.throttles + self.client_errors + self.server_errors

    @property
    def error_rate(self) -> float:
        return self.errors / self.attempts if self.attempts else 0.0

    @property
    def throttle_rate(self) -> float:
        return self.throttles / self.attempts if self.attempts else 0.0

    @property
    def server_error_rate(self) -> float:
        return self.server_errors / self.attempts if self.attempts else 0.0

    @property
    def requests_per_min(self) -> float:
        return self.attempts / self.minutes if self.minutes else 0.0

    @property
    def tokens_per_request(self) -> float:
        return (self.input_tokens + self.output_tokens) / self.requests if self.requests else 0.0

    @property
    def output_per_request(self) -> float:
        return self.output_tokens / self.requests if self.requests else 0.0

    @property
    def block_rate(self) -> Optional[float]:
        if self.guardrail_checks is None or self.guardrail_blocks is None:
            return None
        return self.guardrail_blocks / self.guardrail_checks if self.guardrail_checks else 0.0

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("minutes", "requests", "throttles", "client_errors", "server_errors", "input_tokens",
                                           "output_tokens", "p50_ms", "p95_ms", "ttft_p95_ms", "tpm_peak", "guardrail_checks",
                                           "guardrail_blocks", "cold_starts", "throttles_rpm", "throttles_tpm")}
        d.update(error_rate=self.error_rate, throttle_rate=self.throttle_rate, requests_per_min=self.requests_per_min,
                 tokens_per_request=self.tokens_per_request, block_rate=self.block_rate)
        return d


def _sum(series: Series, key: str, lo: int, hi: int) -> Optional[float]:
    s = series.get(key)
    if s is None:
        return None
    return float(sum(v for m, v in s.items() if lo <= m < hi))


def _weighted(series: Series, key: str, lo: int, hi: int) -> Optional[float]:
    """Request-weighted mean of a per-minute percentile (an approximation of the window percentile)."""
    s = series.get(key)
    if not s:
        return None
    req = series.get("requests", {})
    num = den = 0.0
    for m, v in s.items():
        if lo <= m < hi:
            w = req.get(m, 0.0) or 1.0
            num += v * w
            den += w
    return num / den if den else None


def _active(series: Series, lo: int, hi: int) -> list[int]:
    """Minutes that had any traffic. Rates are computed over these, so bursty traffic is not diluted by idle minutes."""
    parts = [series.get(k, {}) for k in ("requests", "throttles", "client_errors", "server_errors")]
    return [m for m in range(lo, hi) if sum(p.get(m, 0.0) for p in parts) > 0]


PEAK_MINUTES = 3        # how many of the most recent busy minutes a latency peak is taken over
PEAK_MIN_REQUESTS = 3   # a minute needs at least this many requests for its percentile to count


def _peak(series: Series, key: str, active: list[int]) -> Optional[float]:
    """Worst per-minute percentile among the last few busy minutes. An alarm fires on the first bad minutes, and a request-weighted
    average over the whole window dilutes them with the healthy minutes before it; a minimum volume stops a stray request counting."""
    s_, req = series.get(key), series.get("requests", {})
    if not s_:
        return None
    recent = [m for m in active if m in s_][-PEAK_MINUTES:]
    busy = [s_[m] for m in recent if req.get(m, 0.0) >= PEAK_MIN_REQUESTS]
    return max(busy) if busy else (statistics.mean([s_[m] for m in recent]) if recent else None)


def _median(vals: list[float]) -> Optional[float]:
    return statistics.median(vals) if vals else None


def summarize(series: Series, start_min: int, end_min: int, robust: bool = False) -> Window:
    """Summarise minutes [start_min, end_min).

    ``robust=False`` (current window): totals, with ``minutes`` = number of active minutes.
    ``robust=True`` (baseline): the median of each metric over active minutes, expressed per minute (``minutes`` = 1), so a few bad
    minutes earlier in the baseline period do not shift what "normal" means."""
    active = _active(series, start_min, end_min)
    if not robust:
        g = lambda k: _sum(series, k, start_min, end_min)  # noqa: E731
        tpm = series.get("tpm_usage")
        tpm_peak = max((v for m, v in tpm.items() if start_min <= m < end_min), default=None) if tpm else None
        return Window(
            minutes=len(active) or max(1, end_min - start_min),
            requests=g("requests") or 0.0, throttles=g("throttles") or 0.0, client_errors=g("client_errors") or 0.0,
            server_errors=g("server_errors") or 0.0, input_tokens=g("input_tokens") or 0.0, output_tokens=g("output_tokens") or 0.0,
            p50_ms=_weighted(series, "p50", start_min, end_min), p95_ms=_peak(series, "p95", active),
            ttft_p95_ms=_peak(series, "ttft_p95", active), tpm_peak=tpm_peak,
            guardrail_checks=g("guardrail_checks"), guardrail_blocks=g("guardrail_blocks"), cold_starts=g("cold_starts"),
            throttles_rpm=g("throttles_rpm"), throttles_tpm=g("throttles_tpm"))

    def med(k: str, default: Optional[float] = None) -> Optional[float]:
        s_ = series.get(k)
        if s_ is None:
            return default
        return _median([s_.get(m, 0.0) for m in active]) if active else (0.0 if default is not None else None)

    def pct(k: str) -> Optional[float]:
        s_ = series.get(k)
        return _median([s_[m] for m in active if m in s_]) if s_ else None

    return Window(
        minutes=1, requests=med("requests", 0.0) or 0.0, throttles=med("throttles", 0.0) or 0.0, client_errors=med("client_errors", 0.0) or 0.0,
        server_errors=med("server_errors", 0.0) or 0.0, input_tokens=med("input_tokens", 0.0) or 0.0, output_tokens=med("output_tokens", 0.0) or 0.0,
        p50_ms=pct("p50"), p95_ms=pct("p95"), ttft_p95_ms=pct("ttft_p95"), tpm_peak=med("tpm_usage"),
        guardrail_checks=med("guardrail_checks"), guardrail_blocks=med("guardrail_blocks"), cold_starts=med("cold_starts"),
        throttles_rpm=med("throttles_rpm"), throttles_tpm=med("throttles_tpm"))
