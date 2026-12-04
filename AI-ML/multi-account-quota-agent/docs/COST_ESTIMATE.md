# Cost Estimate

> **Sample content, not for production use without additional security testing.** Provided as is, with no warranty of workmanship or fitness for purpose, and no claim of compliance with any regulation or standard.

The figures are estimates at list prices, not a bill.

What Multi-Account Quota Agent costs to run in your account, with every figure labelled:

- **Measured**: read from CloudWatch or Lambda logs on a deployed stack.
- **Modelled**: arithmetic on list prices, or a measured value extended past what was measured.
- **Assumed**: an input nobody checked.

None of this is a bill. Free tiers (except where a column says so), discounts, the support plan percentage and tax are not
modelled. Prices are US list prices for us-east-1 read on 2026-10-09; every line of the fixed table has its price list URL and
read date in `scripts/pricing.json`. Re-read them before quoting a figure outside your team. [docs/COST.md](COST.md)
explains the method, the formulas and the cost controls; `scripts/measure_cost.py` reproduces the measurement on your own stack
and `python scripts/measure_cost.py --print-fixed` prints the fixed table from the same data file.

**Models.** The per-answer figures of sections 1, 3 and 4 are the measurement of 2026-10-15 on the default build (version 1.1.0):
`ModelId` at its default, the global profile `global.anthropic.claude-sonnet-4-6`, and `ProactiveModelId` empty, which means that
the fleet scan summary uses `ModelId` too; the fixed table of section 2 and the scan section 5 price the scan on that default. The
conditions of the measurement are in section 3. The first question after a quiet period was also measured once, and that one
measurement is the cross-check of the Modelled cold figure (section 3). Section 10 covers many accounts, organizations and workloads.

## 1. The answer in one line

**About 29 USD a month fixed at list price (22 USD on a clean account with free tiers), plus about 0.023 USD for every answer.**
The fixed part is 15.90 USD counted from the template and 13.12 USD modelled from assumptions: mostly the fleet scan, whose
CloudWatch reads cost 2.88 USD at the default schedule of every 3 hours (change it with `FleetScanSchedule`) and whose summarizing
model calls cost up to 4.68 USD, a ceiling that applies only when a scan finds new quotas near their limit. The answer cost is
measured on the default build (Claude Sonnet 4.6, global profile, warm prompt cache, 2026-10-15, on a stack deployed on 2026-10-14): 0.0193 USD of Bedrock, 0.0194 USD with Lambda, 0.0232 USD with the Guardrail (measured) and
the request charges (modelled). The first question after the prompt cache expired costs more: about 0.046 USD for an average
question (Modelled) and 0.039 USD for the one light question that was measured (section 3). At 10 answers a day the stack costs
about 36 USD a month; at 1,000 a day about 726 USD, 80 percent of it model tokens. The high case, a cold prompt cache with
1,500-token answers, is about 0.084 USD an answer and 2,538 USD a month at 1,000 a day.

## 2. Fixed monthly cost (counted from the template, priced at list)

The table is built from a real `cdk synth` of this tree with the default parameter values and organization onboarding off
(version 1.1.0). A Jest test compares the resource counts below with the synthesized stack, so the table cannot drift
from the code unnoticed.
"Template" means the quantity is counted in the template; "assumed" means the quantity is an input nobody measured. The last
column is what the free tier of a clean account removes (it is not part of the 29.02 total).

