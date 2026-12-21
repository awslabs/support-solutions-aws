# What the Troubleshooting Advisor for LLM Inference detects, and exactly how

This page describes every scenario the advisor can diagnose and the algorithm behind each one: what raises an alarm, what data the diagnosis reads, the rules and thresholds in the order they run, how confidence is set, and what the advisor cannot tell you. The numbers below are the defaults in `src/tal_advisor/classifier.py`; a unit test keeps this page and the code in step.

All output is advisory. A diagnosis is a rule-based reading of CloudWatch metrics, not a certification, and the confidence is a heuristic score, not a probability.

## 1. Two stages: an alarm raises the question, the classifier answers it

1. **Detection (CloudWatch alarms).** Cheap, always on, and deliberately simple. An alarm only says "something is off for this model".
2. **Diagnosis (the classifier).** When an alarm changes state, the handler reads fresh metrics, compares the latest minutes with a baseline, and decides which scenario fits and why. The alarm that fired does not choose the scenario: a throttle alarm can end in a token-rate, a request-rate or even a capacity diagnosis, depending on the data.

### Alarms created for each watched model

| Alarm | Fires when | Evaluation |
|---|---|---|
| `...-throttles` | `InvocationThrottles` (sum per minute) is at least `throttle_threshold` (default 5) | 2 of the last 3 minutes |
| `...-server-errors` | `InvocationServerErrors` is at least `server_error_threshold` (default 3) | 2 of the last 3 minutes |
| `...-latency` | p95 `InvocationLatency` is above a CloudWatch anomaly band (3 standard deviations) | 4 of the last 5 minutes. Skipped with `latency_alarm=false` or for `tal:tier=dev` workloads |
| `...-guardrail-N` | Guardrail block rate (`InvocationsIntervened` / `Invocations`, over 5-minute periods, only with at least 10 checks) is at least `guardrail_block_pct` (default 25%) | 2 of the last 3 periods. Only for guardrails you list |

Missing data counts as not breaching, so a model with no traffic stays quiet. A composite alarm per workload (`<prefix>-wl-<workload>`) is `ALARM` when any of the workload's alarms is; it feeds the fleet view and never opens an incident by itself.

**Not alarmed by default:** client errors (4xx other than throttling), token-usage growth without errors, and cold starts. Cold starts have no Bedrock metric at all; they need a signal you supply (see "Cold starts" below).

## 2. What the diagnosis reads

| Signal | Source (Amazon Bedrock) |
|---|---|
| Requests | `Invocations` |
| Throttles | `InvocationThrottles` (Bedrock does not count throttled calls as invocations, so **attempts = requests + throttles**) |
| Client and server errors | `InvocationClientErrors`, `InvocationServerErrors` |
| Tokens | `InputTokenCount`, `OutputTokenCount` |
| Latency | `InvocationLatency` p50 and p95, `TimeToFirstToken` p95 |
| Token quota use | `EstimatedTPMQuotaUsage` |
| Guardrail checks and blocks | `AWS/Bedrock/Guardrails` `Invocations`, `InvocationsIntervened` (listed guardrails only) |
| Per-minute quotas | Service Quotas (see "Quota matching") |

