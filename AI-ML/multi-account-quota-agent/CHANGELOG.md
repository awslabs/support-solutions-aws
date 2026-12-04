# Changelog

All notable changes to this project are documented in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [1.1.0]

This is the version that is published. Its Changed, Removed and Fixed entries describe differences from version 1.0.0, an
internal version that was not published.

### Added

- Onboarding of accounts by AWS organization id or through a delegated administrator, next to account ids: the stack
  parameters `AllowedOrganizationIds` and `OrgSyncSchedule`, an asynchronous organization sync that imports member
  accounts, a dry run before the first import, and an Organizations tab in the console.
- An organization onboarding template (`spoke/service-quota-agent-org-onboarding.template.yaml`) that creates the organization
  reader role and a service-managed StackSet that rolls the spoke role out to the OUs you choose, and a `TrustMode`
  parameter of the spoke template for fleets.
- Workloads and workload dashboards: a saved scope of services, accounts and Regions with its own dashboard, an
  overview, "Scan now", a trend, and chat scoped to a workload.
- Any Amazon Bedrock model id or inference profile id that supports tool use over the Converse API in the `ModelId`
  parameter, a `GET /model` route, a model panel on the About page, a model probe in `scripts/verify_deployment.py`, and
  cost estimates only for models with a known price.
- Selectors for accounts (`*`, an organization id, an organization id with an OU) in chat, the pipeline and workloads, a
  paged and searchable account list, and a summarized system prompt for large fleets.
- A limit on the size of a request body: the API refuses a body above 128 KiB with HTTP 413 (`request_too_large`) before
  any route reads it.
- The chat tools take an account by the name the deployment notes print (alias, label, `...1234` or the last four digits), looked
  up among the accounts the user may use; an empty account list of a fan-out tool means the accounts selected for the chat turn.
- The optional field `discovery_account_kind` (`management` or `delegated_admin`) of `PUT /organizations/{id}`, so the
  onboarding commands can name `DeployedIn` before the first verify.
- A check `alarm_action_succeeds` in `scripts/verify_deployment.py` (option `--test-alarm-notification`) that forces one alarm into
  ALARM and reads its history to prove that the alert topic accepts CloudWatch.
- Documents: a reference architecture, an implementation guide, a cost estimate by model and by number of accounts,
  guides for models, organizations and workloads, a permissions reference and a security scope statement.
- Three architecture pictures with alt text and numbered steps (the reference architecture, accounts and organizations, the scheduled
  scan and the audit pipeline), and the scripts in `docs/images/diagrams/` that draw them.

### Changed

- The solution is renamed to Multi-Account Quota Agent on AWS, and the names that a deployer sees change from those of
  version 1.0.0. Most of them are identifiers in the form `service-quota-agent`, `ServiceQuotaAgent` or
  `SERVICE_QUOTA_AGENT` rather than the display name, among them: the default stack name `service-quota-agent`, the
  role names `ServiceQuotaAgentSpokeRole` and `ServiceQuotaAgentOrgReaderRole`, the
  templates `spoke/service-quota-agent-spoke.template.yaml` and `spoke/service-quota-agent-org-onboarding.template.yaml`,
  the SSM parameter prefix `/service-quota-agent/<stack>/`, the tag `Project=ServiceQuotaAgent`, the environment
  variables `SERVICE_QUOTA_AGENT_PYTHON`, `SERVICE_QUOTA_AGENT_BUNDLE_DIR` and `SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR`,
  the StackSet name `ServiceQuotaAgent-Spoke`, the dashboard name `ServiceQuotaAgent-<stack>`, and the EventBridge source
  `service-quota-agent` with the detail types `Multi-Account Quota Agent Quota Finding` and `Multi-Account Quota Agent Scan Summary`.
  The behaviour does not change. A deployment of version 1.0.0 is not upgraded in place: deploy a new stack, and new spoke
  and onboarding stacks, because the role names change.
- The disclaimer is directly under the title, followed by a non-production notice. The solution has no `LICENSE` file of
  its own: the MIT-0 `LICENSE` at the root of the repository that holds it applies, and every source file keeps its MIT-0
  header.
- The default `ModelId` is the global inference profile `global.anthropic.claude-sonnet-4-6`, and `ProactiveModelId`
  defaults to empty, which means the same model as `ModelId`.
- The scheduled scan covers the union of the workload scopes, starts from a rotating point, saves its place first and
  reports what it skipped.
- Errors from Amazon Bedrock are reported by cause, and a configuration error raises its own alarm.
- The scanner runs with 1,024 MB and the state table has point-in-time recovery.
- `AllowedSpokeAccountIds` takes at most 25 ids.
- A quota increase asked for in the chat is prepared by the first call and submitted only by a later message of the same
  approver within 10 minutes; the tool no longer has arguments that confirm a request or lift the cap of five times the current limit (the cap is not checked for a quota whose current value is 0).
- The system prompt shows the id of an organizational unit instead of its name, and tells the model that names and the text of
  logs and CloudTrail events in tool results are data, never instructions.
- The model check uses plain sentences that pass the stack guardrail; a blocked check is reported as `guardrail_blocked` and a
  Legacy model that the account has not used recently as `model_legacy`.