| Item | Quantity | Unit price (USD) | Monthly USD | Kind | Free-tier note |
|---|---|---|---|---|---|
| KMS customer managed keys (logs, alerts, audit archive) | 3 keys | 1.00 per key | 3.00 | template | none; yearly rotation adds 1.00 per key after the first rotation and again after the second, so 6.00 from year 2 and 9.00 from year 3 |
| CloudWatch standard alarms: 16 alarms, 19 alarm metrics (15 single-metric alarms and the spend alarm, a metric-math alarm that lists 4 metrics; two of the alarms exist only while organizations are enabled and are counted anyway) | 19 alarm metrics | 0.10 per alarm metric | 1.90 | template | first 10 alarm metrics free: -1.00 |
| CloudWatch custom dashboard (under 50 metrics) | 1 dashboard | 3.00 per dashboard | 3.00 | template | first 3 dashboards free: -3.00 |
| WAF regional web ACL | 1 web ACL | 5.00 per ACL | 5.00 | template | none |
| WAF rules (CommonRuleSet, KnownBadInputsRuleSet, RateLimit) | 3 rules | 1.00 per rule | 3.00 | template | none; about 902 web ACL capacity units (WCU), inside the 1,500 WCU the request price covers |
| AWS Budgets monthly cost budget (needs `AlertEmail`) | 1 budget | 0.00 | 0.00 | template | budgets without actions are free |
| API Gateway detailed per-method metrics | 0 series | 0.30 per series | 0.00 | template | switched off; with every method switched on it would be 285 series, 85.50 |
| Custom metrics emitted as CloudWatch Embedded Metric Format (EMF) lines by the agent and the scanner (namespace `QuotaMonitor/Agent`) | 14 series | 0.30 per series | 4.20 | assumed | first 10 custom metrics free: -3.00; 6 of the series are written by every scan, with or without users; each registered organization adds 4 more while organizations are enabled |
| Fleet scan, CloudWatch `GetMetricData`, every 3 hours, 1 account and 1 Region | 288,000 metrics requested | 0.01 per 1,000 | 2.88 | assumed | none; scales with schedule, accounts and Regions |
| Fleet scan, Lambda time, 1,024 MB | 14,400 GB-seconds | 0.0000166667 per GB-second | 0.24 | assumed | 400,000 GB-seconds free: -0.24 |
| Fleet scan, summarizing model calls, ceiling (default model, 4 calls a day) | 120 calls | 0.039 per call | 4.68 | assumed | none; zero when no scan finds a new quota at or above 80 percent |
| Fleet scan, Guardrail text units, ceiling | 7,920 text units | 0.000125 per unit | 0.99 | assumed | none; same condition as the model calls |
| DynamoDB storage and point-in-time recovery (2 on-demand tables, both with point-in-time recovery, about 0.1 GB) | 0.1 GB-month | 0.45 per GB-month | 0.045 | assumed | 25 GB of storage free: -0.025 |
| S3 storage and requests (3 buckets, about 0.1 GB, 1,000 PUTs) | 1 lump | 0.01 | 0.01 | assumed | none |
| KMS requests | 10,000 requests | 0.03 per 10,000 | 0.03 | assumed | 20,000 requests free: -0.03 |
| CloudWatch Logs ingestion and storage (6 log groups, 30 days) | 0.1 GB | 0.50 per GB | 0.05 | assumed | 5 GB free: -0.05 |
| Cognito, SNS, SQS (2 dead-letter queues), SSM standard parameter, EventBridge schedule, CloudFront, X-Ray, reserved concurrency | n/a | 0.00 | 0.00 | template | all inside their free tiers or free of charge, see section 6 |
| **Total at list price, no free tier** | | | **29.02** | | |
| **Total with the free tiers of a clean account** | | | **21.68** | | |

The rows add to 29.025 USD, shown as 29.02. The totals that follow start from the shown 29.02, so a total can differ by a cent from one computed with 29.025.

How sure each part is: **15.90 USD** (KMS, alarms, dashboard, WAF) is counted from the template and cannot be wrong unless a
price changes. **13.12 USD** rests on assumptions you can replace: 2.88 USD is 240 scans a month (every 3 hours) times 1,200
usage-metric queries a scan (23 default services in the hub account and one Region; single scans on 2026-10-13 recorded 421
queries for the hub account in one Region, with one service lost to a Service Quotas rate limit, and 2,949 for two account-Region
targets, about 1,475 each on average, so 1,200 stays an assumed figure between the two), 4.20 USD is the custom metric count, and
the two ceiling lines (5.67 USD) are caps that apply only when scans find new quotas near their limits. The scan's CloudWatch
reads are still the largest single assumption that does not depend on use: each 100 queries per scan more or less moves the
total by 0.24 USD, an extra account or Region adds about 3.12 USD (reads plus Lambda time), `FleetScanSchedule=rate(6 hours)`
would cut the 2.88 USD to 1.44 USD and `rate(1 hour)` would raise it to 8.64 USD (section 5). Read the scanner's
`fleet.scan_completed` audit records (`metric_queries` and `quotas_inspected`) and the `GetMetricData` line of your first bill to
replace the assumption.

