# Permissions: the IAM permissions of every role and template

This page lists what each identity in a Multi-Account Quota Agent deployment is allowed to do and why. The statement ids (`Sid`) in the first column of every table equal the ids in `source/resources/lib/*.ts` and `spoke/*.yaml`, and a test compares the two in both directions, so the page cannot drift from the code ([SECURITY_SCOPE.md](SECURITY_SCOPE.md)).

By default no statement in the spoke and organization templates is a write action. The reads are not limited to quota data: the spoke role also reads resource inventory metadata for the what-if tool, and the fleet rollout leaves out Logs Insights and CloudTrail reads unless you enable them. The only write permission in the whole solution outside its own tables and parameters is the quota increase statement, which exists only when you deploy with `AllowQuotaIncrease=true`.

| Identity | Where | Summary | Details |
|---|---|---|---|
| Deployer | the account that deploys | creates the stack and its IAM roles | [Deployer and verifier](#deployer-and-verifier) |
| Hub agent role | hub account | serves the API: reads quotas, writes audit, assumes spoke roles, calls Amazon Bedrock | [Hub agent role](#hub-agent-role) |
| Hub scanner role | hub account | runs the scheduled scan and the organization sync | [Hub scanner role](#hub-scanner-role) |
| Spoke role | every account you read | read-only, trusts the two hub roles | [Spoke role](#spoke-role) |
| Organization reader role | management account or delegated administrator | read-only view of the organization | [Organization reader role](#organization-reader-role) |
| StackSet roles | member accounts | created by CloudFormation to roll out the spoke role | [StackSet service-managed roles](#stackset-service-managed-roles) |

## Deployer and verifier

**The person who deploys the hub** needs to create or update resources of these services: CloudFormation, IAM (roles and managed policies), Lambda, API Gateway, CloudFront, AWS WAF, Amazon Cognito, DynamoDB, S3, KMS, SNS, SQS, EventBridge, CloudWatch, Systems Manager Parameter Store, AWS Budgets and Amazon Bedrock guardrails. The CDK bootstrap roles can carry out the deployment; the account must be bootstrapped once.

**The person who deploys the organization stack** needs `cloudformation:*StackSet*` actions, `iam:CreateRole` and `iam:PutRolePolicy` for the reader role, and `CAPABILITY_NAMED_IAM`. Activating trusted access for CloudFormation StackSets needs an administrator of the management account ([ORGANIZATIONS.md](ORGANIZATIONS.md)). A delegated administrator for StackSets has full deploy rights across the organization.

**The verification script** (`scripts/verify_deployment.py`) is meant for a non-production or demo account. It needs read access to the stack and its resources, `iam:SimulatePrincipalPolicy` on the two hub roles, Cognito admin calls for throw-away users, `cloudwatch:ListMetrics`, and `lambda:InvokeFunction` on the agent and scanner functions for the model probe, whose actor is `system:model-probe` and has no group. The full list is in `scripts/README.md`.

## Hub agent role

The role `AgentRole` of the agent function. Managed policies: `AWSLambdaBasicExecutionRole` and `AWSXRayDaemonWriteAccess`. The table lists the statements of the role.

| Sid | Actions | Resources | Conditions | Why |
|---|---|---|---|---|
| `AuditAppendOnly` | `dynamodb:PutItem`, `GetItem`, `Query` | audit table and its indexes | none | Write and read audit records. |
| `AuditNeverModified` | Deny `dynamodb:UpdateItem`, `DeleteItem`, `BatchWriteItem` | audit table and its indexes | none | An explicit deny wins over any allow: the application roles cannot change audit records. |
| `StateTable` | `dynamodb:GetItem`, `BatchGetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query` | state table | none | Sessions, usage caps, the account registry, organizations, workloads, snapshots, caches. No `Scan` and no `BatchWriteItem`. |
| `ServiceQuotasRead` | `servicequotas:GetServiceQuota`, `GetAWSDefaultServiceQuota`, `ListServiceQuotas`, `ListServices`, `ListRequestedServiceQuotaChangeHistory`, `ListRequestedServiceQuotaChangeHistoryByQuota`, `GetRequestedServiceQuotaChange` | `*` | none | Read quotas of the hub account. |
| `CloudWatchReadMetricsResourceWildcardRequiredByAwsApi` | `cloudwatch:GetMetricStatistics`, `GetMetricData`, `ListMetrics` | `*` | none | Read usage metrics. These CloudWatch actions do not support resource-level permissions. |
| `BedrockInvokeChatModel` | `bedrock:InvokeModel`, `InvokeModelWithResponseStream` | `arn:aws:bedrock:<Region>::foundation-model/<ModelId>` and `arn:aws:bedrock:<Region>:<account>:inference-profile/<ModelId>` | none | Call the chat model. One of the two ARNs matches the id you set; the other is harmless. Converse and ConverseStream are authorized by these actions. |
| `BedrockInvokeChatModelRouted` | the same two actions | `arn:aws:bedrock:*::foundation-model/*` and `arn:aws:bedrock:::foundation-model/*` | `ArnLike` `bedrock:InferenceProfileArn` = `arn:aws:bedrock:<Region>:*:inference-profile/<ModelId>` | Let an inference profile reach the foundation models in its destination Regions. The condition pins the wildcard to one profile id in the stack Region. |
| `BedrockInvokeScanModel` | as `BedrockInvokeChatModel` | for the scan model id (`ProactiveModelId`, else `ModelId`) | none | Call the scan and event model. |
| `BedrockInvokeScanModelRouted` | as `BedrockInvokeChatModelRouted` | for the scan model id | as above | As above, for the scan model. |
| `BedrockGuardrail` | `bedrock:ApplyGuardrail`, `GetGuardrail` | the guardrail of the stack | none | Apply the guardrail (content filters and sensitive-information rules). |
| `AssumeSpokeRoles` | `sts:AssumeRole`, `sts:TagSession` | `arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole`, or one ARN per id of `AllowedSpokeAccountIds` | none | Read other accounts. When `AllowedOrganizationIds` is set the role-name wildcard applies and Multi-Account Quota Agent enforces both allow-lists (see below). |
| `AssumeOrgReaderRole` | `sts:AssumeRole`, `sts:TagSession` | `arn:aws:iam::*:role/MultiAccountQuotaAgentOrgReaderRole` | none | Assume the organization reader role. Exists only when `AllowedOrganizationIds` is set (separate managed policy). |
| `OrganizationsReadInHubAccount` | `organizations:DescribeOrganization`, `ListRoots`, `ListOrganizationalUnitsForParent`, `DescribeOrganizationalUnit`, `ListAccounts`, `ListAccountsForParent` | `*` | none | Hub-direct discovery when the hub is the management account or a delegated administrator. Exists only when `AllowedOrganizationIds` is set. Whether these actions support resource-level scoping is not verified, so the resource is `*` as in the AWS example. |
| `ReadStackParameters` | `ssm:GetParameter` | parameters under `/multi-account-quota-agent/<stack>/` | none | Read the external ids. |
| `DecryptStackParametersThroughSsm` | `kms:Decrypt` | keys of the account in the stack Region | `kms:ViaService` = `ssm.<Region>.amazonaws.com` | Decrypt SecureString parameters only through SSM. |
| `ManageAccountParameters` | `ssm:PutParameter`, `DeleteParameter` | parameters under `/multi-account-quota-agent/<stack>/accounts/` | none | Store and delete the external id of an account or an organization. |
| `EncryptAccountParametersThroughSsm` | `kms:Encrypt`, `GenerateDataKey` | keys of the account in the stack Region | `kms:ViaService` = `ssm.<Region>.amazonaws.com` | Encrypt those parameters. |
| `StartFleetScan` | `lambda:InvokeFunction` | the scanner function | none | `POST /fleet/scan` starts the scanner. |
| `StartOrganizationSync` | `lambda:InvokeFunction` | the OrgSync function | none | `POST /organizations/{org_id}/sync` starts the sync. |
| `Ec2InstanceTypeLookupResourceWildcardRequiredByAwsApi` | `ec2:DescribeInstanceTypes` | `*` | none | The what-if tool resolves instance types to vCPUs. |
| `CloudTrailLookup` | `cloudtrail:LookupEvents` | `*` | none | Correlate usage spikes with events. |
| `TrustedAdvisorRead` | `support:DescribeTrustedAdvisorChecks`, `DescribeTrustedAdvisorCheckResult` | `*` | none | Read service limit checks when your support plan allows the AWS Support API. |
| `ThrottleEventQueries` | `logs:DescribeLogGroups`, `StartQuery`, `GetQueryResults`, `StopQuery` | log groups of the account in the stack Region | none | Find throttling events. These actions start and stop queries and change no resource. |
| `RequestServiceQuotaIncreaseInStackRegion` | `servicequotas:RequestServiceQuotaIncrease` | quotas of the account in the stack Region (`arn:<partition>:servicequotas:<Region>:<account>:*/*`) | `aws:RequestedRegion` = the stack Region | Only when the stack is deployed with `AllowQuotaIncrease=true`. The action supports resource-level permissions on the `quota` resource type, so the service code and quota code are the only wildcards; the tool requests an increase for any quota an approver chooses. |

Also attached without a statement id: publish to the alert topic, and the use of the keys that encrypt the logs and the topic.

**Why the managed policies.** The Bedrock statements are derived from the two parameter values without parsing them, and the organization statements are separate managed policies attached only when organizations are enabled, so the inline policy of the role stays below 7,000 characters in a template test (below 8,500 with 25 account ids expanded), and each managed policy below 5,000 characters. IAM limits the inline policies of a role to 10,240 characters together ([IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html)).

**Organizations and the allow-lists.** An organization id cannot be written into an IAM resource ARN. With `AllowedOrganizationIds` set, the hub roles may therefore assume the role name `MultiAccountQuotaAgentSpokeRole` in any account, and the agent itself enforces `AllowedOrganizationIds` and `AllowedSpokeAccountIds` at read time. With organizations listed, `AllowedSpokeAccountIds` is enforced by Multi-Account Quota Agent, not by IAM. Keep the trust policy of each spoke role as the boundary.

## Hub scanner role

The role `ScannerRole` runs the scheduled scan and, as the same role, the OrgSync function. Spokes already trust it, so no third principal is needed. It has the statements below with the same ids and meaning as in the agent table; the differences:

| Sid | Difference from the agent role |
|---|---|
| `AuditAppendOnly`, `AuditNeverModified`, `StateTable`, `ServiceQuotasRead`, `CloudWatchReadMetricsResourceWildcardRequiredByAwsApi` | identical. |
| `BedrockInvokeScanModel`, `BedrockInvokeScanModelRouted` | the scan model only. The scanner cannot call the chat model unless it is the same id. |
| `BedrockGuardrail` | `bedrock:ApplyGuardrail` only. |
| `AssumeSpokeRoles`, `ReadStackParameters`, `DecryptStackParametersThroughSsm` | identical. The scanner reads external ids and cannot write them. |
| `AssumeOrgReaderRole`, `OrganizationsReadInHubAccount` | identical, only while `AllowedOrganizationIds` is set. |

The scanner has no `ManageAccountParameters`, no `StartFleetScan`, no `StartOrganizationSync` and no statement for quota increases. It can publish to the alert topic and send messages to its dead-letter queue.

## Audit exporter role

The role `ExporterRole` reads the audit stream and appends to the archive; nothing else.

| Sid | Actions | Resources | Why |
|---|---|---|---|
| `AppendToArchive` | `s3:PutObject` | objects under `audit/` in the archive bucket | Plain upload only: no retention, legal hold or tagging call that could change what Object Lock protects. |
| `UseArchiveKey` | `kms:GenerateDataKey`, `kms:Decrypt` | the archive key | Encrypt the archive objects. |

## Key policies

| Sid | Where | What it allows |
|---|---|---|
| `AllowCloudWatchLogs` | the logs key | The CloudWatch Logs service for log groups of this account and Region. |
| `AllowCloudWatchAlarmsToPublish` | the alerts key | CloudWatch alarms of this account to publish to the encrypted alert topic. |

## Alert topic policy

The alert topic enforces TLS, which makes CDK write a topic policy, and a topic policy replaces the SNS default policy that lets the owner account publish. The policy therefore holds two statements, and the Deny has no statement id of ours:

| Sid | Actions | Principal and conditions | Why |
|---|---|---|---|
| `AllowCloudWatchAlarmsToPublish` (on the topic) | `sns:Publish` | The CloudWatch service principal. `aws:SourceAccount` must equal this account and `aws:SourceArn` must match the alarms of this account and Region. | Without it no CloudWatch alarm of the stack could notify; the alarm history showed "Failed to execute action" until this statement existed. |

The Lambda roles publish through identity-based grants, which the Deny of non-TLS requests does not touch. AWS Budgets notifies e-mail subscribers directly and does not publish to the topic.

## Spoke role

`spoke/multi-account-quota-agent-spoke.template.yaml` creates one role, `MultiAccountQuotaAgentSpokeRole`. Its trust policy has two statements:

| Sid | Actions | Principal and conditions | Why |
|---|---|---|---|
| `AssumeWithExternalId` | `sts:AssumeRole` | The exact hub agent role ARN and, when you pass it, the hub scanner role ARN. `sts:ExternalId` must equal the external id and `aws:PrincipalAccount` the hub account. | Only the two hub roles, with the external id of the registration, can assume the role. |
| `AllowMultiAccountQuotaAgentSessionTags` | `sts:TagSession` | The same principals. `aws:PrincipalAccount` must equal the hub account and the tag keys must be `qs-actor` and `qs-correlation`. | Name the Multi-Account Quota Agent user in the CloudTrail of the spoke. The statement has no external id condition because STS evaluates that key only for `AssumeRole`. |

The fleet variant (`TrustMode=PrincipalArnCondition`, used by the organization template) changes the principal of both statements to the root of the hub account and requires the hub role ARNs through `ArnEquals` on `aws:PrincipalArn`. This is designed to keep working when a hub role is re-created, because AWS converts an exact role ARN in `Principal` to a role id when the policy is saved and does not convert ARNs in condition keys ([principal](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_principal.html)); re-creating a hub role was not tested. This shape is covered by an offline evaluator and was checked on AWS in part ([ORGANIZATIONS.md](ORGANIZATIONS.md), Security notes, says what ran).

Permissions of the role (inline policy `MultiAccountQuotaAgentReadOnly`):

| Sid | Actions | Resources | Why |
|---|---|---|---|
| `ServiceQuotasRead` | `servicequotas:Get*`, `servicequotas:List*` | `*` | Read quotas. |
| `CloudWatchRead` | `cloudwatch:GetMetricData`, `GetMetricStatistics`, `ListMetrics` | `*` | Read usage. |
| `ResourceCountsForWhatIf` | `ec2:DescribeInstances`, `DescribeInstanceTypes`, `DescribeVolumes`, `DescribeVpcs`, `DescribeSubnets`, `DescribeSecurityGroups`, `DescribeNetworkInterfaces`, `DescribeAddresses`, `DescribeNatGateways`, `DescribeInternetGateways`, `elasticloadbalancing:Describe*` | `*` | The what-if tool counts resources. Inventory metadata, not quota data. |
| `CloudTrailLookup` | `cloudtrail:LookupEvents` | `*` | Event correlation. Left out of the fleet rollout unless `EnableDiagnosticReads` is true. |
| `ThrottleEventQueries` | `logs:DescribeLogGroups`, `StartQuery`, `GetQueryResults`, `StopQuery` | `*` | Throttling events. Left out of the fleet rollout unless `EnableDiagnosticReads` is true. |
| `TrustedAdvisorServiceLimits` | `support:DescribeTrustedAdvisorChecks`, `DescribeTrustedAdvisorCheckResult` | `*` | When `EnableTrustedAdvisor` is true (default). |
| `RequestQuotaIncrease` | `servicequotas:RequestServiceQuotaIncrease` | quotas of the account (`arn:<partition>:servicequotas:*:<account>:*/*`); `aws:RequestedRegion` must be one of `IncreaseRegions` (the stack Region when it is empty) | Only when `AllowIncreaseRequests` is true (default false). The StackSet always passes false. The role is global, so the Region is limited by the condition and not by the ARN. |

## Organization reader role

`spoke/multi-account-quota-agent-org-onboarding.template.yaml` creates `MultiAccountQuotaAgentOrgReaderRole` in the account where you deploy it. Its trust policy is the fleet variant above, with the same two statements (`AssumeWithExternalId`, `AllowMultiAccountQuotaAgentSessionTags`). Its inline policy `MultiAccountQuotaAgentOrganizationsRead`:

| Sid | Actions | Resources | Why |
|---|---|---|---|
| `OrganizationsReadOnly` | `organizations:DescribeOrganization`, `ListRoots`, `ListOrganizationalUnitsForParent`, `DescribeOrganizationalUnit`, `ListAccounts`, `ListAccountsForParent` | `*` | List accounts, OUs and the root so the hub can import members. These are Organizations read actions that AWS lets a delegated administrator or a delegation policy hold. |

The account that holds this role, and so anyone who can assume it through the hub, can list every account, name and OU of the organization.

## StackSet service-managed roles

The onboarding stack creates a service-managed StackSet. With service-managed permissions CloudFormation creates the roles it needs itself: a service-linked role in the management account (activating trusted access created `AWSServiceRoleForCloudFormationStackSetsOrgAdmin` there) and the roles it needs in the target accounts, which you do not define. These roles are created by CloudFormation and are outside this solution's templates ([StackSets and Organizations](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-activate-trusted-access.html)). The StackSet deploys the spoke template with `CAPABILITY_NAMED_IAM`, so the person who creates the onboarding stack acknowledges that capability.

## Amazon Bedrock statements by id shape

| You set `ModelId` to | IAM evaluates |
|---|---|
| A foundation model id, for example `anthropic.claude-sonnet-4-6` | `BedrockInvokeChatModel` and `BedrockInvokeScanModel` (the foundation-model ARN in the stack Region). |
| A geography profile id, for example `eu.anthropic.claude-sonnet-4-6` | The profile ARN in `BedrockInvokeChatModel` and `BedrockInvokeScanModel`, and the foundation models in the destination Regions through `BedrockInvokeChatModelRouted` and `BedrockInvokeScanModelRouted` with the `bedrock:InferenceProfileArn` condition. AWS requires permission on the profile and on the foundation models in every destination Region ([geographic cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html)). |
| A global profile id, for example `global.anthropic.claude-sonnet-4-6` | The same, plus the Region-less foundation-model ARN `arn:aws:bedrock:::foundation-model/*` that a global profile needs ([global cross-Region inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html)). |

The condition key `bedrock:InferenceProfileArn` is populated when the foundation model is evaluated, not when the profile is. The account field is a wildcard because AWS pages print the ARN of a system-defined profile both with an account id and with an empty account field, and one `*` matches both without widening the statement beyond one profile id. Amazon Bedrock printed the ARN of the default global profile with the account id in five Regions, a policy simulation of `verify_deployment.py` accepted both forms of the profile ARN for the hub roles, and the model probe of the script made a real call with a tool that succeeded on a deployed stack with the default model in us-east-1. IAM does not report which form it evaluated in a real call, so the statements allow both. Inference profile ARNs and application inference profiles are not supported ([MODELS.md](MODELS.md)).

The statement ids are derived from `ModelId` and `ProactiveModelId` only; the template never parses an id.
