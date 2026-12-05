# Cost Estimate

> **Sample content, not for production use without additional security testing.** Provided as is, with no warranty of workmanship or fitness for purpose, and no claim of compliance with any regulation or standard.

The figures are estimates at list prices, not a bill.

What Multi-Account Quota Agent costs to run in your account, with every figure labelled:

- **Measured**: read from CloudWatch or Lambda logs on a deployed stack.
- **Modelled**: arithmetic on list prices, or a measured value extended past what was measured.
- **Assumed**: an input nobody checked.

None of this is a bill. Free tiers (except where a column says so), discounts, the support plan percentage and tax are not
modelled. Prices are US list prices for us-east-1 read on 2026-10-09; every line of the fixed table has its price list URL and
read date in `scripts/pricing.json`. Re-read them before quoting a figure outside your team. Sections 12 to 15
explain the method, the formulas and the cost controls; `scripts/measure_cost.py` reproduces the measurement on your own stack
and `python scripts/measure_cost.py --print-fixed` prints the fixed table from the same data file.

**Models.** The per-answer figures of sections 1, 3 and 4 are one measurement on the default build of the code as it stood before this release:
`ModelId` at its default, the global profile `global.anthropic.claude-sonnet-4-6`, and `ProactiveModelId` empty, which means that
the fleet scan summary uses `ModelId` too; the fixed table of section 2 and the scan section 5 price the scan on that default. The
conditions of the measurement are in section 3. The first question after a quiet period was also measured once, and that one
measurement is the cross-check of the Modelled cold figure (section 3). Section 10 covers many accounts, organizations and workloads.

## 1. The answer in one line

**About 29 USD a month fixed at list price (22 USD on a clean account with free tiers), plus about 0.023 USD for every answer.**
The fixed part is 15.90 USD counted from the template and 13.12 USD modelled from assumptions: mostly the fleet scan, whose
CloudWatch reads cost 2.88 USD at the default schedule of every 3 hours (change it with `FleetScanSchedule`) and whose summarizing
model calls cost up to 4.68 USD, a ceiling that applies only when a scan finds new quotas near their limit. The answer cost is
measured on the default build (Claude Sonnet 4.6, global profile, warm prompt cache; the conditions are in section 3): 0.0193 USD of Bedrock, 0.0194 USD with Lambda, 0.0232 USD with the Guardrail (measured) and
the request charges (modelled). The first question after the prompt cache expired costs more: about 0.046 USD for an average
question (Modelled) and 0.039 USD for the one light question that was measured (section 3). At 10 answers a day the stack costs
about 36 USD a month; at 1,000 a day about 726 USD, 80 percent of it model tokens. The high case, a cold prompt cache with
1,500-token answers, is about 0.084 USD an answer and 2,538 USD a month at 1,000 a day.

## 2. Fixed monthly cost (counted from the template, priced at list)

The table is built from a real `cdk synth` of this tree with the default parameter values and organization onboarding off
(version 1.0.0). A Jest test compares the resource counts below with the synthesized stack, so the table cannot drift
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
usage-metric queries a scan (23 default services in the hub account and one Region; single scans recorded 421
queries for the hub account in one Region, with one service lost to a Service Quotas rate limit, and 2,949 for two account-Region
targets, about 1,475 each on average, so 1,200 stays an assumed figure between the two), 4.20 USD is the custom metric count, and
the two ceiling lines (5.67 USD) are caps that apply only when scans find new quotas near their limits. The scan's CloudWatch
reads are still the largest single assumption that does not depend on use: each 100 queries per scan more or less moves the
total by 0.24 USD, an extra account or Region adds about 3.12 USD (reads plus Lambda time), `FleetScanSchedule=rate(6 hours)`
would cut the 2.88 USD to 1.44 USD and `rate(1 hour)` would raise it to 8.64 USD (section 5). Read the scanner's
`fleet.scan_completed` audit records (`metric_queries` and `quotas_inspected`) and the `GetMetricData` line of your first bill to
replace the assumption.

## 3. Cost of one answer (measured on the default build, list prices)

Measured on 2026-10-15 between 08:11 and 08:13 UTC on a stack deployed on 2026-10-14 in us-west-2, before this release (version 1.0.0):
5 demo questions in one session, 9 model calls (1.8 per question), prompt caching on and warm, Claude Sonnet 4.6 on the global
inference profile (the default `ModelId`), a warm Lambda (no cold start). The questions selected the hub account only: four
prompts about the registered accounts, the quotas closest to their limits, a what-if and an increase request (with a sentence
of confirmation added), and one question about the SQS quotas closest to their limits. That stack was deployed before this release: the
agent code changed after it, including the name of the solution in the system prompt, and the five questions were not asked again on the
released code, so read the token figures as the profile of the build that was measured. `scripts/measure_cost.py` read the `AWS/Bedrock` token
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
turn on the US profile used the same token counts as on the global profile, cache writes and reads counted together,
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