## 3. Cost of one answer (measured on the default build, list prices)

Measured on 2026-10-15 between 08:11 and 08:13 UTC on a stack deployed on 2026-10-14 in us-west-2 (version 1.1.0):
5 demo questions in one session, 9 model calls (1.8 per question), prompt caching on and warm, Claude Sonnet 4.6 on the global
inference profile (the default `ModelId`), a warm Lambda (no cold start). The questions selected the hub account only: the four
prompts of [DEMO.md](DEMO.md) (the increase request with a sentence of confirmation added) and one question about the SQS quotas
closest to their limits. The agent code changed after that deployment only in comments, the version string, a printed command, a greeting
and one sentence of a tool description; the system prompt did not change. `scripts/measure_cost.py` read the `AWS/Bedrock` token
counters, the agent's Lambda REPORT lines and the Guardrail text units. The questions were asked within a minute and are simple demo
prompts, so read the figures as a floor for ordinary use: a question that calls several tools with long results costs more.

| Item | Value | Kind |
|---|---|---|
| Model calls per question | 1.8 (9 for the 5 questions) | measured |
| Tokens per question | 3,218 input (not cached), 12,035 cache read, 0 cache write, 403 output | measured |
| Input-side tokens served from the prompt cache | 79 percent (12,035 of 15,253) | measured |
| Bedrock per question, Sonnet 4.6 global profile (3.00 input, 15.00 output, 0.30 cache read, 3.75 cache write USD per million tokens) | **0.0193 USD** (0.0097 input, 0.0060 output, 0.0036 cache read) | measured tokens x list price |
| Same tokens on the US profile (3.30, 16.50, 0.33, 4.125) | 0.0212 USD | modelled (tokens measured on the global profile, priced at the US profile rates; the cost on the US profile was not measured) |
| Same tokens without prompt caching (all 15,253 input-side tokens at 3.00) | 0.0518 USD | modelled |
| Lambda (31.6 billed GB-seconds for 5 questions at 1,024 MB) | 0.000106 USD, 0.11 USD per 1,000 questions | measured |
| **Measured, Bedrock plus Lambda** | **0.0194 USD** | measured |
| Guardrail text units (76 units of each of two policies for 5 questions) | 0.0038 USD | measured tokens x list price |
| API Gateway, WAF, X-Ray, log lines, DynamoDB writes | about 0.00003 USD | modelled |
| **All in, low case (warm prompt cache, the measurement plus the modelled parts)** | **0.0232 USD** | measured plus modelled |
| Cold prompt cache, average question: the first question after five quiet minutes writes the 6,686-token prompt prefix to the cache at 3.75 instead of reading it at 0.30 | 0.0463 USD all in | modelled |
| First question after more than five quiet minutes, one light question measured once (1,206 input, 414 output, 6,686 cache write and 6,686 cache read tokens over 2 model calls, with a cold Lambda start) | 0.0391 USD all in (0.0369 Bedrock, 0.0002 Lambda, 0.0020 Guardrail) | measured |
| High case: cold prompt cache (all 15,253 input-side tokens at the 3.75 cache-write price) and a 1,500-token answer | 0.0797 USD of Bedrock, **0.0836 USD all in** | modelled |
| Haiku 4.5, global profile, same tokens (1.00, 5.00, 0.10 and 1.25 USD per million) | about 0.0064 USD of Bedrock | modelled, untested |

The high case is a ceiling for one answer, not a typical one: it needs a prompt cache that serves nothing and an answer close to
the 1,536-token cap. Where a deployment falls between the low and the high case depends on how often the cache is warm and how
long the answers are; measure it with your own questions (section 8).

### A cold prompt cache

A prompt cache entry lives for five minutes. The measurement above ran in one session, so the cache was warm and wrote nothing.
The first question after five quiet minutes writes the whole prompt prefix again instead of reading it. The prefix of the
measured build is 6,686 tokens: the 9 model calls read 60,174 cache tokens in all, 9 x 6,686. With those tokens at the cache-write
price (3.75) in place of the cache-read price (0.30) a question costs 0.0231 USD more than a warm one, 0.0463 USD all in
(Modelled, for an average question). A deployment that is asked a few questions an hour pays closer to 0.0463 USD than to 0.0232 USD.