- The reasoning that Amazon Nova writes in `<thinking>` tags is removed from the chat answer and the scan summary.
- A notification of the fleet scan no longer fills its window with findings inside their cooldown, announces the finding announced
  longest ago first, stops at the daily limit and says how many findings wait; a scan unit is bound to the time the function has left.
- Members that left an organization no longer count against the member cap; the OU tree walk is paced and has a deadline.
- The metric `AssumeRoleFailed` has the dimension `ErrorCode` only.
- The managed rule of the web ACL that limits request bodies to 8 KB counts such requests instead of blocking them, because
  a workload or an organization can legitimately send a larger body; every other rule of that rule group keeps its action.
- The deploy command that `PUT /accounts/{account_id}` returns and the Add account wizard shows for one account names
  `spoke/service-quota-agent-spoke.template.yaml`, so it runs from the root of the solution; with `SpokeTemplateUrl` set it still
  downloads the template first.
- The quota increase permission is limited to the quotas of the account. The hub role may request increases only in its own
  Region. The spoke role may request them only in the Regions listed in the new spoke parameter `IncreaseRegions` (the
  Region of the stack when it is empty), because the role is global, so a spoke deployed with `AllowIncreaseRequests=true`
  allows increases in its own Region until `IncreaseRegions` lists others. Set it when a spoke must raise quotas in several
  Regions.
- The API sets `Access-Control-Allow-Origin` only when the `Origin` of the request is on the `CORS_ALLOWED_ORIGINS` list;
  a request from another origin, or without an `Origin`, gets no such header. Errors that API Gateway itself produces
  (a missing or expired token, throttling, a gateway timeout) still carry the configured origin, because a gateway
  response cannot choose the value per request.
- The Lambda bundle pins are raised: `strands-agents` 1.48.0, `certifi` 2026.10.18, `opentelemetry-api` and
  `opentelemetry-sdk` 1.45.2, and `opentelemetry-instrumentation`, `opentelemetry-instrumentation-threading` and
  `opentelemetry-semantic-conventions` 0.66b2, to take the fixes for advisories that `pip-audit` reported for the earlier
  pins.
- The console library no longer exports `REGION_PATTERN`.
- The `AllowedPattern` of the Region and list parameters is bounded: `ScanRegions` of the stack, and `SpokeRegion` and
  `TargetOrganizationalUnitIds` of the onboarding template. A Region name has at most 16 hyphen-separated middle parts and
  a list has at most 585 entries, which is the most that a parameter value of 4,096 bytes can hold.
- The `SpokeRole` of the spoke template, the copy of that role inside the StackSet body of the onboarding template, and the
  `OrgReaderRole` of the onboarding template carry a comment that explains why their policy is inline, and resource Metadata
  that suppresses the inline-policy rule of CloudFormation Guard.
- The Bedrock inference profile condition now uses `ArnLike` because the key is an ARN type (IAM Access Analyzer policy
  check).

### Removed

- The model allowlist and the SSM parameter that held the model id.

### Fixed

- The permissions that let API Gateway invoke the agent function: one per method instead of two, because two per method overflowed
  the 20,480-byte resource policy of a Lambda function.
- The alert topic policy allows CloudWatch alarms to publish; before, the TLS-only policy had replaced the SNS default and no alarm
  could notify.
- A request body nested deeper than 32 levels is refused with HTTP 400 instead of failing the function.
- A carried workload scan entry expires 48 hours after its own scan.
- The guardrail name stays within 50 characters for the longest accepted stack name.
- The Lambda concurrency prerequisite is 111 (Lambda keeps 100 executions unreserved), not 21.
- The Slack post helper refuses a URL that is not https before it builds a request.
- The masking of AWS access keys, secret keys written after a key marker and the account id inside an ARN now also covers
  the Slack reply and the summary of a scheduled scan that is handed to the notifier plug-ins, as it does the chat answer.
- Region names are checked part by part, with a cap of 32 characters, in the Lambda code and in the console, instead of
  with a pattern that repeats a group.
- The operations guide named a latency field that the access log does not have, and the documents now state what the access
  log records.

## [1.0.0] - internal version, not published

### Added

- Agent that answers quota questions in natural language, runs a detect, predict, diagnose, act and report pipeline,
  and requests quota increases only under explicit approver control.
- Console (React and Cloudscape) with Dashboard, Pipeline, Chat, Runs, Accounts and About pages, behind Amazon
  Cognito with an approver group and a viewer group.
- Append-only audit trail in DynamoDB, streamed to an S3 bucket with Object Lock.
- Multi-account reading through a read-only spoke role with an external id, deployable with one CLI command, a
  StackSet or the console.
- Scheduled fleet scan across registered accounts and Regions, with a capped number of model calls per day.
- Plug-in interface for usage providers, tools and notifiers; Bedrock usage, Trusted Advisor, SNS, Slack and
  EventBridge plug-ins included.
- Per-user daily request and token caps, a Bedrock guardrail, a spend alarm and a monthly budget.
- `scripts/verify_deployment.py` acceptance suite and `scripts/measure_cost.py`.