Other platforms plug in through an adapter that maps their own metrics to the same names ([DEPLOYMENT.md](../DEPLOYMENT.md#watching-your-own-metrics)). A signal the source does not provide is treated as "not provided", and any rule that needs it simply does not run.

## 3. Windows and baseline

| Window | Length | Used for |
|---|---|---|
| **Current** | last 5 minutes | totals and rates for the rules below |
| **Recent** | last 2 minutes | the recency check (section 5) |
| **Baseline** | the 180 minutes before the current window, leaving a 2-minute gap | what "normal" looks like |

* **Rates use active minutes only.** A minute with no traffic is not counted, so bursty traffic is not diluted by idle minutes.
* **The baseline is a median**, per metric, over its active minutes. A few bad minutes earlier in those 3 hours therefore cannot redefine normal.
* **Latency "now" is a peak**: the worst per-minute p95 among the last 3 busy minutes, counting only minutes with at least 3 requests. An averaged p95 over the window would hide the first bad minutes, and a single stray slow request is ignored.
* **Quiet** means the overall error rate, `(throttles + client errors + server errors) / attempts`, is below 5%.
* With fewer than 5 attempts in the window the report carries the caveat "Very little traffic in the window; conclusions are low confidence".

## 4. The scenarios and their rules

Rules run in this order. Each one may produce a *candidate* diagnosis with a confidence; the candidate with the highest confidence wins. On a tie, the earlier rule wins.

| # | Scenario | Class | Candidate when | Confidence |
|---|---|---|---|---|
| 1 | Guardrail blocking legitimate traffic | `GUARDRAIL_FP` | block rate is at least 15% with at least 10 checks, **and** the baseline block rate is under 2% or the current rate is at least 3x the baseline | 0.9 if quiet, else 0.6 |
| 2 | Capacity or availability (5xx) | `CAPACITY_5XX` | at least 5 server errors, at least 5% of attempts, **and** server errors are at least as many as throttles | 0.85 with no throttles, else 0.7 |
| 3a | Request-rate throttling | `RPM_THROTTLE` | throttling (below) attributed to the request limit | 0.9 / 0.85 / 0.6 / 0.4 |
| 3b | Token-rate throttling | `TPM_THROTTLE` | throttling (below) attributed to the token limit | 0.9 / 0.85 / 0.6 / 0.4 |
| 4 | Cold starts | `COLD_START` | a cold-start signal of at least 3, quiet errors, **and** p95 at least 2x the baseline | 0.85 |
| 5 | Latency regression without errors | `LATENCY_REGRESSION` | quiet, p95 at least 2x the baseline **and** at least 500 ms higher, and no cold-start candidate | 0.7 if replies are at least 1.5x longer than usual, else 0.55 |
| - | Anomaly with no matching pattern | `UNKNOWN` | no candidate, but error rate is at least 5% with at least 5 errors | 0.3 |
| - | No anomaly | `HEALTHY` | none of the above | 0.9 |

### Throttling (rule 3)

Throttling is a candidate when there are at least 5 throttled calls, they are at least 5% of attempts, **and** throttles outnumber server errors. The hard part is deciding *which limit* was hit, because the fix differs. The advisor tries three methods in order and uses the first that gives an answer:

1. **Reported attribution (confidence 0.9).** If the metric source labels throttles by limit (the adapter keys `throttles_rpm` and `throttles_tpm`, for example from the "Too many requests" and "Too many tokens" messages), and the labelled ones are at least half of all throttles: token-rate if they are at least 2x the request-rate ones, request-rate if the reverse. Similar numbers add the caveat "both limits may be involved" and fall through to the next method.
2. **Quota utilisation (confidence 0.85).** With the model's quotas matched: request utilisation is attempts per minute divided by the requests-per-minute quota, token utilisation is the window's peak `EstimatedTPMQuotaUsage` divided by the tokens-per-minute quota. Token-rate if token utilisation is at least 80% and not below request utilisation; request-rate if request utilisation is at least 80%.
3. **Traffic shape against the baseline (confidence 0.6, then 0.4).** Used when quotas cannot be matched, and it says so in a caveat. Token-rate if tokens per request grew at least 1.5x and at least as much as the request rate; request-rate if the request rate grew at least 1.5x. If neither grew clearly, the answer is a low-confidence 0.4 guess leaning on the larger growth.

Native Bedrock metrics do not label throttles by limit, so with plain `AWS/Bedrock` metrics the answer comes from method 2 or 3.

### Cold starts

Bedrock publishes no cold-start metric. The rule only runs when your application reports one (adapter key `cold_starts`). Without it, slow first calls show up only as a latency regression (rule 5), with lower confidence.

### Capacity versus throttling

Both are error classes, so they are separated by *which dominates*: server errors at least equal to throttles favours capacity; throttles above server errors favours throttling. This is deliberate: a quota increase does not fix a capacity problem, and a regional profile does not fix a token budget.

## 5. Recency check

The 5-minute window can still contain a failure that already stopped. If throttling (or capacity errors) is present in the window but nearly absent from the last 2 minutes (fewer than 2.5 events), while the last 2 minutes show the other kind (at least 5 events), the advisor diagnoses the last 2 minutes instead and adds a caveat saying the earlier failure has stopped. A failure that is still going, two that are both active, and quiet recent minutes do not trigger it.

## 6. What every diagnosis carries

* **Evidence:** requests per minute, error rate, throttles, server errors, latency p95, tokens per request, and (when available) guardrail block rate and cold starts, each next to its baseline.
* **Ruled out:** for example "Not a capacity problem: server errors are only 12", "Not a guardrail issue: block rate is 3.2%", "Not a quota issue: throttling is absent".
* **Candidates:** every rule that produced a candidate, with its reason, so you can see the runner-up.
* **Caveats:** low traffic, unmatched quotas, similar request and token throttles, a stopped earlier failure.
* **Why the obvious fix fails** and ranked **suggested actions** (advisory, with placeholders): request-rate throttling (cross-Region profile, quota increase, adaptive retry, smooth traffic), token-rate throttling (cap output, cross-Region profile, quota increase, prompt caching), capacity (cross-Region profile, fallback model, adaptive retry), cold starts (pre-warm), latency (shorten output, stream, cross-Region profile), guardrail (review and tune), unknown (gather more evidence).

## 7. Incident lifecycle

1. An alarm goes to `ALARM`: the handler diagnoses and **opens one incident per model, account and Region**. Repeat alarms for the same model join it instead of opening another, and the incident email is sent once.
2. A further alarm joins the open incident and the diagnosis is run again. If the class changed (and is not `HEALTHY`), an **update email** is sent.
3. Each alarm that returns to `OK` is removed from the incident. When the **last** one clears, the advisor diagnoses once more, closes the incident, and sends a **recovery email** with the duration.
4. If an alarm fired but the diagnosis is `HEALTHY`, the email says "Alarm raised, but the latest window looks normal" and offers a plan for gathering evidence. It does not claim an incident.

Recovery emails state that the advisor cannot tell whether recovery came from your change or from demand easing.

## 8. Quota matching

The advisor finds the model's per-minute limits in Service Quotas by name: it reduces the model or profile id to identifying tokens (dropping vendor, version and date parts), keeps the quotas whose names contain "requests per minute" or "tokens per minute" and all those tokens, and prefers the one that matches the profile type (global, cross-Region or in-Region). Application inference profiles do not map to a named quota, so for them the match usually fails and method 3 is used, with a caveat. Quotas declared in an adapter (`quotas`) take priority.

## 9. What the advisor does not do

* It does not see prompts or responses, and it does not change anything in your account. It reads metrics and sends email.
* It cannot tell two workloads on the same model apart without separate inference profiles.
* It does not predict failures; it explains the ones the alarms catch.
* It does not detect quality problems (wrong answers), cost anomalies, or failures that raise no metric.
* Very low traffic yields low-confidence results, and a model with no datapoints for about two weeks drops off the watch list.

## 10. Tuning

* Alarm sensitivity: `throttle_threshold`, `server_error_threshold`, `guardrail_block_pct`, `latency_alarm`, and the workload tier tag ([DEPLOYMENT.md](../DEPLOYMENT.md#workloads-tags-and-auto-discovery)).
* Classifier thresholds live in `Thresholds` in `src/tal_advisor/classifier.py`:

| Threshold | Default | Meaning |
|---|---|---|
| `min_errors` | 5 | ignore an error class below this many events in the window |
| `throttle_rate` | 0.05 | share of attempts throttled to call it throttling |
| `server_error_rate` | 0.05 | share of attempts with 5xx to call it capacity |
| `quota_util` | 0.80 | quota utilisation at which a quota is the likely limiter |
| `growth` | 1.5 | "grew" means current is at least this multiple of the baseline |
| `latency_factor` | 2.0 | p95 multiple of the baseline that counts as a regression |
| `latency_min_delta_ms` | 500 | minimum absolute p95 increase for a latency regression |
| `cold_start_min` | 3 | cold starts needed to consider the cold-start class |
| `block_rate` | 0.15 | guardrail block share that counts as high |
| `block_growth` | 3.0 | block-rate multiple of the baseline that counts as new |
| `guardrail_min_checks` | 10 | checks needed before a block rate is trusted |
| `quiet_error_rate` | 0.05 | "no errors" ceiling for latency, cold-start and guardrail classes |

## 11. Worked example

Throttle alarm fires. The current 5 minutes show 126 throttled calls out of 126 attempts, none of them server errors; tokens per request are 5x the baseline while the request rate is about the same. No quota could be matched. Rule 2 does not apply (no 5xx). Rule 3 applies (126 is at least 5, 100% is at least 5%, and 126 exceeds 0 server errors). Method 1 is unavailable (no labelled throttles), method 2 is unavailable (no quota), so method 3 runs: tokens per request grew 5.0x, at least 1.5x and above the 1.0x request-rate growth, so the result is `TPM_THROTTLE` at confidence 0.6, with the caveat that quotas could not be matched. Ruled out: capacity (5xx absent) and guardrail (no signal configured). The report leads with "retrying makes this worse" and recommends capping output tokens first.