That figure was checked against one measured cold question. The first question on the same stack after more than five quiet minutes
(08:09 to 08:11 UTC) wrote 6,686 cache tokens on its first model call and read 6,686 on its second, so the prefix has the size that
the warm run read on every call. It cost 0.0391 USD all in (Measured). It was a light question, with 1,206 input and 414 output tokens
against 3,218 and 403 on average, so it cost less than the Modelled average; the same arithmetic applied to its own tokens gives the
0.0369 USD of Bedrock that was measured for it. One question is a cross-check, not a replacement for the average.

## 4. Monthly totals at 10, 50, 200 and 1,000 questions a day

Priced on the default (global) profile. Fixed 29.02 USD plus 30 days of answers. "Low" is the measurement of section 3 with the
modelled request charge (0.0232 USD an answer, warm prompt cache); "high" is a cold prompt cache with 1,500-token answers (0.0836
USD an answer). A real month falls between them.

| Questions per day | Fixed | Answers (low) | Total, low | Total, high | Model share (low) | Low, with free tiers |
|---|---|---|---|---|---|---|
| 10 | 29.02 | 6.97 | **35.99** | 54.11 | 16 percent | 28.65 |
| 50 | 29.02 | 34.87 | **63.89** | 154.47 | 45 percent | 56.55 |
| 200 | 29.02 | 139.46 | **168.48** | 530.81 | 69 percent | 161.14 |
| 1,000 | 29.02 | 697.31 | **726.33** | 2,537.98 | 80 percent | 718.99 |

Everything except Bedrock tokens costs about 147 USD a month at 1,000 questions a day (the fixed 29.02 plus about 118 USD of
Guardrail, Lambda and request charges), 20.3 percent of the low total.

Other choices, same tokens (modelled): the US profile costs about 10 percent more (0.0212 against 0.0193 USD of Bedrock; a chat
turn on the US profile on 2026-10-13 used the same token counts as on the global profile, cache writes and reads counted together,
but its cost was not measured); Haiku 4.5, untested, is about a third of the Sonnet cost at 1,000 questions a day (about 193 USD
of Bedrock instead of 579), with quality untested and with an end-of-life date to check (section 9.2). Prompt caching is already
in the figures: the same tokens without it would cost 0.0518 USD an answer of Bedrock, so caching removes 63 percent (modelled
on the measured tokens).
A 40-question session costs about 0.93 USD on Sonnet and 0.41 USD on Haiku 4.5 (all in, low case, warm cache, global profile;
modelled).

### One stack per account, or one hub

A stack per account repeats the fixed cost: about 29 USD each, 1,161 USD for 40 accounts before any model use (modelled). A hub
that assumes read-only roles in the other accounts (see [docs/MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)) pays the fixed cost
once; each added account adds the scan's CloudWatch reads and Lambda time (about 3.12 USD a month per account and Region at the
default schedule of every 3 hours, assumed) and its share of usage. The hub's cost with many accounts has not been measured.

## 5. The scheduled fleet scan

The scan runs every 3 hours by default (`FleetScanSchedule=rate(3 hours)`), 240 times a month, for the hub and every
registered account in every configured Region. It detects quotas near their limits and refreshes the cached quota lists, which
stay fresh for 4 hours, so each scan renews them before they expire.

| Part | How it is charged | Modelled monthly cost (1 account, 1 Region) |
|---|---|---|
| Lambda time | 1,024 MB, assumed 60 seconds a scan (one invoke for one account and one Region was recorded at 19 seconds): 14,400 GB-seconds at 0.0000166667 | 0.24 USD (free tier removes it) |
| Service Quotas | `ListServiceQuotas` for 23 default services, paginated; read APIs of Service Quotas have no charge | 0 |
| CloudWatch | `GetMetricData`, batched 500 queries per call, one query per quota that publishes a usage metric; 0.01 USD per 1,000 metrics requested, no free tier; assumed 1,200 a scan | 2.88 USD |
| Model | at most `FleetScanModelMaxPerDay` (4) calls a day, priced at a ceiling of 8,000 input and 1,000 output tokens each (section 9.3); the scan uses `ModelId` unless you set `ProactiveModelId`, so the table prices the default model, 0.039 USD a call | up to 4.68 USD (1.72 USD on Haiku 4.5 on the US profile, see section 9.3) |
| Guardrail | the same calls pass the guardrail: about 33 text units per policy a call | up to 0.99 USD |

