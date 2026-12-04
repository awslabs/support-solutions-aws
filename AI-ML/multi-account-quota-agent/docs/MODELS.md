# Models: choose, configure and check the Amazon Bedrock model

Multi-Account Quota Agent calls one Amazon Bedrock model for chat and, optionally, a second one for the fleet scan summary and for event analyses. You choose both with free-text stack parameters. There is no drop-down and no list of allowed model ids inside the agent: you look up the id of the model you want, paste it into `ModelId`, and Amazon Bedrock decides whether your account may call it.

This page answers four questions in order: which id to enter and where to find it, what the default costs per answer, what changes when you switch to another model, and what each error means.

| | |
|---|---|
| **Chat model** | stack parameter `ModelId`, default `global.anthropic.claude-sonnet-4-6` |
| **Scan and event model** | stack parameter `ProactiveModelId`, default empty, which means "use `ModelId`" |
| **Accepted values** | a Bedrock model id, a geography inference profile id or the global inference profile id, at most 128 characters (see [The three id shapes](#the-three-id-shapes)) |
| **Prices** | `InputUsdPerMillion` and `OutputUsdPerMillion`, default 0, which means "use the built-in price of the default model, otherwise show no cost estimate" |
| **Tokens and cost of the default** | 15,656 tokens and 0.0193 USD of Bedrock per simple answer (Measured on the default build with a warm prompt cache, 2026-10-15, on a stack deployed on 2026-10-14), see [Token usage and cost of the default](#token-usage-and-cost-of-the-default) |
| **Check a deployment** | `python scripts/verify_deployment.py --stack <stack> --region <region> --only model` |

Evidence labels in this page are the ones used in [COST_ESTIMATE.md](COST_ESTIMATE.md): **Measured** (read from CloudWatch or Lambda logs on a deployed stack), **Modelled** (arithmetic on list prices or on measured values), **Assumed** (an input nobody checked).

## What Multi-Account Quota Agent needs from a model

- A text model that supports tool use over the Amazon Bedrock Converse API. The agent asks the model to call tools (read quotas, read usage, compare accounts), so a model without tool use cannot answer. The Amazon Bedrock list calls do not report whether a model supports tools; read the model card, or run the probe in [Verify](#verify) ([API reference for the model summary](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_FoundationModelSummary.html), [model features](https://docs.aws.amazon.com/bedrock/latest/userguide/models-features.html)).
- Model access in the stack Region. Your account needs access to the model, and for the first use of an Anthropic model you may need to submit use case details once in the Amazon Bedrock console ([model access](https://docs.aws.amazon.com/bedrock/latest/userguide/foundation-models-reference.html), [error codes](https://docs.aws.amazon.com/bedrock/latest/userguide/troubleshooting-api-error-codes.html)).
- Nothing else is required. Optional features are used when the model family supports them and switched off for that model when Amazon Bedrock rejects them: prompt caching and the sampling temperature. One rejected feature costs one retry, the choice is remembered per container, and the metric `ModelFeatureDegraded` counts it.
- The scan model (`ProactiveModelId`) needs tool use only if you create your own rule that sends events to the agent (see [OPERATIONS.md](OPERATIONS.md), Event analyses). The scan summary itself is a plain text call.

Multi-Account Quota Agent recognises the Claude and Nova families by the shape of the id and treats every other id as an unknown model that supports temperature and no prompt caching. For Claude generation 5 models it sends no temperature, because those models reason before they answer and thinking is not compatible with a temperature ([adaptive thinking](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-messages-adaptive-thinking.html), [extended thinking](https://docs.aws.amazon.com/bedrock/latest/userguide/claude-messages-extended-thinking.html)). Thinking tokens count inside the output token limit, so the agent raises the limit to at least 4,096 tokens for chat and 2,048 for the scan summary on every model that it does not recognise as a plain model. A plain model is a Claude model of generation 4 or lower, which does not reason by default; every other model, including Amazon Nova, gets the larger output limit.

Amazon Nova writes its reasoning in `<thinking>` tags before its answer. Multi-Account Quota Agent removes those blocks from the answer shown in the chat and from the scan summary; the stored conversation keeps them. An answer that consists only of reasoning is shown as it is.

## The default and why

`ModelId` defaults to `global.anthropic.claude-sonnet-4-6`, the global inference profile of Claude Sonnet 4.6, and `ProactiveModelId` defaults to empty.

- **Region reach.** The model card of Claude Sonnet 4.6 lists a global profile id, so the default carries no Region-specific prefix. Check the model card for the Regions your account can call it from ([model card of Claude Sonnet 4.6](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-sonnet-4-6.html), [global cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html)). On 2026-10-13 the global profile of the default showed as active in us-east-1, eu-west-1, ap-southeast-2, sa-east-1 and ap-south-1, and a direct call with a tool configuration succeeded in the first three. The default was not run from every Region, so this page does not promise that it works from all of them.
- **Data location.** A global inference profile may process requests in any supported commercial Region. To keep processing inside one geography, set `ModelId` to a profile with a geography prefix such as `us.`, `eu.`, `au.` or `jp.` ([geographic cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html)). The console About page and [AUDIT.md](AUDIT.md) say the same.
- **Honest cost.** The token profile in this solution was Measured on the default model on 2026-10-15 (warm prompt cache, on a stack deployed on 2026-10-14); the price of the global profile is the one in `scripts/pricing.json` (3.00 and 15.00 USD per million input and output tokens), so the cost of the default is Measured tokens at list price. Other models are Modelled.
- **One literal.** The default is one string in the template. There is no table of Regions and no map from Region to model, so a new Region needs no change.

A single empty scan model keeps one model to reason about. The scan makes at most `FleetScanModelMaxPerDay` (default 4) calls a day, so a cheaper scan model saves at most about 3 USD a month (Modelled, see [Token usage and cost of the default](#token-usage-and-cost-of-the-default)). Keep a Sonnet-class chat model, leave `ProactiveModelId` empty, and treat a cheaper chat model as your own decision. The gate for that decision is not price: run the demo questions on one stack with the old and the new model and compare the answers and the number of tool calls.

## The three id shapes

`ModelId` and `ProactiveModelId` take an id and nothing else. The pattern accepts letters, digits and the characters `:` `.` `_` `-`, starts with a letter or digit and holds at most 128 characters; it accepts no `/`, so no Amazon Resource Name fits.

| Shape | Example | Notes |
|---|---|---|
| Foundation model id | `amazon.nova-pro-v1:0`, `deepseek.v3.2` | Called in the stack Region. Whether the bare id works depends on the model and the Region. On 2026-10-13 `amazon.nova-pro-v1:0` worked in `us-east-1` and `ap-southeast-2` and was rejected in `eu-west-1` ("on-demand throughput isn't supported"), where a profile id (for example `eu.amazon.nova-pro-v1:0`, from the model card) is needed. Some models cannot be called with the bare id anywhere: the model card of Claude Haiku 4.5 states that the `bedrock-runtime` endpoint requires a geography or global inference profile id ([model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-haiku-4-5.html)). On the same day the bare ids of Claude Sonnet 4.6 (`anthropic.claude-sonnet-4-6`), Claude Sonnet 5 and Claude Haiku 4.5 were rejected with the same message in `us-east-1`. |
| Geography inference profile id | `us.anthropic.claude-sonnet-4-6`, `eu.anthropic.claude-sonnet-4-6`, `au.anthropic.claude-sonnet-4-6`, `jp.anthropic.claude-sonnet-4-6` | A prefix in front of the model id. Called from the source Regions of the profile, so the prefix must fit the Region of the stack ([geographic cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html)). The prefixes differ per model; read them from the model card. |
| Global inference profile id | `global.anthropic.claude-sonnet-4-6` | Routes to any supported commercial Region ([global cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html)). |

You can also copy an id from the "Programmatic access" table of a model card. Ids contain dots and colons (`deepseek.v3.2`, `...-v1:0`), so do not try to read a prefix by counting dots.

## Not supported in this release

Inference profile ARNs and application inference profiles are not supported, so `ModelId` takes ids only. Their IAM statements, the CloudWatch dimension of their metrics and their runtime behaviour are not verified, and the template derives the IAM statements for the two ids without parsing them. Provisioned throughput, custom model and imported model ARNs and foundation-model ARNs are not accepted either. If you need one of them, run Multi-Account Quota Agent with a system-defined profile id instead.

## Look up an id

In the console, open the Amazon Bedrock model catalog, choose a model, and read the model id and the inference profile ids on its card. With the AWS CLI, run these three commands in the Region of your stack (replace `<r>`):

```bash
# 1. Text models that you can call on demand, and their ids
aws bedrock list-foundation-models --region <r> --by-output-modality TEXT --by-inference-type ON_DEMAND \
  --query "modelSummaries[?modelLifecycle.status=='ACTIVE' && responseStreamingSupported].[modelId,providerName,modelName]" --output table

# 2. System-defined inference profiles (geography and global ids)
aws bedrock list-inference-profiles --region <r> --type-equals SYSTEM_DEFINED \
  --query "inferenceProfileSummaries[?status=='ACTIVE'].[inferenceProfileId,inferenceProfileName]" --output table

# 3. The models and Regions behind one profile id (ModelId takes the profile id itself, not these ARNs)
aws bedrock get-inference-profile --region <r> --inference-profile-identifier <id> --query 'models[].modelArn'
```

The commands are documented in the AWS CLI reference ([list-foundation-models](https://docs.aws.amazon.com/cli/latest/reference/bedrock/list-foundation-models.html), [list-inference-profiles](https://docs.aws.amazon.com/cli/latest/reference/bedrock/list-inference-profiles.html), [get-inference-profile](https://docs.aws.amazon.com/cli/latest/reference/bedrock/get-inference-profile.html)). On 2026-10-13 the three commands ran in `eu-west-1` and their flags were accepted, with text output instead of the table output shown above. They were not run in every Region, and the console steps above were not checked (the Maturity table of the README lists this check as Partly run).

Neither list shows whether a model supports tool use or prompt caching. Decide from the model card, then confirm with the probe in [Verify](#verify).

## Geography versus global

| You want | Set `ModelId` to | What to know |
|---|---|---|
| The default, simplest | `global.anthropic.claude-sonnet-4-6` | May process requests in any supported commercial Region. |
| Processing inside one geography | a profile with the prefix of that geography, for example `eu.anthropic.claude-sonnet-4-6` | The prefix must match the Region of the stack. Do not rely on the prefix alone to decide where requests are processed: list the profile's models with command 3 above and read the Regions in the ARNs. For a profile with a geography prefix the ARNs name the Regions (on 2026-10-13, queried in `us-east-1`, `us.anthropic.claude-sonnet-4-6` listed `us-east-1`, `us-east-2` and `us-west-2`). For a `global.` profile the list held one foundation-model ARN with an empty Region field and one for the Region that was queried (seen on 2026-10-13 in `us-east-1` and `eu-west-1`), so it does not name the Regions that process requests. |
| One Region only | a bare foundation model id that your Region serves | Not every model offers it. Claude Haiku 4.5 does not, and on 2026-10-13 Claude Sonnet 4.6 and Claude Sonnet 5 did not offer it in `us-east-1` either. |

Everything Multi-Account Quota Agent stores (audit table, state table, archive, logs, secrets) stays in the stack Region whatever you choose. Only the question text and the tool results go to Amazon Bedrock. The audit record stores the configured id, token counts and hashes, not the text ([AUDIT.md](AUDIT.md)).

## Change the model

The hub is a CDK app whose template references assets, so `aws cloudformation deploy` cannot deploy it. Use the same CDK command as the first deployment, from the root of the solution (the folder that holds `package.json`), and name only what changes; CDK keeps the previous value of every parameter you do not name:

```bash
npm run deploy -- -c stackName=<stack> \
  --parameters ModelId=<id> \
  --parameters InputUsdPerMillion=<price> \
  --parameters OutputUsdPerMillion=<price>
```

If you deployed the spoke demo, add the demo context as shown in the [implementation guide](IMPLEMENTATION_GUIDE.md), section 5.

Or in the console: CloudFormation, the stack, **Update**, **Use existing template**, change `ModelId` and the two prices, and choose **Submit**. Leave the prices at 0 to show no cost estimate.

After the update:

1. Run `python scripts/verify_deployment.py --stack <stack> --region <region> --only model` (see [Verify](#verify)).
2. Choose **Clear chat** in the console. Stored conversations are not tied to a model, but clearing the chat keeps two models out of one conversation, and a session expires after 24 hours anyway.
3. Read the stack outputs `EffectiveModelId` and `EffectiveProactiveModelId`: they show the ids that the functions use.

The scan model needs a change only if you want a different one. Leave `ProactiveModelId` empty to follow `ModelId`.

## Prices and the spend alarm

Multi-Account Quota Agent has no price table. The only built-in prices are the two literals of the default model id in the template (3.00 and 15.00 USD per million input and output tokens, from `scripts/pricing.json`, which records the source and the date read).

| Situation | Cost estimate under each answer | Spend alarm |
|---|---|---|
| `ModelId` is the default and both prices are 0 | list price of the default | counts the chat model |
| `ModelId` is another model and both prices are 0 | "Cost estimate: price not set" | the model has no term in the alarm |
| `ModelId` is any model and both prices are set | list price from your parameters | counts the chat model |

Read the prices from the [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/) and enter them in US dollars per million tokens. A stack update that keeps previous values cannot price a new model as the default, because the built-in price applies only to the exact default id.

The spend alarm (`BedrockHourlyUsdThreshold`, default 10 USD an hour) sums input, output, cache-read and cache-write tokens of `ModelId` from the `AWS/Bedrock` namespace, with cache reads at 0.1 and cache writes at 1.25 times the input price (the ratios of Claude models). It counts the scan model only when it is the same as `ModelId`; the scan makes at most four calls a day and cannot move an hourly threshold. If you want the alarm for a model other than the default, set both prices.

Amazon Bedrock publishes its metrics with and without the `ModelId` dimension ([metrics](https://docs.aws.amazon.com/bedrock/latest/userguide/monitoring-runtime-metrics.html)). The dimension value for profile ids is not documented in the pages read for this project. On 2026-10-13, after direct model calls in `us-east-1`, `eu-west-1` and `ap-southeast-2`, the metric `InputTokenCount` listed the `ModelId` value exactly as it had been sent, for `global.`, `us.`, `eu.` and `au.` profile ids and for bare model ids. The calls of a deployed stack were counted under the default global id; the other ids were checked by direct calls only. `verify_deployment.py --only model` runs the check `model_metrics_visible` for the id you configured: it lists the metric by the exact `EffectiveModelId` and warns when the dimension value is absent, because the alarm cannot fire then.

## Token usage and cost of the default

**Token profile (Measured).** 2026-10-15, between 08:11 and 08:13 UTC, on a stack deployed from the default build of version 1.1.0 on 2026-10-14 in us-west-2, the global profile of Claude Sonnet 4.6, prompt caching on and warm, 5 simple demo questions in one session. Per answer: 3,218 input tokens (not cached), 12,035 cache-read tokens, 0 cache-write tokens and 403 output tokens, over 1.8 model calls. That is 15,656 tokens an answer, so the default cap of 1,500,000 tokens a user and day is reached after about 96 answers. Tokens do not depend on the routing of the profile. The figures come from `scripts/pricing.json` (`measured.default_build`); the five questions are simple prompts asked within a minute, so read them as a floor. The agent code changed after that deployment only in comments, the version string, a printed command, a greeting and one sentence of a tool description; the system prompt did not change. The first question after five quiet minutes writes the whole prompt prefix (6,686 tokens in the measurement) to the cache again at the cache-write price instead of reading it, and costs more: about 0.046 USD all in for an average question (Modelled), and 0.039 USD for the one light question that was measured ([COST_ESTIMATE.md](COST_ESTIMATE.md) section 3).

**Cost per answer (Measured for the default, Modelled for the other rows).**

| Model and profile | Input, output (USD per million) | Bedrock USD per answer with caching | Without caching |
|---|---|---|---|
| Claude Sonnet 4.6, global (the default) | 3.00, 15.00 | 0.0193 | 0.0518 |
| Claude Sonnet 4.6, US | 3.30, 16.50 | 0.0212 | 0.0570 |
| Claude Haiku 4.5, global | 1.00, 5.00 | 0.0064 | 0.0173 |
| Claude Haiku 4.5, US | 1.10, 5.50 | 0.0071 | 0.0190 |

Claude Haiku 4.5 is the cheaper model in this table. Its model card gives an end of life no sooner than 2026-10-16 (read on 2026-10-16); read the lifecycle block of the card before you choose it ([Lifecycle and end of life](#lifecycle-and-end-of-life)).

For any other model with prompt caching of the Claude kind, the Bedrock cost of one answer is `(3,218 x Pin + 12,035 x 0.1 x Pin + 0 x 1.25 x Pin + 403 x Pout) / 1,000,000`, where `Pin` and `Pout` are the prices per million tokens. Without caching (every model outside the Claude family runs uncached in Multi-Account Quota Agent) it is `(15,253 x Pin + 403 x Pout) / 1,000,000`. Tokenizers differ between model families, so these token counts are Assumed for any other model. Lambda, the guardrail and the request charges add about 0.0039 USD an answer (Lambda and Guardrail Measured, requests Modelled). The table of all model classes and the full cost model are in [COST_ESTIMATE.md](COST_ESTIMATE.md), section 9.

**The scan call (Assumed).** One summarizing call, priced at a ceiling of about 8,000 input and 1,000 output tokens (the prompt lists at most 25 findings and the output limit of the summary is 600 tokens on the default model; no scan call was measured), at most `FleetScanModelMaxPerDay` (default 4) a day. With the default model the monthly ceiling is 4 x 30 x 0.039 = 4.68 USD, against 1.72 USD with Haiku 4.5 on the US profile, so a cheaper scan model saves at most about 3 USD a month (Modelled; for the end-of-life date of Haiku 4.5 see [Lifecycle and end of life](#lifecycle-and-end-of-life)). A model that is throttled hits an Amazon Bedrock quota (tokens and requests per minute for a model and Region), independent of price; raise it in Service Quotas.

**Reasoning models (Assumed, not measured).** A model that reasons before it answers counts its thinking tokens as output tokens, so an answer can cost more than the table. Measure it with your own questions: `python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions <n> --guardrail --model-id <id> --price-in <p> --price-out <p>`.

## Lifecycle and end of life

Amazon Bedrock models move from Active to Legacy to End-of-Life ([model lifecycle](https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle.html)). Read the lifecycle block of the model card before you choose and again when you plan a change. On 2026-10-12 the cards read: Claude Sonnet 4.6 Active, end of life no sooner than 2027-02-17; Claude Haiku 4.5 Active, end of life no sooner than 2026-10-16. The card of Claude Haiku 4.5 read on 2026-10-16: Active, end of life no sooner than 2026-10-16, a Legacy period of at least 6 months and no end-of-life date set. Claude Haiku 4.5 is the cheaper model that this solution prices, so read its card again before you choose it. When a model you use reaches end of life, Amazon Bedrock answers with a `ResourceNotFoundException` ("This model version has reached the end of its life ...", seen on 2026-10-13 for five models), which the table below reports as `model_not_found`. A Legacy model that your account has not used in the last 30 days is refused with the same code and is reported as `model_legacy`. Update `ModelId` before the date.

## Verify

```bash
python scripts/verify_deployment.py --stack <stack> --region <region> --only model
```

| Check | Does | Spends tokens |
|---|---|---|
| `model_config` | compares the stack outputs, the function environments and `GET /model`, and checks that the scan id equals the chat id when `ProactiveModelId` is empty | no |
| `model_iam` | simulates the IAM statements of the agent and scanner roles for the configured ids and checks that a foreign model is denied | no |
| `model_probe` | invokes each function directly with `{"service_quota_agent_action":"model_probe","model":"chat"}` (and `"scan"`): one real Converse call with a one-tool agent, 1,249 input and 72 output tokens and about 4 seconds on the default model in `us-east-1` (Measured on 2026-10-13); prints "slow for chat (over 10 s)" above 10 seconds | yes |
| `model_metrics_visible` | lists the `AWS/Bedrock` metric by the exact `EffectiveModelId` for up to 5 minutes | no |

Run the probe after every change of model and before the first chat. A model that passes the probe can use tools; a model that fails it reports the reason in the table below. The probe needs `lambda:InvokeFunction` on the agent and scanner functions (see [PERMISSIONS.md](PERMISSIONS.md)).

`GET /model` returns the configured ids, the routing (`single_region`, `geographic` or `global`), the capabilities, the price status and any feature that was switched off. It makes no Bedrock call. The console shows the same data on the About page under "AI model".

## Troubleshooting

A failed model call never reaches you as "Something unexpected happened". The console shows a message with the reason, the API answers HTTP 503 `model_unavailable` for configuration reasons, and the audit event of the request stores `error="model_config:<reason>"` (or `"model:<reason>"` for the other classified reasons), `details.reason` and `details.bedrock_error_code`. Find the event with the `trace:` id under the answer ([AUDIT.md](AUDIT.md)). Only configuration reasons raise the alarm `ModelConfigErrorAlarm`.

| Reason | Meaning | What to do |
|---|---|---|
| `access_denied` | Amazon Bedrock refused the call to your model in the stack Region. | Check that your account may use the model, submit the Anthropic use case details once in the Amazon Bedrock console, check that no service control policy blocks the Regions of the profile, and run `--only model_iam`. |
| `use_case_form_required` | Anthropic requires use case details before the first use. | Submit them in the Amazon Bedrock console and try again. |
| `marketplace_agreement_pending` | The AWS Marketplace agreement is still being created. | Wait a few minutes and try again. |
| `model_not_found` | Amazon Bedrock answered `ResourceNotFoundException`. On 2026-10-13 every model past its end of life that was called gave this answer ("This model version has reached the end of its life ..."). A model that is Legacy and has not been used in your account for 30 days is `model_legacy`. | Choose a model that has not reached end of life ([Lifecycle and end of life](#lifecycle-and-end-of-life)) and that the Region offers; a profile prefix must match the Region (see [Geography versus global](#geography-versus-global)). |
| `invalid_model_id` | Amazon Bedrock answered "The provided model identifier is invalid." That answer is the same for a garbage id and for an id whose geography prefix does not fit the Region (for example `eu.` called from `us-east-1`), so it does not say which. | Correct `ModelId` (no ARN, no spaces) and check that the prefix is the one of the geography of the stack Region, or use `global.`. |
| `model_legacy` | The provider marked the model Legacy and your account has not used it in the last 30 days, so Amazon Bedrock refuses it (a `ResourceNotFoundException` that says "Access denied. This Model is marked by provider as Legacy ..."). It is not a missing model. It is a configuration reason: the API answers HTTP 503 `model_unavailable`. | Choose an Active model; the lifecycle block of the model card shows the status ([Lifecycle and end of life](#lifecycle-and-end-of-life)). |
| `guardrail_blocked` | The guardrail of the stack blocked the check or the request (stop reason `guardrail_intervened`) before the model could call a tool; the model was not at fault. It is not a configuration reason: the chat answers HTTP 500, the audit event stores `model:guardrail_blocked` and `ModelConfigErrorAlarm` does not fire. The message reads "The guardrail of this stack blocked the check request, so `<model id>` was not tested. Review the guardrail (docs/MODELS.md, Troubleshooting) and run the check again." The model probe once reported this case as `tool_use_unsupported` because its prompt looked like a prompt attack to the guardrail. | Rephrase the request; the probe now uses plain sentences. If your own prompt is blocked, read the guardrail filter that fired. |
| `needs_inference_profile` | The model cannot be called directly in the stack Region. | Use an inference profile id: a geography prefix or `global.` in front of the model id. |
| `tool_use_unsupported` | The model does not support tool use over the Converse API (Amazon Bedrock answers "This model doesn't support tool use."). | Choose another model. |
| `model_rejected_request` | The model rejected the request. On 2026-10-13 Amazon Bedrock answered this way when an embedding model was used as a chat model ("This action doesn't support the model that you provided. Try again with a supported text or chat model."); any other rejection that Multi-Account Quota Agent does not tell apart is reported the same way. It is not counted as a configuration reason, so `ModelConfigErrorAlarm` does not fire. | Choose a text model that supports the Converse API, or read `details.bedrock_error_code` and the redacted audit `error`. |
| `input_too_long` | The conversation is too long for the model. | Choose **Clear chat** and try again. The API answers HTTP 400. |
| `conversation_invalid` | The stored conversation cannot be continued with this model. | Choose **Clear chat** and try again. |
| `too_slow` | The model took longer than the 22 seconds a chat answer may take. | Ask a narrower question or choose a faster model. |
| `quota_exceeded` | The Amazon Bedrock quota for the model is exhausted. | Request an increase in Service Quotas or choose another model. |
| `max_tokens_reached` | The reply was cut off at the output token limit. | See below. |
| `throttled` | Amazon Bedrock throttled the request. | Retry later; the API answers HTTP 429 `model_throttled`. Raise the model's tokens or requests per minute in Service Quotas. A new account may start with low quotas for a model. |
| `temporarily_unavailable` | A transient Amazon Bedrock error. | Retry. |
| `not_configured` | No model is configured. | Set the `ModelId` stack parameter. |
| `unrecognized_bedrock_error` | A Bedrock error code that Multi-Account Quota Agent does not know. | Read `details.bedrock_error_code` in the audit event. |

Multi-Account Quota Agent decides by the error code of Amazon Bedrock, not by its message text: the text of the messages is not documented, and it is only used to tell apart the reasons of one code (a `ValidationException` can mean a model that needs a profile, a conversation that is too long or a model that does not support tools; a `ResourceNotFoundException` can mean a model at end of life or a Legacy model that your account has not used for 30 days). The error codes are listed in the [Converse API reference](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html).

**Older Claude models and prompt caching.** If a model rejects prompt caching, the first request fails once, Multi-Account Quota Agent retries without it and remembers the choice for that container. The metric `ModelFeatureDegraded` in the namespace `QuotaMonitor/Agent` counts these events, and the About page shows "Off (the model rejected it)". Models that support prompt caching are listed in the [prompt caching documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html).

**`max_tokens_reached`.** The agent reads `MAX_OUTPUT_TOKENS` (default 1,536) as the base output limit and raises it to at least 4,096 for chat on a model it does not recognise as plain. The stack has no parameter for it. If a model still stops at the limit, choose a model that answers without long reasoning, or add `MAX_OUTPUT_TOKENS` to the agent environment in `source/resources/lib/quota-intelligence-agent.construct.ts` and redeploy.

## Limits

| Limit | Value |
|---|---|
| Length of `ModelId` and `ProactiveModelId` | 128 characters, no `/` |
| Time one chat answer may take | 22 seconds (reason `too_slow`); API Gateway stops waiting at 29 seconds ([quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/limits.html)) |
| Base output limit of an answer | 1,536 tokens; 4,096 for chat and 2,048 for the scan summary on models that are not recognised as plain |
| Retries for an optional feature that a model rejects | at most 2 in one turn, none after a tool ran |
| Daily tokens a user may spend | 1,500,000 (`UserDailyMaxTokens`), about 96 answers at the Measured profile |
| Scan summary calls a day | `FleetScanModelMaxPerDay`, default 4 |
