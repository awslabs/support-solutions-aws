# Cost: how it was measured, how to read it, how it is controlled

This page explains where the Multi-Account Quota Agent numbers come from and what keeps them from running away. The
figures in tables are labelled the same way everywhere in this solution:

- **Measured**: read from CloudWatch or Lambda logs on a deployed stack.
- **Modelled**: arithmetic on list prices, or on measured values extended beyond what was measured.
- **Assumed**: an input nobody checked.

Nothing here is a bill. Free tiers, discounts, the support plan percentage and tax are not modelled (the fixed
table shows the free-tier effect in a separate column). Prices are US list prices for us-east-1 read on
2026-10-09; `scripts/pricing.json` records the source URL and the date read of every line. The one fixed-cost
table, the monthly projections and the list of what is free are in [COST_ESTIMATE.md](COST_ESTIMATE.md).

## The two costs

1. **Fixed**: what the stack costs with nobody asking questions: the customer managed keys, alarms, the dashboard,
   the web ACL and its rules, the custom metrics, the scheduled fleet scan's CloudWatch reads and Lambda time (every 3 hours
   by default), a few small storage, request and log items, and a ceiling for the scan's summarizing model calls and their
   Guardrail text units, which applies only when a scan finds a new quota near its limit. **29.02 USD a month at list price**
   (21.68 USD on a clean account with free tiers). 15.90 USD of it is counted from the synthesized template; 13.12 USD is
   modelled from assumptions (the fleet scan's CloudWatch reads are 2.88 USD of that, its summarizing model calls up to 4.68 USD
   and the custom metrics 4.20 USD). The total is not typed anywhere: it is the sum of the `fixed` lines of
   `scripts/pricing.json`, and `python scripts/measure_cost.py --print-fixed` prints it.
2. **Per question**: model tokens, plus a small amount of Lambda, Guardrail and request charges. Measured on the default
   build with prompt caching on and warm: 0.0193 USD of Bedrock for a simple question on Claude Sonnet 4.6, 0.0194 USD with
   Lambda, 0.0232 USD with the Guardrail (measured) and the modelled request charges. The first question after the prompt
   cache expired costs about 0.0463 USD for an average question (modelled); the one such question that was measured, a light
   one, cost 0.0391 USD. The high case with a cold cache and long answers is 0.0836 USD. The model
   is 80 percent of the total at 1,000 questions a day.

**Which model, and how many accounts.** The per-question figures below were measured on 2026-10-15 with Claude Sonnet 4.6 on
the global inference profile `global.anthropic.claude-sonnet-4-6`, the default `ModelId` of version 1.1.0, on a stack deployed
on 2026-10-14 in us-west-2 whose questions selected the hub account only; the agent code changed after that deployment
only in comments, the version string, a printed command, a greeting and one sentence of a tool description, and the system prompt
did not change. The same tokens on the
US profile cost 0.0212 USD of Bedrock (Modelled). The cost per answer for other models is in [COST_ESTIMATE.md](COST_ESTIMATE.md)
section 9 and [MODELS.md](MODELS.md). The model does not grow with the number of accounts; the scan does, and section 10 of the
estimate states what is paid today and what would be paid if every scan completed for a fleet of 1,000 accounts.

## How per-question cost was measured

The method is the one `scripts/measure_cost.py` automates:

1. Ask a known number of questions on an otherwise idle stack, so the Bedrock series for the model id holds
   only those calls.
2. Read `InputTokenCount`, `OutputTokenCount`, `Invocations` (and the cache counters) from the `AWS/Bedrock`
   namespace, dimension `ModelId`, per minute. A quiet window is attributed exactly; the totals are exact
   even when the split between questions in one minute is not.
3. Read the Lambda `REPORT` lines of the agent function for the same window: duration, billed duration,
   memory and, on a cold start, init duration.
4. Price the tokens with the list rates and the Lambda GB-seconds with the Lambda rate.

```text
bedrock   = (input x P_in + output x P_out + cache_read x P_cr + cache_write x P_cw) / 1,000,000
lambda    = billed_seconds x memory_GB x 0.0000166667 + requests x 0.0000002
guardrail = sum over policies of text_units / 1,000 x rate        (0.15 content filters, 0.10 sensitive information)
requests  = API Gateway 3.50 + WAF 0.60 + X-Ray 5.00 (beyond 100,000 traces) per million, log ingestion 0.50 per GB,
            DynamoDB writes 0.625 per million write units (three per audit record: the table has two indexes)
per_answer = (bedrock + lambda + guardrail + requests) / answers
monthly   = fixed + per_answer x answers_per_day x 30
```

