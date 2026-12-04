# Operations: alarms, limits, runbook, rotation

For the person who runs a Multi-Account Quota Agent deployment. Names in angle brackets are stack outputs or parameters.

## Alarms

All alarms notify the SNS topic `<AlertTopicArn>`. Subscribe an address with the `AlertEmail` parameter or add
your own subscription (e-mail, SQS, chat webhook through your own integration). The topic policy has two statements: a Deny
of requests that do not use TLS, and an Allow (`AllowCloudWatchAlarmsToPublish`) for the CloudWatch service principal, limited
to alarms of this account and Region. A topic policy replaces the SNS default policy, so without that Allow no alarm could
publish. If you edit the topic policy, keep the Allow. To prove the path, force one alarm and read its history, then set it back:

```bash
aws cloudwatch set-alarm-state --alarm-name <alarm> --state-value ALARM --state-reason "alert path test"
aws cloudwatch describe-alarm-history --alarm-name <alarm> --history-item-type Action --max-items 3
aws cloudwatch set-alarm-state --alarm-name <alarm> --state-value OK --state-reason "alert path test done"
```

The history must show "Successfully executed action"; "Failed to execute action" names a topic that does not allow CloudWatch to publish.

| Alarm | Fires when | First action |
|---|---|---|
| `BedrockHourlySpendAlarm` (Bedrock hourly spend) | estimated spend in an hour exceeds `BedrockHourlyUsdThreshold` (default 10 USD). It sums the input, output, cache-read and cache-write token counts of the chat model (`ModelId`) and prices them with the `InputUsdPerMillion` and `OutputUsdPerMillion` parameters (cache reads at 0.1 and cache writes at 1.25 times the input price). The default model has a built-in list price; any other model is priced by the two parameters, and a model whose prices are 0 has no term in the alarm, so set both prices to keep the guardrail. The scan model is counted only when it is the same as `ModelId`. | Check `limits.rate_limited` and `chat.query` events for the busiest actor: `GET /audit/events` or the `actor-time` index. Lower the stack parameter `UserDailyMaxTokens` or `AgentReservedConcurrency` and redeploy if needed. |
| `ModelConfigErrorAlarm` | the metric `ModelConfigError` is 1 or more in 5 minutes: Amazon Bedrock refused or rejected the configured model for a configuration reason (access, model not found, model legacy, id invalid, tool use unsupported, quota, output limit) | Read the reason in the audit event of the failing request (`error="model_config:<reason>"`) and follow [MODELS.md](MODELS.md), Troubleshooting. A conversation that no longer pairs or an input that is too long never raises this alarm. |
| `OrgSyncErrorAlarm` (only while `AllowedOrganizationIds` is set) | the OrgSync function reports 1 or more errors in an hour | Read the OrgSync log group; see "Organization sync failed" below. |
| `OrgSyncFailedAlarm` (only while `AllowedOrganizationIds` is set) | the metric `OrgSyncFailed` is 1 or more in 6 hours: a sync could not list or write the organization | Read the `organizations.synced` audit event (`details.status`, `error_samples`); see below. |
| `AuditWriteFailedAlarm` | the metric `AuditWriteFailed` is 1 or more in 5 minutes: an audit write failed (the user's request still succeeded, except increase requests) | Look at the agent log group for `AuditWriteFailed`; check the table's throttling and the agent role's `PutItem` permission. Fix before relying on the record. |
| `AuditTamperSuspectedAlarm` | the metric `AuditTamperSuspected` is 1 or more in 5 minutes: the exporter saw a change of the audit table that was not an insert and not an expiry by the TTL service | Compare the stream record (`userIdentity`) and the CloudTrail data events of the table, if you enabled them, with the copy in the archive bucket, which holds the original record. See "Tamper evidence" in [AUDIT.md](AUDIT.md). |
| `ExporterErrorAlarm`, `ExporterIteratorAgeAlarm` (audit exporter errors / stream iterator age) | the archive is not receiving events or is falling behind | Read the exporter's log group and fix the cause. The exporter retries a failing batch until the stream expires its records after 24 hours, so fix within a day. A message in the dead-letter queue means records were dropped: it carries only the shard id and sequence numbers, not the events (see "Audit archive gap"). |
| `AgentErrorAlarm`, `AgentThrottleAlarm` (agent errors, throttles) | 5 or more errors, or 5 or more throttles, in 5 minutes | Agent log group; filter by the correlation id a user reports. Throttles mean the reserved concurrency is used up. |
| `AgentDurationAlarm` (agent duration) | p99 Duration above 25 seconds in 2 of 3 five-minute periods | API Gateway stops waiting at 29 seconds, so callers see gateway errors well before the 300 second function timeout. Narrow `services`, accounts or Regions of the slow call, or use the fleet scan for broad sweeps. |
| `ApiServerErrorAlarm` (API Gateway 5XX) | `5XXError` sum above 0 in 2 of 3 five-minute periods (stage metrics `ApiName` and `Stage`) | Read the access log group `/aws/apigw/quota-intelligence-agent-<stack>`: `status`, `integrationStatus` and `errorMessage` separate Lambda errors (502) from the 29 second integration timeout (504). The agent log group carries the Lambda request id; matching it to the gateway request id was not verified, so match by time and path. |
| `ApiLatencyAlarm` (API Gateway latency) | `Latency` p99 above 25,000 ms in 2 of 3 five-minute periods | Same causes as the agent duration alarm; the API figure also includes gateway time. Compare `responseLatency` in the access log with the `Duration` of the agent function for the same call (the `Duration` metric that `AgentDurationAlarm` uses, or the `Duration` value in the Lambda `REPORT` line, which names the Lambda request id); match the access log line to the agent log lines by time and path, as in the row above. |
| `ScannerErrorAlarm` | the scanner function reports 1 or more errors in an hour: the fleet scan failed and quotas near their limits may go unnoticed | Read the scanner log group and the scanner dead-letter queue, then start a scan again (`POST /fleet/scan`). |
| `ScannerDlqAlarm`, `ExporterDlqAlarm` (dead-letter queue depth, scanner and exporter) | a scan or a stream batch failed after retries | For the scanner queue, inspect the message and run the scan again (`POST /fleet/scan`) after fixing the cause. For the exporter queue, do not redrive; follow "Audit archive gap". The agent has no queue and no alarm of this kind: API Gateway calls it synchronously, and Lambda uses a dead-letter queue only for asynchronous invocations, so its failures show as errors, throttles, duration and the API alarms above. |
| Monthly budget (`MonthlyBudgetUsd`, default 150 USD) | 50, 80, 100 percent of the budget, when `AlertEmail` is set | Review `docs/COST.md` and the caps. |

## Limits and defaults

| Setting | Default | Notes |
|---|---|---|
| `USER_DAILY_MAX_REQUESTS` / `USER_DAILY_MAX_TOKENS` | 300 / 1,500,000 | per user per UTC day. The cap counts cached tokens too: at about 15,656 tokens a question (default build) it allows about 96 questions; raise it for heavy use. |
| `SESSION_TTL_SECONDS`, `SESSION_MAX_MESSAGES` | 86,400, 20 | conversation state in the state table |
| `AUDIT_TTL_DAYS`, `AuditRetentionDays`, `AuditLockMode` | 400, 400, GOVERNANCE | see `docs/AUDIT.md` |
| `AgentReservedConcurrency` | 10 | simultaneous agent invocations. The fleet scanner reserves 1 more. Lambda keeps 100 executions of the account limit unreserved, so the stack needs an account limit of at least 101 plus `AgentReservedConcurrency`, which is 111 by default (check `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions`). On a lower limit, deploy with `AgentReservedConcurrency=0`, which skips both reservations, or request a quota increase first. |
| `PROACTIVE_COOLDOWN_SECONDS`, `PROACTIVE_DAILY_MAX` | 86,400, 50 | event-driven analyses, which run only if you create your own rule (see Event analyses; the stack sets 50). The fleet scan keeps its own counter with the same maximum. Findings still inside their cooldown do not take a place among the 300 candidates a scan offers; of the rest the finding announced longest ago goes first; once the daily limit is used up nothing more is offered that day, and the notification ends with "N more findings are waiting for the daily limit of notifications and will be announced by the next scans; the dashboard lists all of them." |
| `FleetScanEnabled`, `FleetScanSchedule`, `FLEET_SCAN_MODEL_MAX_PER_DAY` | true, `rate(3 hours)`, 4 | at most four summarizing model calls a day, whatever the schedule. The scan also refreshes the cached quota lists (fresh for 4 hours); each schedule step costs CloudWatch reads: `rate(1 hour)` 8.64 USD, `rate(3 hours)` 2.88 USD, `rate(6 hours)` 1.44 USD a month per account and Region (assumed, see `COST_ESTIMATE.md`) |
| Request body | 128 KiB (131,072 bytes) | a larger body is refused with HTTP 413 `request_too_large` before any route reads it, and a body that nests arrays or objects deeper than 32 levels is refused with HTTP 400 `invalid_json` before it is parsed (the deepest legitimate body nests four levels). The web ACL rule for bodies above 8 KB only counts, so a large workload or organization body reaches the agent. |
| API Gateway integration timeout | 29 seconds | a chat or pipeline call that runs longer returns a gateway error; narrow the services or accounts |
| Increase requests | off (`ALLOW_QUOTA_INCREASE=false`) | when on: approvers only, audited before the AWS call, 5x cap (not checked for a quota whose current value is 0) that the chat tool cannot lift. In the chat a request is prepared by one call and submitted by a later message of the approver; `POST /pipeline` with `auto_increase` set to true submits up to five requests per run without that message |
| Log retention | 30 days | every log group is encrypted with the stack's logs key |
| `ModelId`, `ProactiveModelId` | `global.anthropic.claude-sonnet-4-6`, empty | free text, ids only, at most 128 characters. A chat answer must finish inside 22 seconds (reason `too_slow`); see [MODELS.md](MODELS.md). |
| `AllowedOrganizationIds`, `AllowedSpokeAccountIds` | empty, empty | at most 10 organization ids and 25 account ids. Organization onboarding is off while the first is empty. With organizations listed, Multi-Account Quota Agent enforces both lists; IAM does not. |
| `OrgSyncSchedule` | `rate(1 day)` | active only while `AllowedOrganizationIds` is set. A sync takes a lease of 15 minutes, kept alive by a heartbeat. |
| Scanner and OrgSync functions | 1,024 MB, 15 minutes | the scanner runs with no automatic retry and drops an event that waited more than an hour. One scan run completes about 3,000 account-Region-service units (Assumed); larger scopes are read in rotation. |
| `REGISTRY_CACHE_SECONDS`, `REGISTRY_LIST_CACHE_SECONDS` | 10, 60 | an authorization read sees a change of groups or status within 10 seconds; listings and workload dashboards within 60 seconds per warm container. |
| `PROMPT_ACCOUNT_LIST_MAX` | 20 | the system prompt names at most 20 accounts and summarizes organizations. |
| Interactive account selection | 25 | a chat or pipeline request uses at most 25 resolved accounts; the console says when your selection matches more. |
| Workloads | 50 | see [WORKLOADS.md](WORKLOADS.md), Limits. |

Each setting has a stack parameter of the same meaning (`UserDailyMaxRequests`, `UserDailyMaxTokens`,
`AgentReservedConcurrency`, `FleetScanEnabled`, `FleetScanSchedule`, `FleetScanModelMaxPerDay`, `AuditRetentionDays`,
`AuditLockMode`, `LogRetentionDays`, `Plugins`, and so on); list them with `aws cloudformation describe-stacks`.
Change settings through stack parameters and redeploy. Do not edit the Lambda environment by hand:
`update-function-configuration --environment` replaces the whole set of variables.

### Lambda resource policy of the agent

API Gateway invokes the agent function with one statement per API method in the resource-based policy of the function, and Lambda caps that policy at 20,480 bytes ([quota](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html)). A statement is 370 to 480 bytes, depending on the length of its statement id and the function name, so the 28 methods that invoke the agent use about 10 to 13 KB and about 43 methods fit (Modelled from the statement size). The stack adds one permission per method and none for the console test invoke; the second permission per method overflowed the cap with 28 methods during a real deployment on 2026-10-13, and the stack rolled back with "The final policy size (20615) is bigger than the limit (20480)". A change that adds many routes must keep the total below the cap: a Jest test estimates the bytes from the synthesized template.

### Lambda environment envelope

Lambda limits the environment of a function to 4,096 bytes, names and values together ([Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars.html)). The stack is built to stay below it for these maximum values at the same time: `ModelId` and `ProactiveModelId` of 128 characters each, 10 ids in `AllowedOrganizationIds`, 25 ids in `AllowedSpokeAccountIds`, `SpokeTemplateUrl` of 120 characters and `Plugins` of 600 characters. With those values and a 31-character stack name (the longest accepted), the largest environment, the agent's 46 variables, is about 3,720 bytes (Modelled, with each ARN token counted as 100 bytes and every other unresolved value as 64), and a template test asserts at most 3,800 bytes. If you go past the envelope, for example with a very long `Plugins` value, the function update is rejected and the stack update fails; shorten the value.

## Runbook

**A user reports an error.** Ask for the full `trace:` value under the answer (the copy icon next to it copies the whole id; the console prints only 8 characters) or the `X-Correlation-Id` header.
Find the events: `aws dynamodb query --index-name corr` on the audit table, and the log lines:
`filter @message like /<trace>/` in the agent log group.

**An API call is refused.** Every error answer is JSON with `error` (a stable code), `message` and `correlation_id` (the
`trace:` value of the console), plus the extras that the code names at the top level: `limit`, `used` and `resets_at` for
`daily_limit`; `reason` and `model_id` for `model_unavailable`; `retry_after_seconds` for `model_throttled`; `max_bytes` for
`request_too_large` (a request body above 131,072 bytes); `fields` for `invalid_workload`. There is no `details` object in an
error body; `details` belongs to audit events.

**Daily limit reached (HTTP 429).** Expected behaviour; the body shows the limit, usage and reset time. Raise
the cap only after checking the actor's usage in `actor-time`.

**Pipeline or chat returns a gateway error.** The 29-second limit; the page says "The request ran longer than the 29
seconds that API Gateway allows." Narrow `services`, pick one account or Region, or use the fleet scan for broad sweeps.

**The page says "The request did not complete."** The browser got no response at all, so this is not the 29-second
limit (the gateway answers a call that ran too long with the message above). Look at the network, a VPN or proxy in the
way, the sign-in, and the WAF rate rule, then try again. The `Reference` in the message is the id the browser sent as
`X-Correlation-Id`. A chat call that arrived logs it as `correlation_id` in `/aws/lambda/quota-intelligence-agent-<stack>`,
and any call that reached the API has a line in `/aws/apigw/quota-intelligence-agent-<stack>` (match it by time and source
address). Finding neither means the call never arrived.

**An API Gateway or duration alarm fires.** Open the access log group `/aws/apigw/quota-intelligence-agent-<stack>` and
filter on `status`. A 504 with `integrationStatus` empty is the 29 second integration timeout: the agent function kept
running (up to 300 seconds) after the gateway answered, so the model spend of that call is still incurred. A 502 is an
agent error; find the request id in the agent log group. A cluster of 429 is the WAF rate rule or the stage throttle
(100 requests a second, burst 200), which are not 5XX and do not trigger the 5XX alarm.

**An account shows status `error`.** Run Verify on the Accounts page (or `POST /accounts/{id}/verify`). The
message names the cause: wrong external id, role missing or changed, trust policy no longer naming the hub's
agent role. See `docs/MULTI_ACCOUNT.md`.

**A plug-in shows unhealthy.** `GET /plugins` lists the error. A failing plug-in is isolated and does not stop
the others. See `docs/PLUGINS.md`.

**No alert arrived.** Check that the topic has a confirmed subscription, that the scan ran (`fleet.scan_completed`
events), and whether the findings were inside their cooldown (the scan's details count new and skipped findings) or held back by the daily limit (the notification then says how many findings are waiting).

**Suspected misuse.** Query `actor-time` for the sub, then disable the user in Cognito (`admin-disable-user`)
and revoke refresh tokens (`admin-user-global-sign-out`). Existing ID tokens remain valid until they expire in
at most 60 minutes.

**Audit archive gap.** The exporter retries until a record leaves the 24 hour stream. A message in the exporter's
dead-letter queue holds only the stream ARN, shard id and start and end sequence numbers; the events themselves are
not in the queue, and redriving the message archives nothing. Within 24 hours of the failure, read the range from the
stream (`aws dynamodbstreams get-shard-iterator --shard-iterator-type AT_SEQUENCE_NUMBER`, then `get-records` up to the
end sequence number) and write the records to the archive bucket under `audit/`. After 24 hours, rebuild the missing
events from the audit table (a scan or a point-in-time export, within the 35 day recovery window) and write them to the
archive. Until that is done the archive has a gap for that window, and the table is the only copy of those events.

**Restore audit data.** Point-in-time recovery restores the table to a new table within the last 35 days. The
archive bucket holds every event the exporter received as JSON Lines, except any window covered by an "Audit archive
gap" above; objects are never overwritten.

**Model errors.** The console names the reason in the answer and the API answers HTTP 503 `model_unavailable`. Find the audit
event with the `trace:` id (`error="model_config:<reason>"`, `details.reason`, `details.bedrock_error_code`), then follow the
reason table in [MODELS.md](MODELS.md), Troubleshooting. To check the whole path after a fix, run
`python scripts/verify_deployment.py --stack <stack> --region <region> --only model`. `ModelConfigErrorAlarm` fires only for
configuration reasons (access, id, quota, tool use, output limit); `input_too_long`, `conversation_invalid` and `too_slow` do not page it.
A rate limit (`throttled`) is an Amazon Bedrock quota for the model and Region: raise it in Service Quotas.

**Organization sync failed.** Open the audit event `organizations.synced` of the failing sync (`details.status`, the counts,
`error_samples`) and the log group of the OrgSync function. The usual causes: the reader role cannot be assumed (the external id
of the onboarding stack differs from the parameter, or the stack was deleted), `ListAccounts` was denied (the discovery account is
not the management account or a delegated administrator), AWS Organizations throttled the calls, or the organization is no
longer in `AllowedOrganizationIds`. Fix the cause, then choose **Sync** on the Organizations tab (or `POST
/organizations/{org_id}/sync`). A status `interrupted` means the lease of 15 minutes expired: choose **Sync** again. Held
departures and held group changes are not failures; an approver confirms them in the console. Details: [ORGANIZATIONS.md](ORGANIZATIONS.md).

**A dashboard says "No scan yet" or that the last scan is old.** A workload shows "No scan yet" until a scan has run since you
created it. Check that `FleetScanEnabled` is `true` and read `FleetScanSchedule`, look for `fleet.scan_completed` events and
errors in the scanner log group, then choose **Scan now** on the workload. A request that arrives while another scan runs is
skipped, and the running scan refreshes the dashboards when it ends. A second request for the same target within two
minutes is refused with 409 `scan_already_requested`; that lock belongs to the asynchronous start of a deployed stack, and
an inline scan takes none. A scan marked partial means the fleet is larger than one
run covers; the next scan continues where it stopped. To be told about it, add an alarm on `FleetScanTruncated`
(namespace `QuotaMonitor/Agent`, Sum greater than or equal to 3 over 1 day); the stack has none. See [WORKLOADS.md](WORKLOADS.md).

## Event analyses

The stack creates no rule that sends events to the agent function, and it grants EventBridge no permission to invoke
it. The function can still analyze a quota alert that you send to it. It accepts an EventBridge event whose `source`
contains the text `quota-monitor`, and it ignores the event unless `detail.status` is `WARN` or `ERROR`. It reads the
account from the `account` field of the event and the quota from `detail.check-item-detail`: `Service`, `Limit Name`,
`Limit Code`, `Region`, `Current Usage` and `Limit Amount`. To use it, create your own
[EventBridge rule](https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-rules.html) that targets the agent function and
add a resource-based permission that lets `events.amazonaws.com` invoke the function. Each accepted event is analyzed
once per cooldown and within the daily limit (`PROACTIVE_COOLDOWN_SECONDS`, `PROACTIVE_DAILY_MAX`), with the model of
`ProactiveModelId` (or `ModelId` while that is empty), and writes the audit events `proactive.analysis` or
`proactive.skipped_dedupe`. Without such a rule no event analysis runs; the scheduled fleet scan does not depend on it.

## Rotation and housekeeping

| Item | How often | How |
|---|---|---|
| External id of a registered account | when staff with access leave, or yearly | Remove and register the account again (a new id is generated and shown once), then update the spoke stack's `ExternalId` parameter. |
| External id of an organization | when staff with access leave, or yearly | No button in this release. Update the onboarding stack with the new `ExternalId`, then `aws ssm put-parameter --overwrite` on the organization parameter; assumptions fail for a short time in between ([ORGANIZATIONS.md](ORGANIZATIONS.md)). |
| Cognito users and groups | continuously | Remove leavers; review `quota-approvers` quarterly. |
| Slack webhook or other plug-in secrets | per your policy | Update the SecureString parameter named in the plug-in settings; no redeploy needed. |
| Guardrail version | when you change the filters | The stack publishes an immutable version; the agent references the version, not DRAFT. |
| Price inputs of the spend alarm | when you change `ModelId` or Bedrock prices change | Update `InputUsdPerMillion` and `OutputUsdPerMillion` together with `ModelId`. At 0 only the default model is priced. |
| Acceptance run | after each deployment of a test or demo stack, and before a demo | `python scripts/verify_deployment.py --stack <stack> --region <region>` (creates temporary Cognito users and other test data, see [scripts/README.md](../scripts/README.md)) |
| Cost check | monthly | `scripts/measure_cost.py` for a sample window; compare with the Cost Explorer lines for the `Project=ServiceQuotaAgent` tag (activate it as a cost allocation tag first). `python scripts/measure_cost.py --print-fixed` prints the fixed monthly cost table that `docs/COST.md` explains. |

## Tags and the resources that cannot carry them

Every taggable resource of the app carries `Project=ServiceQuotaAgent` and `auto-delete=never` (the CDK app applies them; the
budget takes them as `ResourceTags` from the same list in `lib/tags.ts`). Two kinds of resource cannot carry tags, so
they will not show in a Cost Explorer filter on `Project`:

- **The CloudWatch dashboard** `ServiceQuotaAgent-<stack>`: the `AWS::CloudWatch::Dashboard` resource type has no tag property, so the dashboard carries no tags. It costs nothing while it is one of the first three in the account (3 USD otherwise).
- **CDK custom resources** (`Custom::CDKBucketDeployment`, `Custom::S3AutoDeleteObjects`): CloudFormation custom resources have no tags. The Lambda functions and roles behind them are tagged (the S3 auto-delete provider through an aspect in `lib/tags.ts`, because the CDK declares it without a tag manager); the log groups Lambda creates for those functions on first use are not part of the template, carry no tags and never expire. Delete them with the stack's other leftovers if you remove the stack.
