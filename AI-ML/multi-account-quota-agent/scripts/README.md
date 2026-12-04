# Scripts

Tools to verify and measure a deployed Multi-Account Quota Agent stack. They read from, and test against, a stack you
deployed; none of them runs in the stack. All of them need Python 3.10 or later and `boto3`; the acceptance
run also needs `requests`.

| Script | What it does | Cost of a run |
|---|---|---|
| `verify_deployment.py` | Acceptance tests of isolation, audit, caps, increase control, infrastructure settings, multi-account, plug-ins, fleet scan, service coverage, the configured model, organizations, workloads and the many-accounts prerequisites (48 checks). Writes a JSON report and exits non-zero on any failure. | About 0.2 USD of model use at list price for the checks marked as spending model calls (Modelled from the measured cost of the default model: up to eight chat questions at about 0.02 USD each and two probe calls); `--no-model-calls` skips them |
| `measure_cost.py` | Reads Bedrock token counters and Lambda `REPORT` lines for a time window and prices them with `pricing.json` or with prices you pass; prints the model-class and scale tables of the cost estimate. | None |
| `e2e_browser.py` | Optional Playwright walk-through of sign-in, a pipeline run, a chat question, a Runs reload, token-expiry recovery and the workloads (nine steps). | A few cents |
| `sync_org_template.py` | Keeps the inline copy of the spoke template inside `spoke/service-quota-agent-org-onboarding.template.yaml` identical to `spoke/service-quota-agent-spoke.template.yaml`; `--check` changes nothing and exits 1 when they differ. Run it after you change the spoke template. | None (local files) |
| `pricing.json` | List prices with the date they were read and their sources, the model class of each priced model, the `scale.assumed` figures behind the many-accounts estimate, and the `fixed` monthly cost lines that `measure_cost.py` sums. | |
| `tests/` | Unit tests of the scripts' logic (`pytest`, no network, no AWS). | |

A file whose name contains `r2`, such as `qs_verify/checks_r2.py` or `tests/test_r2_checks.py`, was added with the features of version 1.1.0 (organizations, workloads, model selection, the request size limit and the cost at scale; see CHANGELOG.md in the root of the solution). The prefix has no other meaning.