With the measured profile of the default build (3,218 input, 12,035 cache read, 0 cache write and 403 output tokens per
question, 1.8 model calls) on the global inference profile:

```text
bedrock   = (3,218 x 3.00 + 12,035 x 0.30 + 0 x 3.75 + 403 x 15.00) / 1,000,000 = 0.0193
lambda    = 6.32 GB-seconds x 0.0000166667 + 0.0000002 = 0.000106
guardrail = 0.0038 (measured: 76 text units through each of two policies for 5 questions)
requests  = about 0.00003 (modelled: 2 API requests, 2 traces, a few KB of logs, about 12 write units)
per_answer = 0.0232 USD, so 6.97 USD a month at 10 answers a day and 697.31 USD at 1,000 (plus the fixed cost)
cold cache = the first question after 5 quiet minutes writes the 6,686-token prompt prefix at 3.75 instead of reading it at 0.30:
             (3,218 x 3.00 + 5,349 x 0.30 + 6,686 x 3.75 + 403 x 15.00) / 1,000,000 + the same extras = 0.0463 USD
high case  = (15,253 x 3.75 + 1,500 x 15.00) / 1,000,000 + the same extras = 0.0836 USD (cold cache, long answer)
```

### Guardrail text units

One text unit is up to 1,000 characters of text a policy evaluates; a shorter text still costs one unit. Content filters cost
0.15 USD and sensitive-information filters 0.10 USD per 1,000 units, so one unit through both policies costs 0.00025 USD. The
chat agent and the fleet scan both pass the guardrail to Bedrock. The five questions of the measurement evaluated 76 units
through each policy, 0.0038 USD a question (Measured, `scripts/measure_cost.py --guardrail`, which reads `TextUnitCount` per
policy). The `GuardrailChecks-*` entries that newer price list publications carry next to the per-policy entries were not
matched to this guardrail, so check the Guardrail line of your first bill. The scan's summarizing call is priced at a prompt of
about 32,000 characters, a ceiling because the prompt lists at most 25 findings, so a call is about 33
units per policy (0.008 USD); at the daily cap of four calls that is up to 0.99 USD a month, included in the fixed table as a
ceiling.

### The scheduled fleet scan

The scan (`FleetScanSchedule`, every 3 hours by default, 240 runs a month) is the one part of the fixed cost that depends on
how much you monitor. It detects quotas near their limits and refreshes the cached Service Quotas lists, which stay fresh for
4 hours (`QUOTA_LIST_TTL_SECONDS`, default 14,400), so each scan renews them before they expire:

```text
lambda      = runs x seconds x 1.0 GB x 0.0000166667            (assumed 60 s at 1,024 MB: 0.24 USD; one invoke for one account and one Region was recorded at 19 s)
service quotas = ListServiceQuotas per service and Region        (no charge)
cloudwatch  = runs x usage-metric queries per scan / 1,000 x 0.01 (assumed 1,200: 2.88 USD, no free tier)
model       = min(new findings, FleetScanModelMaxPerDay) x 30 x (8,000 x P_in + 1,000 x P_out) / 1,000,000
              (4 calls a day; the scan uses ModelId unless ProactiveModelId is set, so on the default, Sonnet 4.6 global:
              up to 4.68 USD; on Haiku 4.5 with the US profile up to 1.72 USD; the 8,000 and 1,000 tokens are a ceiling,
              because the prompt lists at most 25 findings and the answer of the default model is limited to 600 tokens)
guardrail   = model calls x about 33 text units x 2 policies     (up to 0.99 USD)
```

