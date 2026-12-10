# Threat Model

Guidance for SageMaker AI Container Support Lifecycle on AWS

Records the security risks this Guidance introduces and their mitigations: scope, trust
boundaries, data classification, a STRIDE (spoofing, tampering, repudiation, information
disclosure, denial of service, elevation of privilege) enumeration mapped to the shipped
controls, and residual operator responsibilities.

## 1. Scope

**In scope:** the collector Lambda, the resolver and classifier, the AWS Identity and Access
Management (IAM) roles (hub execution role + cross-account spoke role), the infrastructure as
code (IaC), and the CloudWatch, Amazon Simple Notification Service (Amazon SNS), and inventory
surface. For the organization-wide stack (`template-organization.yaml`), also the AWS Step
Functions state machine, the discovery, worker, and aggregator functions, the AWS Organizations
read access, and the private results bucket. For the optional data refresh, the refresh function
and its data bucket.

**Out of scope:** the AWS control plane (Lambda, SageMaker AI, CloudWatch, EventBridge,
SNS). Report those to AWS Security (see the repository's `SECURITY.md`).

**Deployment model:** a reference implementation that runs in the customer's own
account(s). Single-account, or hub-and-spoke across an AWS Organization.

## 2. Trust boundaries

| # | Boundary | Control |
|---|----------|---------|
| TB1 | EventBridge schedule → collector Lambda | AWS-managed invocation; no inbound network surface (no function URL, API Gateway, or other trigger) |
| TB2 | Collector Lambda → SageMaker (same account) | Least-privilege read-only IAM (list/describe only) |
| TB3 | Collector Lambda → member account (cross-account) | `sts:AssumeRole` into the spoke role, gated by `sts:ExternalId`; target ARN must match `AllowedSpokeRoleArnPattern`; spoke grants only read actions |
| TB4 | Collector Lambda → CloudWatch / SNS / SQS / DynamoDB | Scoped writes: `PutMetricData` conditioned to the `SageMaker/ContainerEOL` namespace; `Publish` to one topic ARN; `SendMessage` to one DLQ ARN; item ops to one state table |
| TB5 | Inventory output (optional HTML report and CSV file in a private Amazon S3 bucket) | Disabled by default; when enabled, S3 Block Public Access on, bucket-owner-enforced (no ACLs), KMS encryption, TLS-only bucket policy, and not served anywhere. Set `EnableAccessLogging` to write S3 server access logs for each bucket to a dedicated log bucket (Block Public Access, TLS-only, SSE-S3, expiring), which lets you see who read or changed the objects. Serving it to any audience must go through an authentication gate first |
| TB6 | Refresh function → public data source (optional, `EnableDataRefresh`) | HTTPS only, one allowed host, no redirects, 2 MB cap; the file is validated before it is stored and again when the scanner reads it; the function can write only the one data object |
| TB7 | Discovery function → AWS Organizations (organization stack) | `organizations:ListAccounts`, `ListAccountsForParent`, and `ListOrganizationalUnitsForParent` only, which return account and unit IDs and have no resource-level scoping; the call works only from the management account or a delegated administrator; `OrgOuId` limits discovery to one organizational unit and every unit nested under it |
| TB8 | EventBridge schedule → Step Functions state machine → discovery, worker, and aggregator functions | The schedule is the only trigger the template creates. The state machine role can invoke only those three functions, read the results bucket, and start child executions of its own state machine. Starting an execution by hand needs `states:StartExecution` in your account |
| TB9 | Discovery and worker functions → results bucket → state machine and aggregator | One private bucket holds the per-run target list and one result object per target. Block Public Access on, bucket-owner-enforced, KMS encryption, TLS-only policy, versioned, objects expire after 30 days. Only the discovery, worker, aggregator, and state machine roles are granted access |

## 3. Data and classification

| Data | Classification | Handling |
|------|----------------|----------|
| Container image URIs, endpoint/model/cluster names, account IDs | Customer operational metadata | Read-only; used in-memory; surfaced only in the inventory the customer owns |
| Bundled AWS Deep Learning Containers (DLC) `available_images` metadata | AWS-published, public | Shipped with a snapshot date; staleness guard in the resolver |
| `DaysToEOL` metric values | Customer operational metadata | Written only to the customer's own CloudWatch namespace |
| AWS account IDs listed by AWS Organizations (organization stack) | Customer operational metadata | Read by the discovery function; written to the results bucket as the run's target list; no account names, email addresses, or tags are requested |
| Per-run target list and per-target result objects (organization stack) | Customer operational metadata (account IDs, Regions, image URIs, endpoint names) | Private results bucket; expire after 30 days; read only by the state machine and the aggregator |
| Refreshed End of Patch data file (optional) | AWS-published, public | Stored in a private bucket; read only by the scanner functions; validated on write and on read |

No customer content, personally identifiable information (PII), protected health information
(PHI), or regulated data is read or stored.

## 4. Assets

- The accuracy/integrity of the EOP verdict (a false "supported" on a past-EOP container
  is the worst failure mode).
- The cross-account spoke role (trust-boundary asset — must enforce ExternalId).
- The inventory output (customer operational metadata — must stay private).
- CloudWatch spend (metric-cardinality cost asset).
- The run's result objects between the worker and the aggregator (a changed object changes the
  verdicts, alerts, and metrics for that run).