## Verify a deployment

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install boto3==1.43.109 requests==2.34.2
python scripts/verify_deployment.py --stack service-quota-agent --region us-east-1 --profile my-admin-profile
```

`--region` is required on purpose: a shell variable such as `AWS_REGION` is not used.
Use `--list` to see every check, `--dry-run` to see which routes, query parameters and body fields the selected
checks will use (it makes no AWS or HTTP call and fails when a check names a route the API does not have),
`--only <group or id>` and `--skip <group or id>` to narrow a run, and
`--no-model-calls` to skip the checks that call the model (a fleet scan can still call the scan model for its summary). `--only model` runs the model group alone: on a test or demo stack, run it
before the first chat, after you set `ModelId`.

The organization round trip (`import_roundtrip`) runs only when you pass `--organization-id`, `--org-reader-role-arn` and
`--org-external-id` (or the environment variable `QS_ORG_EXTERNAL_ID`); it registers the organization, counts its accounts in a dry
run, imports them and removes the registration again with its accounts disabled. Use it for an organization that is not registered in
the stack: when the organization is already registered, the check is skipped and the registration is left alone.
`--skip-organizations` leaves the group out.
`--workload-wait`, `--org-sync-wait` and `--metrics-wait` set how long a scan, a sync and the CloudWatch metric listing may take.

The check `alarm_action_succeeds` runs only with `--test-alarm-notification`: it forces one alarm of the stack into ALARM, so the
subscribers of the alert topic receive one notification, reads the alarm history until CloudWatch records "Successfully executed
action" (or "Failed to execute action", which fails the check) and puts the alarm back. It needs `cloudwatch:SetAlarmState` and
`cloudwatch:DescribeAlarmHistory`.

The run finds everything it needs in the stack outputs (`ApiEndpoint`, `UserPoolId`, `UserPoolClientId`,
`AuditTableName`, `StateTableName`, `AuditArchiveBucketName`, `AlertTopicArn`, `GuardrailVersion`,
`AgentFunctionName`, `FleetScannerFunctionName`, `EffectiveModelId`, `EffectiveProactiveModelId`, `FrontendUrl`). For the multi-account checks it also reads the outputs of
`<stack>-spoke-demo`, the same-account demo spoke (see [docs/MULTI_ACCOUNT.md](../docs/MULTI_ACCOUNT.md)). `--spoke-role-arn` names that
role when the outputs hold none or several; it must be a role in the hub account, because the checks register the hub account itself as
the demo spoke, and the group is skipped for a role of another account. A spoke in another account is checked with **Verify** in the console.

### Checks

| Group | Check | What it checks |
|---|---|---|
| api | `health_public`, `cors_on_401`, `correlation_id` | `/health` is public; a 401 still carries CORS headers and exposes `X-Correlation-Id`; the correlation id is echoed in header and body and a malformed one is replaced |
| isolation | `sessions` | A second user cannot read the first user's session even with the same session id; Clear chat deletes the server session and only that one; the agent forgets afterwards |
| audit | `pipeline_run`, `pipeline_audited`, `chat_audited`, `events_authorization`, `auth_denied` | Runs and events are visible to their owner and to approvers only; each action has an audit record within 5 seconds that carries the caller's Cognito sub and the correlation id, and no raw prompt |
| limits | `daily_cap_429` | A user over the daily cap gets HTTP 429 `daily_limit` without any model call, and the refusal is audited |
| increase | `refused_for_non_approver` | A non-approver's increase request creates no Service Quotas change request. With increases off (the default) the agent declines; with `AllowQuotaIncrease=true` the refusal is also audited as `quota.increase_refused` |
| infra | `audit_table`, `agent_role_cannot_edit_audit`, `guardrail`, `log_groups`, `alarm_action_succeeds`, `no_prompt_text_in_logs` | Stream, indexes, point-in-time recovery and deletion protection; an explicit IAM deny of update and delete (checked with the IAM policy simulator, nothing is deleted); a published guardrail version with the prompt-attack filter on; retention and a customer managed key on every log group; the test prompt never appears in the agent log group; with `--test-alarm-notification`, a forced alarm publishes to the alert topic and CloudWatch records a successful action |
| archive | `object_lock` | Audit events reach the S3 archive and carry Object Lock retention; the bucket is versioned with a default retention |
| multi_account | `register_and_verify`, `account_visibility`, `pipeline_and_compare`, `compare_accounts_chat`, `remove_revokes`, `cloudtrail_actor` | The demo spoke role, which must be in the account that hosts the stack (otherwise the group is skipped), registers with its external id and verifies; an approver sees it and a user outside its groups does not; a pipeline and `compare_accounts` run through the assume-role path; removal deletes the secret; the spoke's CloudTrail shows the actor's sub in the role session name |
| plugins | `listing`, `bedrock_usage_reports` | `GET /plugins` lists the built-ins with health and no secrets; Bedrock quotas report usage through the plug-in |
| fleet | `scan_completed`, `sns_publish` | `POST /fleet/scan` is audited as requested and completed; when the scan has new findings the alert topic receives the summary |
| coverage | `catalog_pipeline` | At least 20 default services, and a pipeline over them finishes within 25 seconds or returns a partial result with a message |
| model | `model_config`, `model_iam`, `model_probe`, `model_metrics_visible` | The model ids of the stack outputs, both function environments and `GET /model` agree, and the scan model equals the chat model when `ProactiveModelId` is empty; IAM allows invoke on exactly the configured ids (the inference-profile ARN is simulated with and without an account id) and implicitly denies an unrelated model, and the scanner role holds the scan model only; a direct invoke of the model probe works on the agent (chat, with a tool call) and on the scanner (scan), and prints "slow for chat (over 10 s)" above 10 seconds; CloudWatch lists the Bedrock token metrics under the exact model id (a warning, not a failure, when it does not yet) |
| organizations | `organizations_authz`, `organizations_disabled_or_empty`, `organizations_isolation`, `spoke_allow_list_is_iam_enforced`, `import_roundtrip` | A viewer cannot register an organization (403 and `auth.denied`) and an anonymous caller gets 401; with `AllowedOrganizationIds` empty an approver gets 409 `organizations_disabled`, otherwise the list is readable; a viewer gets an empty list and the uniform 404 and no foreign alias or id anywhere, `GET /accounts/summary` included; an `AllowedSpokeAccountIds` list is enforced by IAM, or the check says that the registry enforces it when organizations are listed; the optional round trip registers, counts, imports and removes an organization |
| workloads | `crud_and_audit`, `viewer_read_only`, `request_body_limits`, `visibility`, `scan_now_snapshot`, `all_workload_snapshot`, `chat_scoped` | Create, update (a stale revision is refused) and delete are audited; a viewer cannot create; a workload body of about 10 KB is created (the web ACL only counts bodies above 8 KB) and a body above 128 KiB answers 413 `request_too_large`; a hidden workload and an unknown id give the same 404; Scan now writes a snapshot with the seven counts and coverage; after a full scan the All accounts workload has a snapshot; a chat question scoped to a workload is audited with its id |
| scale | `accounts_paging`, `selection_beyond_25`, `scan_truncation_visible` | `GET /accounts` is paged; a pipeline over all accessible accounts is not refused with the old 25-entry limit, and a cut selection is reported in a top-level `selection` object; a full scan records `truncated`, `targets_skipped` and `next_cursor` |

Statuses are `pass`, `fail`, `skip` (cannot run in this configuration) and `pending` (evidence has not arrived,
for example CloudTrail delivery lag or the S3 archive batch). Only `fail` makes the exit code non-zero;
`--strict` also fails on `pending`. Rerun a pending check later with `--only <id>`.
CloudTrail event history can lag by up to 15 minutes, so run the full suite well before a demo.

### What the run changes, and what it removes again

- Four Cognito users (two viewers, an approver, a capped user). If the deployed app client only allows the
  authorization-code flow, a short-lived app client that allows the admin sign-in flow is created and deleted.
- A registered account for the demo spoke role. It is registered with the external id the demo stack was deployed with
  (`--spoke-external-id`, or the environment variable `QS_SPOKE_EXTERNAL_ID`). If that is not given, or the hub
  generates another one, the demo spoke stack's `ExternalId` parameter is updated so the ids match.
  `--no-update-spoke` never touches the spoke stack. The `ExternalId` change of the spoke stack is not undone at the end of the run.
- One SQS queue subscribed to the alert topic during the fleet checks.
- The fleet scan that the fleet checks start can call the scan model for its summary and publish it to the alert topic, so every
  subscriber of the topic, for example the address in `AlertEmail`, can receive a message.
- A few throw-away workloads (the hub account, the `lambda` service, scheduled scans off), deleted again at the end of the run.
- With the three organization flags, one registered organization and its imported accounts; the registration is deleted with
  `members=disable`, which disables the imported accounts but keeps their items. An organization that is already registered is left
  alone.
- A usage counter for the capped user in the state table, removed in the same step.
- Audit rows and session rows for the test users. Audit rows are append-only by design and stay until they
  expire.

The run never changes a Lambda configuration, a guardrail, an IAM policy of the hub or a quota. With a spoke demo stack it can update the `ExternalId` parameter of that stack, which is the trust condition of the spoke role; `--no-update-spoke` prevents that.

### AWS permissions for the operator running it

`cloudformation:DescribeStacks`, `ListStackResources` and (unless `--no-update-spoke`) `UpdateStack` on the spoke
stack; `cognito-idp:AdminCreateUser`, `AdminSetUserPassword`, `AdminAddUserToGroup`, `AdminInitiateAuth`,
`AdminDeleteUser` and, for the fallback, `CreateUserPoolClient`, `DeleteUserPoolClient`; `dynamodb:GetItem`,
`PutItem`, `DeleteItem` on the state table and `Query` on the audit table's `corr` index, plus `DescribeTable`
and `DescribeContinuousBackups`; `s3:ListBucket`, `GetObject`, `GetObjectRetention`,
`GetBucketObjectLockConfiguration`, `GetBucketVersioning` on the archive bucket; `iam:SimulatePrincipalPolicy`
on the agent role; `bedrock:GetGuardrail`; `lambda:GetFunctionConfiguration`; `logs:DescribeLogGroups`,
`FilterLogEvents`; `servicequotas:ListRequestedServiceQuotaChangeHistoryByQuota`; `ssm:GetParameter` on
`/service-quota-agent/<stack>/accounts/*`; `cloudtrail:LookupEvents`; `sqs:CreateQueue`, `SetQueueAttributes`,
`GetQueueAttributes`, `ReceiveMessage`, `DeleteQueue`; `sns:Subscribe`, `Unsubscribe`; `sts:GetCallerIdentity`. For the model group:
`lambda:InvokeFunction` on the agent and scanner functions (the model probe, whose actor is `system:model-probe`),
`iam:SimulatePrincipalPolicy` on the agent and scanner roles, `cloudwatch:ListMetrics`, and `cloudformation:DescribeStacks` for the
stack parameters.
Use a role for a non-production or demo account that grants these; the run is not meant for a production
account that holds real customer users.

### Report

`verify-report-<stack>.json` (or `--json`) holds one entry per check with `status`, `detail`, `evidence` and the
duration, and a summary. Tokens and passwords are never written. The hub account is shown as its last four
digits. Keep the report with the deployment record; `docs/DEMO.md` lists which entries to show.

## Measure cost

```bash
python scripts/measure_cost.py --stack service-quota-agent --region us-east-1 \
  --start 2026-10-09T07:30:00Z --end 2026-10-09T07:50:00Z --questions 4 --guardrail --json cost.json
```

Without `--model-id` the script reads the stack output `EffectiveModelId` (else the default `global.anthropic.claude-sonnet-4-6`).
A model that `pricing.json` does not list needs `--price-in` and `--price-out` (USD per million tokens, from the Amazon Bedrock pricing
page; `--price-cache-read` and `--price-cache-write` are optional and default to 0.1 and 1.25 times the input price), or
`--tokens-only`, which prints tokens and "price not set". No price is ever invented. A cache metric that CloudWatch holds no
datapoint for counts as 0 and is reported. One table of `docs/COST_ESTIMATE.md` (section 9.2) comes from here, and two more commands
print the Assumed figures of section 10:

```bash
python scripts/measure_cost.py --print-model-classes      # section 9.2: token usage and cost by model class
python scripts/measure_cost.py --scale --accounts 1000 --regions 3 [--schedule "rate(12 hours)"]   # the Assumed cost of reading usage metrics
python scripts/measure_cost.py --print-scale-table        # the Assumed fleet sizes at the default schedule (section 10 quotes the figures for 100 and 1,000 accounts)
```

`--scale` keeps two figures apart: what would be paid if every scan completed, and what is paid today, which run capacity caps.
Every number it prints is Assumed (`pricing.json scale.assumed`) until a live measurement replaces it.

Run a window in which only your test questions used the model. Every caller of a model id shares one
CloudWatch series, so a busy window overstates the cost per question. The script prints tokens per question,
Bedrock, Lambda and Guardrail cost per question, and a monthly projection at several volumes. Dollar figures
are tokens times list price, not a bill. See [docs/COST.md](../docs/COST.md) for the method and its limits.

Reference measurement of the default build, recorded in `pricing.json` (`measured.default_build`): 2026-10-15, 08:11 to 08:13 UTC,
a stack deployed on 2026-10-14, 5 demo questions in one session, 9 model calls (1.8 per question), prompt caching on and
warm, global profile. Per question it read 3,218 input, 12,035 cache-read, 0 cache-write and 403 output tokens: 0.0193 USD of
Bedrock and 0.000106 USD of Lambda at Sonnet 4.6 global-profile list prices (the cache prices are in `pricing.json`), and 76
Guardrail text units through each of two policies in the window (0.0038 USD a question). The agent code changed after that deployment only in
comments, the version string, a printed command, a greeting and one sentence of a tool description; the system prompt did not change.
The first question after the prompt cache expired is Modelled for an average question: its first model call writes the cached prompt
prefix (`cache_prefix_tokens` of `measured.default_build`, 6,686 tokens) at the cache-write price instead of reading it at the
cache-read price. One such question was also measured (`measured.cold_question`, 0.0391 USD all in): a light question, so it costs less
than the Modelled average, and a cross-check of the arithmetic, not a price input.
Edit `pricing.json` when prices change; the file records the date and source of each figure.

The monthly projection adds the fixed monthly cost. It is not a constant in the script: it is the sum of the `fixed` lines of
`pricing.json` (item, quantity, unit price, monthly USD, source URL and date read for each), counted from the synthesized
template. `python scripts/measure_cost.py --print-fixed` prints those lines and both totals without any AWS access;
`--free-tier` projects with the fixed cost of a clean account with free tiers, and `--fixed-monthly <usd>` overrides it. The fleet scan lines are priced at the `FleetScanSchedule` default (`fixed.schedule`: every 3 hours, 240 scans a month), with the other cadences listed beside it; a test fails if the file and the stack parameter disagree. A Jest
test fails when the template no longer has the resource counts the table was built from, so recount and edit the data file
then; `scripts/tests/test_cost_documents.py` fails when `docs/COST_ESTIMATE.md` or `docs/COST.md` quote a different total, a different
model-class table or different scale figures.

## Browser walk-through

```bash
pip install playwright==1.63.0 && playwright install chromium
python scripts/e2e_browser.py --stack service-quota-agent --region us-east-1 --headed
```

The walk-through has nine steps: sign in, run a pipeline, ask a chat question, runs survive a reload, recover from an expired token, open
the Workloads page (a viewer sees no Create button), create a workload (an approver), scan the workload, and the dashboard survives a reload.
It creates a viewer and an approver and one workload, and removes them again. Failure screenshots go to `e2e-screenshots/`. The script's page
labels are constants at the top of the file; change them if you rename a button.

## Unit tests

```bash
pip install pytest==9.1.1 moto==5.2.3 boto3==1.43.109 requests==2.34.2 pyyaml==6.0.3
python -m pytest scripts/tests -q
```

The documentation tests (`test_published_docs.py`, `test_cost_documents.py`, `test_security_scope.py`) check the documents of this solution against the
code. They read the tree that contains `scripts/`; set `QS_REPO_ROOT` to another checkout to run them against that one.
`test_org_template.py` evaluates the spoke and organization onboarding templates with the parameter values under test (it needs PyYAML).
