# Security Scanning

How this Guidance is scanned for security issues, and the evidence produced for
review before any public release.

## Scanners

| Scanner | Scope | What it checks |
|---|---|---|
| `bandit` | `src/` (Python) | Static analysis for insecure Python patterns (SAST) |
| `pip-audit` | `requirements.txt` | Known CVEs in pinned dependencies |
| `checkov` | CloudFormation (`template.yaml`, `deployment/spoke-role.yaml`) | IaC security posture — public exposure, encryption, least-privilege |
| `detect-secrets` | whole tree | Hard-coded credentials / secrets |
| `git-secrets` | whole tree and git history | Access keys, secret keys, and account IDs. `.gitallowed` lists the placeholder and AWS-owned account IDs it allows |
| `cfn-guard` | the three templates, with `AWS::Serverless` resources expanded to CloudFormation | Policy-as-code checks from the public AWS CloudFormation Guard rules registry |

## How to run

```
make install      # installs the scanners (see requirements-dev.txt)
make security     # runs all four
```

Run `make security` before you open a pull request. Its output is the scan evidence.

## Tool versions
The scanners and test tools are pinned to exact versions in `requirements-dev.txt`, so a build cannot pick up a different or
compromised release. `tests/test_ci_pins.py` fails when a development dependency is not pinned. To update a tool, change the pin
and run `make ci` and `make security`.
## Remediation policy

- **High / Critical findings are remediated before merge.** A dependency CVE is
  fixed by bumping the pinned version; a code or IaC issue is fixed in place.
- **Intentional findings are documented, not silenced.** Where a check does not
  apply to this design, its ID is added to `.checkov.yaml` with a justification
  and recorded in the table below, referencing the control that makes it safe.
  No finding is skipped without a stated reason.
- **The baseline for secrets** is `.secrets.baseline`; new findings must be
  reviewed (and, if legitimate, the baseline updated) rather than ignored.

## Latest scan result

- `bandit`: no issues (`src/`).
- `pip-audit`: no known vulnerabilities.
- `detect-secrets`: no secrets outside the baseline.
- `checkov`: all checks pass across both deployment templates (`template.yaml`
  and `template-organization.yaml`); the checks that do not apply here are
  recorded as intentional skips below. All exposure-critical checks (S3 Block
  Public Access, the TLS-only bucket policy, and least-privilege IAM) pass and
  are never skipped.

## Documented skips

Each row ties an intentional checkov finding to its justification and the
control that makes it safe.

| Check ID | Resource | Why it is intentional |
|---|---|---|
| CKV_AWS_119 | `StateTable` (DynamoDB) | Holds only per-image band state (image key + band); no sensitive data. Default AWS-owned encryption is sufficient; a CMK adds key management and cost for no benefit. |
| CKV_AWS_117 | `CollectorFunction` (Lambda) | Calls only public AWS control-plane APIs; reaches no VPC resources. A VPC adds no security benefit (see `docs/threat-model.md` TB1/TB2). |
| CKV_AWS_173 | `CollectorFunction` (Lambda) | Env vars are non-secret config; ExternalId is a confused-deputy nonce passed as a NoEcho parameter, not a credential. Default env-var encryption is sufficient. |
| CKV_AWS_18 | `ResultsBucket`, `InventoryBucket` (S3, `template-organization.yaml`) | Server access logging is off by default and turns on with `EnableAccessLogging`. The buckets are private (Block Public Access on all four settings), owner-enforced, KMS-encrypted, TLS-only, and not served; results expire after 30 days. The check cannot see through the parameter, so the finding is suppressed on each bucket. |
| CKV_AWS_18 | `InventoryBucket` (S3, `template.yaml`), `DataBucket` (S3, both templates) | Server access logging is off by default and turns on with `EnableAccessLogging`. The buckets are private, owner-enforced, KMS-encrypted, TLS-only, and not served. The check cannot see through the parameter, so the finding is suppressed on each bucket. |
| CKV_AWS_18 | `AccessLogBucket` (S3, both templates) | The bucket is the destination for the access logs of the other buckets. Logging it to itself writes a log object for every log delivery. |
| CKV_AWS_145 | `AccessLogBucket` (S3, both templates) | S3 delivers server access logs only to a bucket encrypted with SSE-S3, so a KMS key cannot be used. The bucket is encrypted at rest with SSE-S3. |
| CKV_AWS_116 | `DataRefreshFunction` (Lambda, both templates) | No dead-letter queue. The weekly function raises on failure and the `eol-scanner-data-refresh-failed` alarm reports it. A queue would hold only the schedule event, and the next run retries. |