- The list of accounts and Regions that the run covers (a missing target is a silent gap).

## 5. STRIDE

| Threat | Vector | Mitigation | Where |
|--------|--------|------------|-------|
| Spoofing | Unauthorized invocation of the collector, or a forged/unintended spoke role being assumed (confused deputy) | Collector runs only on an EventBridge schedule — no function URL, API Gateway, or other inbound trigger. Cross-account assume requires a matching `sts:ExternalId` and the target ARN must match `AllowedSpokeRoleArnPattern`, enforced in the IAM policy and re-checked in code | `CollectorFunction` (Schedule event only); `CollectorRole` AssumeSpokeRoles statement; `targets.resolve_targets` / `is_spoke_arn_allowed` |
| Tampering | Stale or forged bundled DLC release metadata yields a wrong verdict (worst case a false `SUPPORTED` on a past-EOP image) | Metadata ships with a snapshot date; when older than `MetadataMaxAgeDays`, affected images classify `UNKNOWN`, never `SUPPORTED` (fail-safe), and one email tells you the data is out of date. While the data is out of date a past-EOP image is not flagged, which is why the email exists. Resolver, scanner, and classifier are pure and fully unit-tested | `eol/scanner.py` (`scan_image`) → `eol/resolver.py` (`days_to_eol` staleness guard) → `eol/classifier.py` (`None` → `UNKNOWN`); `MetadataMaxAgeDays` parameter |
| Tampering | The refreshed data file is replaced at its source or in transit, so verdicts change (worst case a false `SUPPORTED`) | Download over HTTPS from one allowed host with no redirects; schema, date, framework, and registry checks before storing and again on read, including limits on how far a date that the bundled data already holds may move later (180 days for an End of Patch date, 30 days for a release date) and on how long a support window may be; a registry account cannot change without a new release; snapshot date is copied, never re-stamped, so unmaintained data still expires; any failure falls back to the bundled data and raises an alarm. A plausible but wrong file from a compromised source is a residual risk, mainly for versions the bundled data does not list yet: use your own `DataSourceUrl` fork to review changes | `eol/remote_data.py` (`validate`, `fetch`, `refresh`, `load_current_metadata`); `DataBucketPolicy`; `DataRefreshRole` |
| Repudiation | An alert is lost, or the stored state says an alert was sent when it was not | The new band state is written only after the alert is published, so a failed publish is retried on the next run (an alert can repeat, but it is not lost). The alert topic is the only channel, and the alarms use the same topic. If the topic is deleted or its key policy no longer allows the function, the publish fails and the run fails, and the alarms cannot reach you either, so check the failed-run metrics and the dead-letter queue if alerts stop | `collector/alerts.py` (`process_alerts`); `DlqDepthAlarm` |
| Repudiation | A run or verdict cannot be traced or audited | Per-target failures and a run summary (targets succeeded/failed, images scanned) are logged to the collector's own CloudWatch Logs group; each verdict record carries a full audit trail (framework, version, release/End of Patch/metadata-snapshot dates, band) surfaced via the metrics and the inventory report | `collector/handler.py` (logging); `eol/scanner.py` (per-image audit record) |
| Information disclosure | The inventory (image URIs, account IDs, endpoint/model names — customer operational metadata) is exposed, or operational data leaves the customer's accounts | Inventory disabled by default; when enabled, the bucket has Block Public Access, bucket-owner-enforced, KMS encryption, and a TLS-only policy, and is not served; the writer sets no ACL or public grant and HTML-escapes every cell; serving requires an auth gate first. Metrics and alerts go only to the customer's own CloudWatch namespace and SNS topic — no data leaves the account(s) | TB5; `InventoryBucket` / `InventoryBucketPolicy`; `inventory.write_report` / `render_html` |
| Denial of service | SageMaker/STS throttling or a runaway cross-account fan-out stalls or floods the run | SDK retries with exponential backoff + jitter (`RetryMode`, `MaxRetryAttempts`); parallelism bounded by `MaxConcurrentTargets` (1–32); Lambda `ReservedConcurrentExecutions: 2`; per-target partial failures are tolerated and surfaced via a `FailedTargets` metric; whole-run failures go to an SSE SQS dead-letter queue with a depth alarm | `targets.retry_config`; `CollectorFunction`; `CollectorDlq` / `DlqDepthAlarm`; `collector/handler.py` |
| Spoofing | Someone other than the schedule starts the organization stack's state machine, or invokes a worker with a crafted target | The template adds no other trigger and no function URL. Starting an execution or invoking a function directly needs IAM permission in your account (`states:StartExecution`, `lambda:InvokeFunction`). A crafted target cannot widen access: the worker assumes only roles that match `AllowedSpokeRoleArnPattern`, with the ExternalId. An extra run produces an extra report and extra metric datapoints; the stored band state means it does not repeat an alert | `ScanStateMachine` (Schedule event only); `WorkerFunction` `AssumeSpokeRoles` statement; `targets.is_spoke_arn_allowed` |
| Tampering | A principal with write access to the results bucket changes a result object between the worker and the aggregator, for example to turn a past-EOP container into a supported one | The bucket is private and grants access only to the discovery, worker, aggregator, and state machine roles. Versioning keeps the replaced object. There is no checksum or signature on the objects, so an administrator or any principal you add to the bucket policy can change a result. Treat write access to the bucket as write access to the verdicts | `ResultsBucket` / `ResultsBucketPolicy`; `orchestrator.worker`; `orchestrator.aggregate` |
| Repudiation | An account or Region is skipped, or a scan cannot be attributed to the role that ran it | The state machine keeps the full execution history for every target. Each cross-account call uses the session name `sagemaker-container-eol`, which AWS CloudTrail records in the spoke account. A target that cannot be scanned is counted in the `FailedTargets` metric, which has an alarm. A target that is never listed is not detected: discovery lists active accounts only, and with `OrgOuId` set it lists only that unit and the units under it | `ScanStateMachine`; `targets.sagemaker_client_for`; `FailedTargetsAlarm` |
| Information disclosure | The target list and result objects (account IDs, Regions, image URIs, endpoint names), the AWS Organizations account list, or the ExternalId are exposed | Results bucket: Block Public Access, bucket-owner-enforced, KMS encryption, TLS-only, objects expire after 30 days, not served. The discovery function keeps account IDs only and discards the account names and email addresses that the list call returns. The ExternalId is a confused-deputy control, not a secret: it is stored as a Lambda environment variable that anyone with `lambda:GetFunctionConfiguration` can read, and it grants nothing without the hub role, because the spoke trust policy names the hub role as the only principal. The stack creates the Lambda log groups and expires their logs after `LogRetentionDays` (365 by default), so lower the value to fit your policy | `ResultsBucket` / `ResultsBucketPolicy`; `DiscoveryFunction`; `deployment/spoke-role.yaml` trust policy |
| Denial of service | A very large organization, or a failing fan-out, exhausts concurrency, exceeds Step Functions limits, or hides a failed run | `MaxConcurrency` bounds the Distributed Map, and the worker reserves exactly that much Lambda concurrency, so the scan cannot take more of the account quota (the reservation also has to fit in the quota, or the stack fails to deploy). Each worker call retries throttling and service errors with backoff. `ToleratedFailurePercentage` fails the run when too many targets crash. The state machine result keeps only a one-field summary per target, so the output stays under the 256 KB state limit. `RunFailedAlarm`, `FailedTargetsAlarm`, and `DlqDepthAlarm` report failures. `MissedRunAlarm` reports a run that never starts, for example when the schedule is disabled, after `MissedRunAlarmDays` days without a run (it can ring once right after a deploy, until the first run completes) | `ScanStateMachine`; `WorkerFunction` reserved concurrency; `RunFailedAlarm`; `FailedTargetsAlarm`; `MissedRunAlarm`; `FanoutDlq` / `DlqDepthAlarm` |
| Elevation of privilege | The organization stack's roles reach more accounts or data than a read-only scan needs | The discovery role can only list accounts and write the target list. The worker role has the same SageMaker read-only actions as the single-account stack and can assume only roles that match `AllowedSpokeRoleArnPattern`. The default pattern (`arn:aws:iam::*:role/eol-scanner-spoke`) names any account, so set it to your member account IDs when you can; the spoke trust policy and ExternalId still have to match, and the spoke role's optional `OrganizationId` parameter adds an `aws:PrincipalOrgID` condition to that trust. Deploying the stack in the management account gives the scan code that account's blast radius, so use a delegated administrator account when you can | `DiscoveryFunction` and `WorkerFunction` policies; `AllowedSpokeRoleArnPattern` parameter; `deployment/spoke-role.yaml` |
| Elevation of privilege | An over-broad hub or spoke role, or a confused-deputy assume, grants more than read-only | Hub role is least-privilege: SageMaker list/describe only (`Resource: "*"` because these APIs do not support resource-level scoping), every write scoped — `PutMetricData` conditioned to the `SageMaker/ContainerEOL` namespace, `Publish` to one topic ARN, `SendMessage` to one DLQ, DynamoDB to the one state table, S3 `PutObject` to the one bucket, and assume limited to `AllowedSpokeRoleArnPattern`. The spoke role grants only SageMaker read and trusts the hub role ARN with a required `sts:ExternalId` | `CollectorRole` inline policy; `deployment/spoke-role.yaml` / `iam/spoke-role.json` trust + permissions |