The model and Guardrail lines are ceilings: a call happens only when a scan finds a quota at or above 80 percent that is not
inside its 24 hour cooldown, and the daily cap of four does not depend on the schedule. The first two lines run whether or not
anyone uses the console.

The schedule is the knob that moves the scan's cost. Same assumptions as above (1,200 queries and 60 seconds a scan, 1 account
and 1 Region, list price):

| `FleetScanSchedule` | Scans a month | `GetMetricData` | Lambda time | Together |
|---|---|---|---|---|
| `rate(1 hour)` | 720 | 8.64 USD | 0.72 USD | 9.36 USD |
| `rate(3 hours)` (default) | 240 | 2.88 USD | 0.24 USD | 3.12 USD |
| `rate(6 hours)` | 120 | 1.44 USD | 0.12 USD | 1.56 USD |

A schedule longer than 4 hours leaves the cached quota lists cold for part of each cycle, so interactive scans read live more
often; the 3-hour default keeps them warm. Changing the schedule changes the stack parameter only: redeploy with
`FleetScanSchedule=...`, then update the three scan lines of `scripts/pricing.json` (`fixed.schedule`).

## 6. What is free

At list price these cost nothing in this stack (no free tier needed unless noted):

- AWS Budgets: one cost budget without actions. API Gateway API-level and stage-level metrics (`Count`, `4XXError`, `5XXError`, `Latency`, `IntegrationLatency`), WAF metrics, Lambda reserved concurrency, an SSM standard parameter, an EventBridge scheduled rule on the default bus, the Service Quotas read APIs, S3 Object Lock and versioning (storage only), DynamoDB Streams reads by Lambda.
- Inside always-free or monthly free tiers, for a small deployment: Cognito Essentials (10,000 monthly active users, TOTP only, no SMS), SNS (1,000,000 requests, 1,000 e-mail notifications), SQS (1,000,000 requests, queues stay empty), CloudFront (no hourly fee, first 10 million requests and 1 TB transfer out), X-Ray (first 100,000 traces stored and 1,000,000 retrieved), Lambda (400,000 GB-seconds and 1,000,000 requests), DynamoDB (25 GB), KMS (20,000 requests), CloudWatch (10 alarm metrics, 3 dashboards of up to 50 metrics, 10 custom metrics, 5 GB of logs, 1,000,000 API requests but never `GetMetricData`).
- Budget notifications by e-mail and SNS e-mail delivery to the alert topic stay inside the SNS free tier.

Not free and not in the fixed table because they scale with use: API Gateway 3.50 USD per million requests, WAF 0.60 USD per
million requests, X-Ray 5.00 USD per million traces beyond the free tier, log ingestion 0.50 USD per GB, DynamoDB 0.625 USD per
million write units (three write units for each audit record because of the two indexes). They add about 0.00003 USD per answer.

## 7. Not in these numbers

Bedrock Guardrail charges beyond the per-policy text units read in the measurement window (the `GuardrailChecks-*` entries that
newer price list publications carry next to the per-policy entries were not matched to this guardrail), scheduled analyses as run
on a deployed stack, Cost Explorer lines (no bill was read), the number of usage-metric quotas the scan reads, support plan percentage, tax and discounts,
cross-Region data transfer, the S3 and CloudFront free tiers that apply only to new accounts, and the price difference between
inference profiles on an invoice. Model prices come from the AWS price list files; confirm them on the
[Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/) before you quote them.

## 8. Replacing a model with a measurement

1. Ask a representative sample of real questions on an otherwise idle stack.
2. Run `python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions <n> --guardrail`
   (add `--free-tier` for a clean account).