Claude Haiku 4.5 is the cheaper scan model priced here. Its model card gives an end of life no sooner than 2026-10-16
(read on 2026-10-16); read the lifecycle block of the card before you choose it ([MODELS.md](MODELS.md#lifecycle-and-end-of-life)).

The CloudWatch line is billed per metric requested by `GetMetricData`, one query for each quota that publishes a usage metric,
batched 500 to a call. It grows with the schedule frequency, the number of registered accounts and the number of Regions
(about 3.12 USD a month for each extra account and Region at the 3-hour default). The number of such quotas among the 23
default services was read in two single scans on 2026-10-13: 421 queries for the hub account in one Region (one service lost to
a Service Quotas rate limit) and 2,949 for two account-Region targets, about 1,475 each on average. The 1,200 a scan of the
estimate stays an assumed figure between the two. The scan's audit record `fleet.scan_completed` reports `metric_queries` and
`quotas_inspected`, and your first bill shows the `GetMetricData` line. The schedule scales both lines: `rate(1 hour)` triples
them (8.64 USD of reads, 9.36 USD with Lambda time), `rate(6 hours)` halves them (1.44 USD of reads, 1.56 USD with Lambda
time); the table is in
[COST_ESTIMATE.md](COST_ESTIMATE.md) section 5. A schedule longer than the 4 hour cache lifetime leaves the cached lists
cold for part of each cycle.

### What was measured (default build, 2026-10-15)

| Item | Value | Kind |
|---|---|---|
| Window and load | 2026-10-15, 08:11 to 08:13 UTC, 5 demo questions in one session (the four prompts of [DEMO.md](DEMO.md) and one question about SQS quotas, hub account only), 9 model calls (1.8 per question), prompt caching on and warm, warm Lambda | measured |
| Tokens per question | 3,218 input (not cached), 12,035 cache read, 0 cache write, 403 output | measured |
| Bedrock per question, Sonnet 4.6, global inference profile | 0.0193 USD (3.00 input, 15.00 output, 0.30 cache read and 3.75 cache write USD per million tokens) | measured tokens x list price |
| Same tokens on the US inference profile | 0.0212 USD | modelled (tokens measured on the global profile, priced at the US profile rates; the cost on the US profile was not measured) |
| Lambda per question | 0.000106 USD (31.6 billed GB-seconds for 5 questions); 0.11 USD per 1,000 questions | measured |
| Measured per question, Bedrock plus Lambda | 0.0194 USD | measured |
| Guardrail per question | 0.0038 USD | measured |
| Modelled addition | requests about 0.00003 USD: 0.0232 USD all in | modelled |
| Cold prompt cache, average question | the first question after 5 quiet minutes writes the 6,686-token prompt prefix to the cache instead of reading it: 0.0463 USD all in | modelled |
| First question after more than 5 quiet minutes, measured once | 2026-10-15, 08:09 to 08:11 UTC, one light question: 1,206 input, 414 output, 6,686 cache write and 6,686 cache read tokens over 2 model calls, with a cold Lambda start: 0.0391 USD all in (0.0369 Bedrock, 0.0002 Lambda, 0.0020 Guardrail) | measured |
| High case | cold prompt cache (every input-side token at the cache-write price) and a 1,500-token answer: 0.0836 USD all in | modelled |

The five questions are simple demo prompts asked within a minute, so read 0.0193 USD as a floor for ordinary use. Every extra
1,000 tokens of average tool result adds about 0.003 USD per question when it is sent uncached, and the prompt cache expires
after five minutes without use. The cached prompt prefix (the system prompt and the tool descriptions) is 6,686 tokens. The
measured cold question carried fewer tokens than the average of the five (1,206 input and 414 output tokens against 3,218 and
403), which is why its 0.0391 USD is below the Modelled 0.0463 USD for an average question; the Modelled arithmetic applied to
its own tokens gives the 0.0369 USD of Bedrock that was measured for it.

### What was not measured

The `GuardrailChecks-*` price entries, the fleet scan's Lambda duration beyond one recorded invoke of 19 seconds for one account and one Region (the 60 seconds a scan stay assumed) and its usage-metric query count over a day of scans (two single scans recorded 421 and 2,949 queries; the 1,200 a scan stays assumed), the CloudWatch reads and cache-item writes of a scan over many accounts, the storage of workload snapshots and the organization import (all assumed, [COST_ESTIMATE.md](COST_ESTIMATE.md) section 10), automatic analyses
triggered by warning events, Haiku 4.5 behaviour and quality, the cost of a cold prompt cache for an average question (modelled from the
measured size of the prefix; one light cold question was measured), the saving from prompt caching (the no-cache figure of 0.0518 USD an answer is a counterfactual on the measured tokens), the number
of custom metrics the agent emits, and realistic questions beyond five simple demo prompts. Measure again on your own questions
after you deploy:

```bash
python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions <n> --guardrail
```

## What controls the cost

| Control | What it does | Where |
|---|---|---|
| Per-user daily caps | `USER_DAILY_MAX_REQUESTS` (default 300) and `USER_DAILY_MAX_TOKENS` (default 1,500,000); over the cap the API returns HTTP 429 `daily_limit` before any model call. Approvers are not exempt. | state table, `src/limits.py` |
| Bounded history | The agent is rebuilt per request from the server-side session, capped at `SESSION_MAX_MESSAGES` (default 20), tool results truncated to 2,000 characters, 300 KB per session. Cost per question no longer grows with the lifetime of a warm container. | `src/session/` |
| Prompt caching | `ENABLE_PROMPT_CACHE=true`. Measured on the default build: 12,035 of the 15,253 input-side tokens of an answer (79 percent) were cache reads, priced at 0.1 times the input rate; cache writes cost 1.25 times. Modelled: the same tokens without caching would cost 0.0518 USD of Bedrock an answer against 0.0193 USD with it, a saving of 63 percent. | agent |
| Fleet scan instead of per-event analysis | A scheduled scan makes one summarizing model call per scan, at most `FLEET_SCAN_MODEL_MAX_PER_DAY` (default 4) a day, however many quotas are near their limit. `FleetScanSchedule` (every 3 hours by default) sets the frequency of its CloudWatch reads, the largest single assumed fixed line, and keeps the cached quota lists warm. | `src/fleet/` |
| De-duplication of event analyses | One analysis per account, Region, service and quota per `PROACTIVE_COOLDOWN_SECONDS` (default 24 hours), re-run only on escalation from warning to error, at most `PROACTIVE_DAILY_MAX` (default 50) a day. Optional `PROACTIVE_MODEL_ID` selects a cheaper model. | `src/dedupe.py` |
| Concurrency ceiling | `AgentReservedConcurrency` (default 10) limits parallel invocations. | stack parameter |
| Spend alarm | An alarm on hourly Bedrock spend, computed from the input, output, cache-read and cache-write token counters of `ModelId` in `AWS/Bedrock`, notifies the alert topic above `BedrockHourlyUsdThreshold` (default 10 USD). It prices the model with `InputUsdPerMillion` and `OutputUsdPerMillion`. At 0 the default model uses its built-in list price and any other model has no term in the alarm (the console shows "price not set"). The scan model is counted only when it is the same as `ModelId`: it makes at most four calls a day and cannot move an hourly threshold. | stack |
| Budget | An AWS Budgets monthly cost budget `MonthlyBudgetUsd` (default 150 USD) with 50, 80 and 100 percent notifications when `AlertEmail` is set. | stack |
| WAF and API throttling | A per-IP rate rule and API stage throttling. | stack |
| No per-method API metrics | The stage publishes the free API-level metrics only. Per-method detailed metrics (`metricsEnabled`) would add 5 billed series for each of the 57 methods (285 series), 85.50 USD a month once every method had been called, and no alarm or widget uses them. | stack |
| API and duration alarms | 5XX responses and p99 latency or duration above 25 seconds alarm before callers reach API Gateway's 29 second limit, after which the function keeps running and spending. | stack |

The ceiling for a runaway caller is one user's daily cap, multiplied by the number of users you allow to
sign in. The token cap counts every token of a turn, cached ones included: at the measured 15,656 tokens a question the default
1,500,000-token cap is reached after about 96 questions, roughly 1.9 USD of list-price Bedrock spend per user per day; in the
high case (cold cache, 1,500-token answers, 16,753 tokens a question) after about 90 questions and 7.2 USD. The 300-request
cap binds only for very small questions. The default token cap suits a demo and normal daily use: raise
`USER_DAILY_MAX_TOKENS` deliberately when your users ask more than about eighty questions a day. The alarm and
the budget notify; they do not stop anything. Set the hourly threshold from your own expected volume.

## How to read a figure honestly

- Quote the per-answer figure with its measurement: 5 simple questions, 9 model calls, prompt caching on and warm, asked within a
  minute on 2026-10-15 on a stack deployed on 2026-10-14, the cold-cache figure and the high case beside it.
- Quote the dollars as "tokens times list price", and the fixed cost as "a model of the stack, not a bill".
- Quote the fixed cost with its split: 15.90 USD counted from the template, 13.12 USD assumed (of which 2.88 USD is the
  scan's CloudWatch reads at the 3-hour default), and say that free tiers take it to 21.68 USD on a clean account.
- Quote a monthly total together with its question volume. At 10 questions a day the fixed cost dominates; at
  1,000 a day the model does.
- Offer a measurement window with the customer's own questions instead of a forecast.
- Do not quote a cost for features that were not measured (scheduled analyses, Haiku, the cold cache of an average question)
  without saying "modelled".
- When the stack changes, recount: the Jest test `the fixed cost model in scripts/pricing.json describes this template` fails
  when the template and the price table disagree, and a test in `scripts/tests` fails when these documents quote a total
  that is not the sum of the data file.