Measured in the window and on the stack of section 3, on the global profile of Claude Sonnet 4.6, with prompt caching on (warm) and 5 simple demo questions (source: `scripts/pricing.json`, `measured.default_build`). Per answer: 3,218 input tokens (not cached), 12,035 cache-read tokens, 0 cache-write tokens and 403 output tokens, over 1.8 model calls: 15,656 tokens. Tokens do not depend on the routing of the profile. The five questions are simple prompts asked within a minute, so read the profile as a floor.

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

The default row is Measured: the tokens, the prompt-cache behaviour and the Lambda and Guardrail charges come from the measured stack, which ran the default model, and the prices are the list prices of the global profile. The other rows reuse those tokens at their own prices (Modelled): the US profile row reuses the tokens of the default profile (a chat turn on the US profile used the same token counts, but its cost was not measured), and the Haiku rows reuse the tokens measured on Sonnet; a different model answers with different tokens, so the Haiku figures are Modelled, untested figures. Lambda, the Guardrail and the requests add about 0.0039 USD an answer on top of the Bedrock figure, which makes 0.0232 USD all in for the default (section 3). The model card of Claude Haiku 4.5 gives an end of life no sooner than 2026-10-16 (read on 2026-10-16); read the lifecycle block of the card before you choose Haiku 4.5 ([MODELS.md](MODELS.md#lifecycle-and-end-of-life)).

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

The unit of work is one account, one Region and one service. Runs to cover the fleet = ceil(accounts x Regions x services / 3,000); hours to cover it = runs x the schedule interval. A fleet of 1,000 accounts with the 23 default services in one Region is 23,000 units: 8 runs, 24 hours at the 3-hour default. The same fleet in three Regions is 69,000 units: 23 runs, about 70 hours. In practice the rotation needs 24 runs, about 72 hours: a run covers 43 whole accounts in three Regions, and the hub account is read in every run and sits outside the rotation, so the other 999 are covered in ceil(999 / 42) runs ([WORKLOADS.md](WORKLOADS.md), section 6). Three services over 1,000 accounts in one Region are 3,000 units and fit one run. A scan therefore covers the fleet in rotation, starting where the last scan stopped, and the dashboards show partial coverage ([WORKLOADS.md](WORKLOADS.md)). Truncated scans are cheaper and cover less.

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
| **Measured** | Read from CloudWatch or Lambda logs on a deployed stack. | The token profile of section 9.1, the Lambda time and the Guardrail text units: `scripts/pricing.json`, `measured.default_build`; the first question after a quiet period: `measured.cold_question`. |
| **Modelled** | Arithmetic on list prices, or a measured value extended past what was measured. | Prices read from the AWS price list on 2026-10-09 (Bedrock publication 2026-10-08), recorded with their URLs in `scripts/pricing.json`. |
| **Assumed** | An input nobody checked. | The 1,200 queries per scan, the 3,000 tasks per run, the 10 KB cache item, the 8,000 and 1,000 tokens of a scan call (a ceiling). |

## 12. The two costs

The sections that follow are the method behind the figures above: where each number comes from, how the per-question cost
was measured, what controls it and how to quote it.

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

**Which model, and how many accounts.** The per-question figures below were measured with Claude Sonnet 4.6 on
the global inference profile `global.anthropic.claude-sonnet-4-6`, the default `ModelId` of version 1.0.0, on the stack of
section 3 in us-west-2 whose questions selected the hub account only; that stack was deployed before this release, and the agent
code changed after it, including the name of the solution in the system prompt, so the figures are the profile of the build that was
measured and not of the released one. The same tokens on the
US profile cost 0.0212 USD of Bedrock (Modelled). The cost per answer for other models is in section 9 above and in
[MODELS.md](MODELS.md). The model does not grow with the number of accounts; the scan does, and section 10 states what is
paid today and what would be paid if every scan completed for a fleet of 1,000 accounts.

## 13. How per-question cost was measured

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

### 13.1 Guardrail text units

One text unit is up to 1,000 characters of text a policy evaluates; a shorter text still costs one unit. Content filters cost
0.15 USD and sensitive-information filters 0.10 USD per 1,000 units, so one unit through both policies costs 0.00025 USD. The
chat agent and the fleet scan both pass the guardrail to Bedrock. The five questions of the measurement evaluated 76 units
through each policy, 0.0038 USD a question (Measured, `scripts/measure_cost.py --guardrail`, which reads `TextUnitCount` per
policy). The `GuardrailChecks-*` entries that newer price list publications carry next to the per-policy entries were not
matched to this guardrail, so check the Guardrail line of your first bill. The scan's summarizing call is priced at a prompt of
about 32,000 characters, a ceiling because the prompt lists at most 25 findings, so a call is about 33
units per policy (0.008 USD); at the daily cap of four calls that is up to 0.99 USD a month, included in the fixed table as a
ceiling.

### 13.2 The scheduled fleet scan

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
default services was read in two single scans: 421 queries for the hub account in one Region (one service lost to
a Service Quotas rate limit) and 2,949 for two account-Region targets, about 1,475 each on average. The 1,200 a scan of the
fixed table stays an assumed figure between the two. The scan's audit record `fleet.scan_completed` reports `metric_queries` and
`quotas_inspected`, and your first bill shows the `GetMetricData` line. The schedule scales both lines: `rate(1 hour)` triples
them (8.64 USD of reads, 9.36 USD with Lambda time), `rate(6 hours)` halves them (1.44 USD of reads, 1.56 USD with Lambda
time); the table is in section 5. A schedule longer than the 4 hour cache lifetime leaves the cached lists
cold for part of each cycle.

### 13.3 What was measured (default build)

| Item | Value | Kind |
|---|---|---|
| Window and load | A two-minute window (section 3), 5 demo questions in one session (four prompts about accounts, quotas, a what-if and an increase request, and one question about SQS quotas, hub account only), 9 model calls (1.8 per question), prompt caching on and warm, warm Lambda | measured |
| Tokens per question | 3,218 input (not cached), 12,035 cache read, 0 cache write, 403 output | measured |
| Bedrock per question, Sonnet 4.6, global inference profile | 0.0193 USD (3.00 input, 15.00 output, 0.30 cache read and 3.75 cache write USD per million tokens) | measured tokens x list price |
| Same tokens on the US inference profile | 0.0212 USD | modelled (tokens measured on the global profile, priced at the US profile rates; the cost on the US profile was not measured) |
| Lambda per question | 0.000106 USD (31.6 billed GB-seconds for 5 questions); 0.11 USD per 1,000 questions | measured |
| Measured per question, Bedrock plus Lambda | 0.0194 USD | measured |
| Guardrail per question | 0.0038 USD | measured |
| Modelled addition | requests about 0.00003 USD: 0.0232 USD all in | modelled |
| Cold prompt cache, average question | the first question after 5 quiet minutes writes the 6,686-token prompt prefix to the cache instead of reading it: 0.0463 USD all in | modelled |
| First question after more than 5 quiet minutes, measured once | One light question, in a two-minute window just before the five above: 1,206 input, 414 output, 6,686 cache write and 6,686 cache read tokens over 2 model calls, with a cold Lambda start: 0.0391 USD all in (0.0369 Bedrock, 0.0002 Lambda, 0.0020 Guardrail) | measured |
| High case | cold prompt cache (every input-side token at the cache-write price) and a 1,500-token answer: 0.0836 USD all in | modelled |

The five questions are simple demo prompts asked within a minute, so read 0.0193 USD as a floor for ordinary use. Every extra
1,000 tokens of average tool result adds about 0.003 USD per question when it is sent uncached, and the prompt cache expires
after five minutes without use. The cached prompt prefix (the system prompt and the tool descriptions) is 6,686 tokens. The
measured cold question carried fewer tokens than the average of the five (1,206 input and 414 output tokens against 3,218 and
403), which is why its 0.0391 USD is below the Modelled 0.0463 USD for an average question; the Modelled arithmetic applied to
its own tokens gives the 0.0369 USD of Bedrock that was measured for it.

### 13.4 What was not measured

The `GuardrailChecks-*` price entries, the fleet scan's Lambda duration beyond one recorded invoke of 19 seconds for one account and one Region (the 60 seconds a scan stay assumed) and its usage-metric query count over a day of scans (two single scans recorded 421 and 2,949 queries; the 1,200 a scan stays assumed), the CloudWatch reads and cache-item writes of a scan over many accounts, the storage of workload snapshots and the organization import (all assumed, section 10), automatic analyses
triggered by warning events, Haiku 4.5 behaviour and quality, the cost of a cold prompt cache for an average question (modelled from the
measured size of the prefix; one light cold question was measured), the saving from prompt caching (the no-cache figure of 0.0518 USD an answer is a counterfactual on the measured tokens), the number
of custom metrics the agent emits, and realistic questions beyond five simple demo prompts. Measure again on your own questions
after you deploy:

```bash
python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions <n> --guardrail
```

## 14. What controls the cost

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

## 15. How to read a figure honestly

- Quote the per-answer figure with its measurement: 5 simple questions, 9 model calls, prompt caching on and warm, asked within a
  minute on the stack of section 3, the cold-cache figure and the high case beside it.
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