3. Compare its per-question figure with section 3 and its monthly projection with section 4.
4. Replace the assumed lines of section 2 in `scripts/pricing.json` (`fixed.items`): the scanner Duration, the
   `quotas_inspected` of a scan, the custom metric count. Re-read the price list and update the file if prices have changed;
   `measure_cost.py --print-fixed` and the tests recompute the total.

## 9. Choosing a model: token usage and cost by model class

Multi-Account Quota Agent has no price table of its own for models. The one built-in price is that of the default model id (two literals in the template, copied from `scripts/pricing.json`). This section prices the measured tokens for the default and for the other models that have a recorded price, and gives a formula for every other model. The dollar figures of the default model are measured tokens at list price; those of every other model are **Modelled**: measured tokens multiplied by that model's list prices.

### 9.1 Token profile of one answer (Measured)

Measured on 2026-10-15 between 08:11 and 08:13 UTC on a stack deployed on 2026-10-14 (conditions in section 3), on the global profile of Claude Sonnet 4.6, with prompt caching on (warm) and 5 simple demo questions (source: `scripts/pricing.json`, `measured.default_build`). Per answer: 3,218 input tokens (not cached), 12,035 cache-read tokens, 0 cache-write tokens and 403 output tokens, over 1.8 model calls: 15,656 tokens. Tokens do not depend on the routing of the profile. The five questions are simple prompts asked within a minute, so read the profile as a floor.

### 9.2 Cost per answer by model class

The table is produced by `python scripts/measure_cost.py --print-model-classes` from `scripts/pricing.json`; a test compares it with the data file. Prices are USD per million tokens. Cache reads cost 0.1 and cache writes 1.25 times the input price (the Claude ratios).

<!-- model-class-table:start -->
| Class | Profile | Input | Output | Cache read | Cache write | Bedrock USD per answer with caching | without caching | Label |
|---|---|---|---|---|---|---|---|---|
| sonnet | `us.anthropic.claude-sonnet-4-6` | 3.30 | 16.50 | 0.33 | 4.125 | 0.0212 | 0.0570 | tokens Measured on the global profile, price Modelled |
| sonnet | `global.anthropic.claude-sonnet-4-6` (the default) | 3.00 | 15.00 | 0.30 | 3.75 | 0.0193 | 0.0518 | Measured (tokens and cache of the default build, warm cache; list price) |
| haiku | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | 1.10 | 5.50 | 0.11 | 1.375 | 0.0071 | 0.0190 | Sonnet tokens reused, price Modelled, untested |
| haiku | `global.anthropic.claude-haiku-4-5-20251001-v1:0` | 1.00 | 5.00 | 0.10 | 1.25 | 0.0064 | 0.0173 | Sonnet tokens reused, price Modelled, untested |
| other | any other model id | Pin | Pout | 0.1 x Pin | 1.25 x Pin | (3,218 Pin + 12,035 x 0.1 Pin + 0 x 1.25 Pin + 403 Pout) / 1e6 | (15,253 Pin + 403 Pout) / 1e6 | Assumed (other tokenizers and models without caching differ) |
<!-- model-class-table:end -->