## 6. Residual operator responsibilities

- Refresh the bundled DLC metadata on the documented cadence.
- Decide the CloudWatch metric strategy for their fleet size (cost).
- Keep the inventory output private, or place an authentication gate in front of it before
  serving it to any audience.
- Scope and deploy the spoke role (with ExternalId) only to intended member accounts, and narrow
  `AllowedSpokeRoleArnPattern` from the default account wildcard to your member account IDs.
- For the organization stack, choose where it runs. The management account works, but a delegated
  administrator account keeps scan code out of the management account.
- Set `LogRetentionDays` to fit your policy, delete the `/aws/lambda/eol-scanner-*` log groups that an earlier version created, and restrict who can write to the results bucket.
- Treat the data source as a trust decision. The refresh checks the file's shape, dates, and registry accounts, and it limits how far a
  date that the bundled data already holds can move later. A new framework version has no earlier value to compare with, so a changed
  source could still misdate it. Point `DataSourceUrl` at a fork you review.
- Keep `MissedRunAlarmDays` in step with your schedule. The alarm treats days without a run as a
  breach, so a schedule slower than the setting rings it.
- Subscribe to the alert topic and confirm the subscription. The data-out-of-date email, the alerts,
  and every alarm use it.

## 7. Disclaimer

Non-production reference content under MIT-0. Work with your own security and legal teams
to meet your organizational requirements before deploying.