## CloudFormation Guard results
Running the full public rules registry reports the findings below. None is a defect in the templates:
each is a rule that does not apply, or a documented design choice.
| Rule | Resources | Why it is intentional |
|---|---|---|
| `CFN_NO_EXPLICIT_RESOURCE_NAMES` | Alarms, state table, roles | Fixed names keep alarms, logs, and the report location predictable. The trade-off is one stack per Region. |
| `DYNAMODB_TABLE_ENCRYPTED_KMS` | `StateTable` | The table is encrypted at rest with DynamoDB's own key and holds only an image key and a band. |
| `IAM_NO_INLINE_POLICY_CHECK` | Function, state machine, and spoke roles | Each role has one inline policy scoped to that role, so no shared managed policy can widen it. |
| `IAM_POLICYDOCUMENT_NO_WILDCARD_RESOURCE` | Collector, discovery, worker, aggregator, and spoke roles | `Resource: "*"` appears only where the API has no resource-level scoping: SageMaker `List*` and `Describe*`, AWS Organizations account listing, and `PutMetricData`, which a namespace condition limits. |
| `LAMBDA_DLQ_CHECK` | `DataRefreshFunction` | The weekly function raises on failure and an alarm reports it. |
| `LAMBDA_INSIDE_VPC` | All functions | The functions call only public AWS APIs and reach no VPC resource. |
| `LAMBDA_CONCURRENCY_CHECK` | `WorkerFunction` (organization template) | The reserved concurrency is set from the `MaxConcurrency` parameter (minimum 1). The rule cannot evaluate a parameter reference. |
| `S3_BUCKET_DEFAULT_LOCK_ENABLED`, `S3_BUCKET_REPLICATION_ENABLED` | All buckets | The buckets hold reports, run artifacts, and one public data file, all regenerated on each run. Object Lock and replication add cost and no protection here. |
| `S3_BUCKET_LOGGING_ENABLED` | All buckets | Documented skip above (`CKV_AWS_18`). Logging is on when you set `EnableAccessLogging`. |
| `CLOUDWATCH_LOG_GROUP_ENCRYPTED` | Function log groups | CloudWatch Logs encrypts log data at rest with a service-owned key. A customer managed key adds a monthly key charge and a key policy for the Logs service, and the logs hold only account IDs, Regions, and endpoint names. |
| `CW_LOGGROUP_RETENTION_PERIOD_CHECK` | Function log groups | The retention period is the `LogRetentionDays` parameter, which defaults to 365 days. The rule cannot evaluate a parameter reference. |
| `S3_DEFAULT_ENCRYPTION_KMS` | `AccessLogBucket` | Documented skip above (`CKV_AWS_145`). S3 delivers access logs only to an SSE-S3 bucket. |
| `S3_BUCKET_NO_PUBLIC_RW_ACL` | All buckets | The rule requires an `AccessControl` property. The buckets disable ACLs (`BucketOwnerEnforced`) and turn on Block Public Access, so no ACL exists to set. |
## Organization-wide fan-out template

`template-organization.yaml` (the v2 Step Functions Distributed Map deployment)
carries the same posture as the single-account template: reserved Lambda
concurrency on every function (the worker tracks the map's `MaxConcurrency`, the
single-shot functions are capped at 2), a dead-letter queue with a depth alarm,
point-in-time recovery on the state table, S3 versioning, and the TLS-only
bucket policy on both buckets.

## Notes

- The inventory report surface is private by default and is not served; see
  `docs/threat-model.md` (TB5) for the exposure controls. Serving it to any
  audience requires an authentication gate in front of it first.
- IAM uses `Resource: "*"` only for SageMaker `List*`/`Describe*` and
  `cloudwatch:PutMetricData`, which do not support resource-level permissions;
  `PutMetricData` is constrained by a namespace condition. See
  `docs/threat-model.md` (section 5).