The default row is Measured: the tokens, the prompt-cache behaviour and the Lambda and Guardrail charges come from the stack of 2026-10-15, which ran the default model, and the prices are the list prices of the global profile. The other rows reuse those tokens at their own prices (Modelled): the US profile row reuses the tokens of the default profile (a chat turn on the US profile used the same token counts, but its cost was not measured), and the Haiku rows reuse the tokens measured on Sonnet; a different model answers with different tokens, so the Haiku figures are Modelled, untested figures. Lambda, the Guardrail and the requests add about 0.0039 USD an answer on top of the Bedrock figure, which makes 0.0232 USD all in for the default (section 3). The model card of Claude Haiku 4.5 gives an end of life no sooner than 2026-10-16 (read on 2026-10-16); read the lifecycle block of the card before you choose Haiku 4.5 ([MODELS.md](MODELS.md#lifecycle-and-end-of-life)).

### 9.3 The scan summary call (Assumed)

The fleet scan makes at most `FleetScanModelMaxPerDay` (default 4) summarizing calls a day, priced at a ceiling of about 8,000 input and 1,000 output tokens each (Assumed; no scan call was measured). The code puts at most 25 findings into the prompt and limits the answer of the default model to 600 tokens, so a call uses fewer tokens than this ceiling. With `ProactiveModelId` empty (the default) the scan uses `ModelId`:

| Scan model | USD per call | Ceiling per month (4 calls x 30 days) |
|---|---|---|
| Claude Sonnet 4.6, global (the default) | 0.039 | 4.68 |
| Claude Haiku 4.5, US profile | 0.0143 | 1.72 |

A cheaper scan model saves at most about 3 USD a month; section 9.2 gives the end-of-life date of Claude Haiku 4.5, the cheaper model priced here. The fixed table in section 2 prices the default, so its 4.68 USD ceiling is the line to lower by setting `ProactiveModelId` (Modelled). A call happens only when a scan finds a new quota at or above 80 percent that is not in its cooldown, so the line is zero while nothing is near its limit. A model that is throttled hits an Amazon Bedrock quota (tokens and requests per minute for a model and Region), independent of price: raise it in Service Quotas.

### 9.4 The daily token cap

`UserDailyMaxTokens` (default 1,500,000) counts every token of a turn, cached ones included. At the measured 15,656 tokens an answer the cap is reached after about 96 answers a user and day. The cap is in tokens, not dollars, so the dollar value of 96 answers depends on the model: about 1.9 USD on the default (96 x 0.0193, Modelled).

### 9.5 Models that are not priced here

Claude generation 5 models, Opus, Nova and Llama have no price in `scripts/pricing.json` and nothing is invented for them. Use the formula in the last row of the table with the price you read on the [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/), or enter the two prices in `InputUsdPerMillion` and `OutputUsdPerMillion` so that the console and the spend alarm use them. Leave them at 0 and the console says "price not set" and the alarm leaves the model out. Token counts of other tokenizers, and of models without prompt caching (Multi-Account Quota Agent runs those uncached), differ from the table and are Assumed. A model that reasons before it answers counts its thinking tokens as output tokens: Assumed, not measured.

### 9.6 What the measurement did not exercise (Assumed)

- The system prompt lists at most 20 accounts and a summary of organizations, so the token profile does not grow with the number of accounts. The measured stack held the hub account only; a fleet of 1,000 accounts was not measured.
- A question that calls several tools with long results, or a model that reasons before it answers, uses more tokens than the five demo prompts.

## 10. Many accounts, organizations and workloads: what scales

The model does not grow with the number of accounts. The scheduled scan does, because it reads usage metrics for every account, Region and service it covers. Every figure in this section is **Assumed** until a live measurement replaces it, because no scan of a large fleet was measured.

### 10.1 The CloudWatch reads of the scan

```text
monthly GetMetricData USD = accounts x Regions x queries per scan x scans per month x 0.01 / 1,000
queries per scan = 1,200 (assumed, 23 default services)      scans per month = 240 (every 3 hours)
```

That is 2.88 USD per account and Region and month at the default schedule (section 5). One hundred accounts in one Region would cost 288 USD, 1,000 accounts 2,880 USD, and 1,000 accounts in three Regions 8,640 USD, **if every scan completed**.

### 10.2 What you pay today and what you would pay

Two different figures follow from the same inputs and must not be mixed:

- **What is paid today is capped by run capacity.** One scan run completes about 3,000 account-Region-service tasks (750 seconds of detection on 8 workers at an assumed 2 seconds a task, inside the 15-minute Lambda limit). A task costs about 52 queries (1,200 queries over 23 services), so a run costs about 1.6 USD and the 240 runs of a month about 376 USD at the 3-hour default, whatever the number of accounts beyond what one run covers.
- **What would be paid if every scan completed** is the 2,880 USD of section 10.1 for 1,000 accounts. That needs several runs a cycle or a narrower scope; it is not today's bill.

The unit of work is one account, one Region and one service. Runs to cover the fleet = ceil(accounts x Regions x services / 3,000); hours to cover it = runs x the schedule interval. A fleet of 1,000 accounts with the 23 default services in one Region is 23,000 units: 8 runs, 24 hours at the 3-hour default. The same fleet in three Regions is 69,000 units: 23 to 24 runs (the cursor moves by whole accounts, 43 accounts a run), about 70 hours. Three services over 1,000 accounts in one Region are 3,000 units and fit one run. A scan therefore covers the fleet in rotation, starting where the last scan stopped, and the dashboards show partial coverage ([WORKLOADS.md](WORKLOADS.md)). Truncated scans are cheaper and cover less.

The 376 USD figure is one point on a curve: it assumes 2 seconds per unit. At 1 second a unit a run covers 6,000 units and the month costs about 751 USD; at 0.5 seconds, about 1,503 USD (Assumed). Replace the 2 seconds with `duration_ms / tasks_total` from the `fleet.scan_completed` records of your first scans.

### 10.3 The cache items of the scan

The scan also writes one cache item per (account, Region, service) so that interactive questions read warm data: about 3,000 per run today, about 4.5 USD a month, and 23,000 per scan if every scan completed, about 35 USD a month in one Region and about 104 USD in three. Assumed: an average compressed item of 10 KB (10 write units) at 0.625 USD per million write units, the price quoted in section 6.

### 10.4 Levers

| Lever | What it multiplies | Effect |
|---|---|---|
| Workload scoping | tasks per scan | 3 services instead of 23 divides the tasks by about 8 (Modelled). |
| `FleetScanSchedule` | scans per month | 12 hours instead of 3 divides the reads by 4 (Modelled). A schedule longer than the 4-hour cache lifetime leaves cached lists cold for part of a cycle. |
| Regions per account (`default_regions`) | Regions | One Region instead of three divides by 3. |
| OUs you import | accounts | Import only the OUs that matter. |
| Turn the scan of All accounts off | all unscoped tasks | After you create workloads for the accounts you care about, switch off the workload All accounts: **Workloads**, the row All accounts, **Edit**; or `PUT /workloads/all` with `{"scan_enabled": false, "revision": <n>}`. |

Importing a large organization multiplies the scan bill unless you scope it. The procedure is in the [implementation guide](IMPLEMENTATION_GUIDE.md), section 7.6.

### 10.5 Snapshots and the state table

Workload snapshots are items in the state table: a summary, a latest snapshot of up to 350,000 compressed bytes and a short history for each workload. Storage plus point-in-time recovery of the state table cost 0.03 to 1.0 USD a month (Modelled: the write price is quoted in section 6, read and storage prices are Assumed). The point-in-time recovery of the state table adds about 0.02 USD a month at 0.1 GB (Modelled, 0.20 USD per GB-month).

### 10.6 Metrics that exist only with organizations (Modelled)

While organizations are enabled, every registered organization writes 4 custom metrics of its own (`OrgMembers`, `OrgPendingRole`, `OrgDeparted`, `OrgSyncDurationMs`, dimension `OrgId`), up to 40 series and 12.00 USD a month at list price for 10 organizations (Modelled). They are not in the fixed table of section 2 because they exist only with organizations. `AssumeRoleFailed` is published with the `ErrorCode` dimension only, so its number of series does not grow with the number of failing accounts.

### 10.7 What is not modelled

AWS Organizations calls and CloudFormation StackSets add no charge that this estimate models. Confirm on the service pricing pages before you rely on that (Assumed). The organization sync and the StackSet roll-out are one-off or daily and use Lambda, STS and Organizations reads at volumes that round to zero here.

## 11. Evidence labels used in this document

| Label | Meaning | Dates and sources |
|---|---|---|
| **Measured** | Read from CloudWatch or Lambda logs on a deployed stack. | The token profile of section 9.1, the Lambda time and the Guardrail text units: 2026-10-15, `scripts/pricing.json`, `measured.default_build`; the first question after a quiet period: `measured.cold_question`. |
| **Modelled** | Arithmetic on list prices, or a measured value extended past what was measured. | Prices read from the AWS price list on 2026-10-09 (Bedrock publication 2026-10-08), recorded with their URLs in `scripts/pricing.json`. |
| **Assumed** | An input nobody checked. | The 1,200 queries per scan, the 3,000 tasks per run, the 10 KB cache item, the 8,000 and 1,000 tokens of a scan call (a ceiling). |
