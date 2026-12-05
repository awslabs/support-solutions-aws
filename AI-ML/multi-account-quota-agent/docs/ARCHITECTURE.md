# Reference architecture

How Multi-Account Quota Agent is built, how a request, a scan and an organization import flow through it, where the data lives, which roles can do what, and where it stops scaling. The [README](../README.md) has the deployment steps; the other documents in this directory go deep on one subject each.

> **Sample content, not for production use without additional security testing.** Provided as is, with no warranty of workmanship or fitness for purpose, and no claim of compliance with any regulation or standard.

## Contents

- [At a glance](#at-a-glance)
- [Component architecture](#component-architecture)
- [Data flows](#data-flows)
- [State and data stores](#state-and-data-stores)
- [Trust boundaries and roles](#trust-boundaries-and-roles)
- [Scale and limits](#scale-and-limits)
- [Design decisions](#design-decisions)
- [Known limitations](#known-limitations)
- [User journeys](#user-journeys)
- [Design rules](#design-rules)
- [Testing without AWS](#testing-without-aws)
- [Regenerate the diagrams](#regenerate-the-diagrams)
- [Documentation references](#documentation-references)
- [More documents](#more-documents)

## At a glance

| | |
|---|---|
| **Question it answers** | Which AWS service quotas are close to their limits, in which accounts and Regions, and when will they run out? |
| **Account patterns** | The hub account itself; individual accounts you register by id; whole AWS organizations you register by organization id; a member account that is registered as a delegated administrator for CloudFormation StackSets. See [ORGANIZATIONS.md](ORGANIZATIONS.md). |
| **Dashboards** | One per workload you define (a saved scope of services, accounts and Regions), plus the workload All accounts. See [WORKLOADS.md](WORKLOADS.md). |
| **Model** | An Amazon Bedrock model that you choose with the `ModelId` parameter (free text, ids only); the default is `global.anthropic.claude-sonnet-4-6`. The fleet scan summary uses `ProactiveModelId`, which is empty by default and then follows `ModelId`. See [MODELS.md](MODELS.md). |
| **Mutations** | None by default. Requests for quota increases are off (`AllowQuotaIncrease=false`); when on, only approvers can make them and the audit event is written before the AWS call, which is refused when that event cannot be written. In the chat, the tool prepares a request with the first call and a later message of the same approver submits it. In the API, an approver can send `POST /pipeline` with `auto_increase` set to true: with the flag on, the act step then submits up to five requests per run, each for 1.5 times the current limit of an adjustable quota whose usage is at 80 percent or more, without a second message. The console always sends `auto_increase` as false. |
| **Data stores** | Two DynamoDB tables (state and audit), an S3 archive with Object Lock, SSM SecureString parameters for external ids, CloudWatch Logs. All in the hub account and Region. |
| **Audit** | One event per action, append-only, streamed to the archive. See [AUDIT.md](AUDIT.md). |
| **Not covered** | Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [SERVICES.md](SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it. |

## Component architecture

The hub is one CDK stack in one account and one Region. Other accounts, called spokes, hold one read-only IAM role and nothing else.

![Architecture diagram, read left to right inside one Hub account (one Region). A user opens the console (CloudFront and S3) and signs in with the Cognito user pool; the console calls AWS WAF and an API Gateway REST API with a Cognito authorizer, which invokes the agent Lambda function (Strands agent). The agent reads external ids from Parameter Store, calls an Amazon Bedrock model (parameter ModelId) through a Bedrock guardrail, keeps the account registry, workloads and dashboard snapshots in a DynamoDB state table, and writes every action to an append-only DynamoDB audit table whose stream feeds an exporter Lambda function and an S3 audit archive with Object Lock and SSE-KMS. An EventBridge schedule (every 3 hours by default) starts the scanner Lambda function, which writes snapshots to the state table, calls the model through the same guardrail, and sends alerts to an Amazon SNS topic; a second schedule (daily by default) starts the OrgSync Lambda function (organizations only), which imports accounts into the state table. The agent and the scanner assume the MultiAccountQuotaAgentSpokeRole in a separate Spoke account (one per monitored account), and OrgSync assumes MultiAccountQuotaAgentOrgReaderRole in the Organization management account or delegated administrator, where a service-managed StackSet rolls the spoke role out.](images/architecture.png)

### How it works

1. A user signs in through the Cognito hosted UI; the console sends the ID token with every call.
2. API Gateway applies WAF rules and the Cognito authorizer; the agent Lambda reads the groups, checks the daily cap and loads the session.
3. The Strands agent calls the Bedrock model set by the `ModelId` parameter, which asks for tools; unsupported optional features (prompt caching, temperature) are switched off for that model instead of failing.
4. Tools read Service Quotas, CloudWatch and other APIs through one client factory: the hub role, or the read-only spoke role assumed in a registered account.
5. Accounts reach the registry as an account id, as members imported from a registered organization (an organization id), or through a delegated administrator.
6. Registering an organization stores its scope and runs a quick verify that reads the organization, through the organization reader role or, when the organization is read from the hub account itself, with the hub's own role; it imports nothing. **Check accounts** starts an asynchronous dry run: it reads the organization the same way, lists the accounts (paged, `State` read, Region us-east-1), counts what an import would create and writes no account. The first **Import**, an approver decision (`POST /organizations/{org_id}/sync` with `import` true), stores each member in scope as a registered account, status Pending role until its spoke role verifies. After that first import every sync, the scheduled one (daily by default) included, also imports the accounts that have joined the scope since, without a further decision, so keep organizational unit (OU) changes with the owners of the organization.
7. The organization onboarding template, deployed once in the management account or a delegated administrator, creates the organization reader role and a service-managed StackSet that rolls the spoke role out to the OUs you choose.
8. An approver defines workloads: a name, services, accounts (ids, all accessible, or an organization) and Regions, stored in the state table.
9. A schedule starts the scanner, which runs the union of all workload scopes once, from a rotating start point, within its time budget, and records how many targets it skipped.
10. The scanner slices the results per workload and writes a summary, a latest snapshot and a short history per workload; findings are de-duplicated per quota, and at most a few model calls a day, made through the same guardrail, summarize what is new.
11. The console reads workload dashboards from the snapshots, filtered to the accounts the viewer may use.
12. Every action writes an audit event before the response; the append-only audit table streams to an S3 bucket with Object Lock.

The numbers in the picture are the steps of this list. A number that appears twice marks two edges of the same step: 1 is the sign-in at Cognito and the ID token that the console sends, 4 is the agent and the scanner each assuming the spoke role, 6 is the daily schedule that starts OrgSync and OrgSync assuming the organization reader role, and 10 is the scanner writing the snapshots and calling the model. Step 12 is on the edge from the agent to the audit table; the stream, exporter and archive hops carry no number. Steps 8 and 11 are on the edge between the agent and the state table, and step 5 is on the edge from OrgSync to the state table. The picture leaves out the CloudWatch alarms and the budget, the DynamoDB stream and the KMS key as separate icons (the stream and SSE-KMS are written as words), the dead-letter queues of the Lambda functions, and the call that starts OrgSync when an approver chooses Check accounts or Import. The Components table below and the scan and audit picture in [Data flows](#data-flows) cover them.

### Components

| Component | Where | What it does |
|---|---|---|
| Console | `frontend/` | React and Cloudscape single-page app. Signs in with the Cognito authorization code flow and calls the API with the ID token. Pages: Dashboard, Workloads, Pipeline, Chat, Runs, Accounts, About. |
| Hosting | `source/resources/lib/frontend-hosting.construct.ts` | Private S3 bucket behind CloudFront with origin access control, security headers, access logs. |
| Stack | `source/resources/lib/multi-account-quota-agent.stack.ts` | Cognito user pool and groups, the hosting, the agent construct, the outputs. Stack name and demo spoke come from CDK context. |
| Agent construct | `source/resources/lib/quota-agent.construct.ts` | API Gateway with the Cognito authorizer and a regional WAF, the agent Lambda, the state and audit tables, the Bedrock guardrail, the alarms and the budget. |
| Audit archive | `source/resources/lib/audit-archive.construct.ts` | DynamoDB stream, exporter Lambda and the S3 bucket with Object Lock. |
| Fleet scanner | `source/resources/lib/fleet-scanner.construct.ts` | Scheduled Lambda with its own role that scans the hub and the registered accounts and writes workload snapshots. |
| Organization sync | `source/resources/lib/org-sync.construct.ts` | The OrgSync Lambda, its schedule and its alarms. Active while `AllowedOrganizationIds` is set. |
| IAM | `source/resources/lib/agent-policies.ts`, `source/resources/lib/org-access.ts` | Every policy statement of the agent and scanner roles. See [PERMISSIONS.md](PERMISSIONS.md). |
| Parameters | `source/resources/lib/multi-account-quota-agent-parameters.ts` | The CloudFormation parameters of the stack. |
| Agent | `source/lambda/services/quotaAgent/src/` | The Python code of the Lambda functions (agent, scanner, OrgSync, exporter). |
| Spoke role | `spoke/multi-account-quota-agent-spoke.template.yaml` | The read-only role deployed in each monitored account. |
| Onboarding template | `spoke/multi-account-quota-agent-org-onboarding.template.yaml` | The organization reader role and the service-managed StackSet that rolls the spoke role out. |

### The agent code

`lambda_handler.py` builds a request context (caller identity from the validated token claims, correlation id) and dispatches to the route handlers in `src/api/`. Each chat request rebuilds the agent from the caller's stored session, so nothing about a conversation lives in the Lambda process. Tools reach AWS only through the client factory in `src/accounts/`, which checks the caller's access to the account and Region, assumes the spoke role with the external id and tags the session with the actor.

| Package | Purpose |
|---|---|
| `src/accounts/` | Multi-account support: account registry, authorization and the AWS client factory. |
| `src/agent/` | Agent core. |
| `src/api/` | HTTP layer of the Lambda: responses, dependency wiring and route handlers. |
| `src/audit/` | Tamper-evident audit trail for Multi-Account Quota Agent: writer, reader, redaction and the S3 archive exporter. |
| `src/catalog/` | Service catalog: which AWS services Multi-Account Quota Agent scans by default and how they are presented. |
| `src/data/` | Data models. |
| `src/errors/` | Error handling and resilience components. |
| `src/fleet/` | Scheduled fleet scan: detect, predict, summarize and notify across accounts and Regions. |
| `src/integrations/` | Integration modules for external services. |
| `src/observability/` | Observability primitives: structured logging, metrics in CloudWatch Embedded Metric Format (EMF), tool timing. |
| `src/pipeline/` | Pipeline module for autonomous quota management. |
| `src/plugins/` | Plug-in framework: usage providers, tool plug-ins and notifiers. |
| `src/session/` | Per-user conversation storage. |
| `src/tools/` | Agent tools. All AWS access goes through accounts.factory.get_client_factory(). |
| `src/validation/` | Input validation and security components. |
| `src/workloads/` | Workloads: saved scopes of services, accounts and Regions with their own dashboards. |

## Data flows

### 1. A chat or pipeline request, with workload scoping

```mermaid
sequenceDiagram
  actor U as User
  participant C as Console
  participant A as API Gateway
  participant L as Agent Lambda
  participant S as State table
  participant M as Bedrock model
  participant Q as Quota APIs
  participant D as Audit table
  U->>C: ask a question, optionally in a workload
  C->>A: POST /query with the ID token and workload_id
  A->>A: WAF rules, token validation
  A->>L: proxy event with the claims
  L->>S: daily cap check, load the session, resolve the workload scope
  L->>M: model call with the guardrail
  M-->>L: tool request
  L->>Q: read quotas and usage with the hub role or an assumed spoke role
  Q-->>L: result
  L->>M: model call with the tool result
  M-->>L: answer
  L->>D: put the audit event
  L->>S: save the session
  L-->>C: answer, usage and X-Correlation-Id
```

The pipeline (`POST /pipeline`) follows the same path without the model calls: it runs detect, predict, diagnose, act and report inline within a 24-second budget and caps at 25 accounts. The act step recommends quota increases; it submits them only when `AllowQuotaIncrease` is on and an approver sets `auto_increase` (see **Mutations** in [At a glance](#at-a-glance)).

### 2. The scheduled scan and the audit pipeline

![The scheduled scan and the audit pipeline of Multi-Account Quota Agent. An EventBridge schedule starts the scanner function every 3 hours, and the scanner assumes the MultiAccountQuotaAgentSpokeRole in the spoke accounts and reads Service Quotas and CloudWatch in the hub. It writes the State table, calls Amazon Bedrock to summarize new findings, publishes to the SNS alert topic and writes scan events to the Audit table. The Agent function serves the console from the State table and writes an audit event for each action. The Audit table streams to the Exporter function, which writes the S3 audit archive; dead-letter queues and CloudWatch alarms report failures to SNS.](images/scan-and-audit-flow.png)

The numbers in the picture are the steps of [How it works](#how-it-works):

9. A schedule starts the scanner, which runs the union of all workload scopes once, from a rotating start point, within its time budget, and records how many targets it skipped.
10. The scanner slices the results per workload and writes a summary, a latest snapshot and a short history per workload; findings are de-duplicated per quota, and at most a few model calls a day, made through the same guardrail, summarize what is new.
11. The console reads workload dashboards from the snapshots, filtered to the accounts the viewer may use.
12. Every action writes an audit event before the response; the append-only audit table streams to an S3 bucket with Object Lock.

The number 12 appears twice in the picture: on the edge that carries the audit event of each action and on the stream edge.

The scan takes a run lock, so two full scans never run at once. A target whose role cannot be assumed is counted and never pins the cursor. Optional steps (trend, model call) are skipped when less than 60 seconds remain, and the plain summary is sent.

The scanner saves the rotation cursor and the counts before the tail of the scan, de-duplicates at most 300 candidates per scan, and reads quotas and usage with 8 workers under a time guard. It reads Service Quotas and CloudWatch in the hub account directly and in each spoke account through the assumed spoke role. It sends metrics for skipped targets and for a truncated scan to CloudWatch and writes a scan event, with the top findings, to the audit table. New findings go to the notifier plug-ins that are enabled; the picture draws the built-in SNS topic only (see [PLUGINS.md](PLUGINS.md)). The scanner and the exporter each have a dead-letter queue. The alarms for scanner errors, exporter errors, the depth of both queues, the age of the oldest unarchived audit record and a suspected change of the audit table notify the same SNS topic.

### 3. Organization import and sync

```mermaid
sequenceDiagram
  actor U as Approver
  participant C as Console
  participant A as API Gateway
  participant L as Agent Lambda
  participant O as OrgSync Lambda
  participant R as Organization reader role
  participant T as State table
  U->>C: choose Check accounts or Import
  C->>A: POST /organizations/id/sync
  A->>L: proxy event
  L->>T: take the sync lease with one conditional update
  L->>O: invoke asynchronously
  L-->>C: 202 queued
  O->>R: AssumeRole with the organization external id
  O->>R: ListAccounts, paged, Region us-east-1
  R-->>O: accounts and state, OU paths (from Paths when ListAccounts returns them, otherwise from a tree walk)
  O->>T: write the OU tree and the member accounts
  O->>O: verify roles, promote Pending role to active
  C->>A: poll GET /organizations/id every 5 seconds
```

A dry run counts what an import would create and writes no account. The sync never deletes an account, never widens the groups of an existing member by itself, and holds back departures when the listing is much smaller than the known members.

### 4. Workload snapshots

The scan writes three kinds of item per workload. The console reads the summary for lists and the latest snapshot for one dashboard; viewers get counts recomputed from the accounts they may use.

| Item | Key | Content | Lives |
|---|---|---|---|
| Summary | `WLSNAP#<workload_id>` / `SUMMARY` | counts, health, closest quota (approvers), by-account rows | 7 days after the scan |
| Latest | `WLSNAP#<workload_id>` / `LATEST` | compressed rows, by-account and by-service tables, errors | 7 days after the scan |
| History | `WLSNAP#<workload_id>` / `H#<yyyymmddTHHMMZ>` | counts, health, maximum utilization | 30 days |

## State and data stores

Everything below is in the state table (string keys `pk` and `sk`, time to live (TTL) attribute `ttl`) except the audit items. The registry is listed with a `Query` on one partition; the roles have no `Scan` and no `BatchWriteItem`.

| Item | Key | Content |
|---|---|---|
| Account | `REGISTRY` / `ACCOUNT#<12 digits>` | a registered account or an imported member: alias, role ARN, Regions, groups, status, organization attributes |
| Organization | `REGISTRY` / `ORG#<o-id>` | scope, defaults, rules, sync state of a registered organization |
| OU tree | `REGISTRY` / `ORGOU#<o-id>` | compressed tree of OUs, written by the sync only |
| Workload | `WORKLOAD` / `W#<workload_id>` | the definition; `W#all` holds the overrides of All accounts |
| Snapshots | `WLSNAP#<workload_id>` / `SUMMARY`, `LATEST`, `H#<yyyymmddTHHMMZ>` | see flow 4 |
| Scan state and locks | `WLSCAN` / `STATE`, `LOCK`, `REQUEST#<workload_id or "full">` | the rotation cursor, the run lock and the request lock |
| Sessions | `USER#<sub>` / `SESSION#<session id>` | the stored conversation of one user |
| Usage caps | `USAGE#<sub>` / `DAY#<yyyymmdd>` | requests and tokens of one user and day |
| Analysis cooldown | `ANALYSIS#<account>#<region>#<service>#<quota>` | one analysis per quota per cooldown |
| Scan budget | `FLEETSCAN#DAY#<yyyymmdd>` | model calls of the scan per day |
| Fleet overview cache | `FLEET#<hash>` | cached overview for the set of accounts a caller may use |
| Prepared quota increase | `INCREASE#PROPOSAL` / `<sha256>` | a request that the chat tool prepared and has not submitted; the hash covers the approver and the request only; used once; `ttl` 10 minutes |
| Quota list cache | `QUOTAS#<account>#<region>#<service>` | cached Service Quotas lists, fresh for 4 hours |

The audit table (`pk = REQ#<correlation_id>`, `PIPELINE#<pipeline_id>`) is separate, append-only for the application roles, and streams to the archive ([AUDIT.md](AUDIT.md)). External ids are SSM SecureString parameters under `/multi-account-quota-agent/<stack>/accounts/`; they are never stored in a table. The state table has point-in-time recovery, and deleting the stack deletes it.

## Trust boundaries and roles

| Boundary | Enforced by |
|---|---|
| A user and another user | Sessions, runs and events are keyed by the Cognito `sub`; approvers read all. [ISOLATION.md](ISOLATION.md) |
| A user and an account | `allowed_groups` of the account, checked in the tools on every call, never in the prompt. Unknown equals forbidden. The exception is the hub's own account, which every signed-in user can use. |
| The hub and a spoke | The spoke role trusts the two hub roles and requires an external id. [PERMISSIONS.md](PERMISSIONS.md) |
| The hub and an organization | The organization reader role is read-only and trusts the same two hub roles with the organization external id. Both allow-lists are enforced by Multi-Account Quota Agent at read time. |
| The application and its audit trail | An explicit IAM deny of update and delete on the audit table; Object Lock on the archive. |

Which claim is enforced by which test is in [SECURITY_SCOPE.md](SECURITY_SCOPE.md). One deployment is one trust domain: do not share it between unrelated tenants.

## Scale and limits

Every figure carries its label: **Measured**, **Modelled**, **Assumed**, or **design constant** for a limit that the code or AWS sets. The cost consequences are in [COST_ESTIMATE.md](COST_ESTIMATE.md), section 10.

| Limit | Value | Label |
|---|---|---|
| Accounts in one interactive request (chat, pipeline, compare) | 25 resolved accounts; selectors expand to them and the console reports a larger match | design constant |
| Registry listing | one cached `Query` per 60 seconds per container; about 0.9 MB for 1,000 imported members | Modelled from the item size |
| Members imported per organization | 2,000; registered organizations per hub: 10 | design constants |
| `ListAccounts` for 1,000 accounts | about 50 pages of 20 | Modelled from the AWS page size |
| OU tree walk | the sync uses the OU paths of `ListAccounts` only when every account in the response carries them; otherwise it walks the tree with `ListOrganizationalUnitsForParent` and `ListAccountsForParent`, at least two paged calls per OU, paced at 0.2 s a call: 2,000 OUs are about 13 minutes of the 15-minute limit | Modelled from the pacing. `ListAccounts` returned `Paths` for both accounts of the organization that was checked (read only, from its management account, with the SDK version that the function bundles). No account of that organization sat in an OU, so neither the walk nor a `Paths` value inside an OU was checked on AWS, and that check did not repeat the call through a delegated administrator |
| API Gateway integration timeout | 29 seconds; a chat answer must finish in 22 | AWS quota and design constant |
| One scan run | about 3,000 account-Region-service tasks in the 15-minute Lambda limit, with 8 workers | Assumed |
| A fleet of 1,000 accounts with 23 services in one Region | runs to cover the fleet = ceil(accounts x Regions x services / 3,000): 8 runs, 24 hours at the 3-hour default; coverage is partial in between and the next run continues | Modelled from the Assumed run capacity |
| The same fleet in three Regions | 69,000 units: 23 runs, about 70 hours. In practice the rotation needs 24 runs, about 72 hours: a run covers 43 whole accounts in three Regions, and the hub account is read in every run and sits outside the rotation, so the other 999 are covered in ceil(999 / 42) runs ([WORKLOADS.md](WORKLOADS.md), section 6) | Modelled from the Assumed run capacity |
| Workloads and snapshots | 50 workloads; latest snapshot up to 350,000 compressed bytes; at most 1,500 rows stored | design constants |
| Client memory per cached AWS client | 8.43 MB with a Session per client, 0.24 MB with one shared Session | Modelled from a `tracemalloc` measurement outside AWS (Python heap, fake credentials, no AWS call), `cloudwatch` clients, boto3 1.43; not measured on the Lambda runtime |
| Request body | 128 KiB; a larger body is refused with HTTP 413 before any route reads it; the web ACL rule for bodies above 8 KB only counts | design constant |
| Lambda environment | 4,096 bytes; the largest environment of the stack is about 3,720 bytes | Modelled |
| Scan cost for 1,000 accounts | about 376 USD a month capped by run capacity today (at an assumed 2 seconds a task; 751 USD at 1 second); 2,880 USD a month if every scan completed, in one Region | Assumed |

Sharding the scanner across several Lambda functions is not built; workload scoping is the lever.

## Design decisions

- **Import organization members instead of expanding the organization at read time.** Imported members are ordinary registered accounts, so every authorization, audit and test rule that exists for accounts applies unchanged.
- **An organization reader role plus a StackSet instead of a broker role.** No AWS API reads Service Quotas across an organization, so every member needs a role; a service-managed StackSet rolls it out and picks up accounts that join later ([auto-deployment](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-manage-auto-deployment.html)). A second hop through a broker role would add a principal to trust without removing the need for the member role.
- **One external id per organization.** StackSet parameter overrides do not reach accounts that join later, so a per-account id does not fit a StackSet; AWS states that an external id is not a secret ([external IDs](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_common-scenarios_third-party.html)). The id is for the confused deputy problem, not for secrecy.
- **A free-text model id.** The model catalog changes faster than a template; the only built-in knowledge is the price of the default id. Bedrock errors are classified by their error code and reported with their cause ([MODELS.md](MODELS.md)).
- **A union scan with a per-quota cooldown.** A service-account-Region unit that two workloads share is read once; model calls, cooldowns and the daily cap stay per quota, so workloads do not multiply model spend.
- **Snapshots in the state table.** The dashboard survives a reload and a viewer reads one item, without a new table or index; the scan writes them, so reads cost no AWS API call.
- **A rotating cursor and visible truncation.** A scan that cannot finish in the Lambda limit saves its place first and says what it skipped, instead of starving the alphabetical tail.

## Known limitations

- Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [SERVICES.md](SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it.
- Organization-wide trust is broader than a list of ids, and with organizations listed the account allow-list is enforced by Multi-Account Quota Agent, not by IAM.
- Scans past about 3,000 account-Region-service units cover the fleet in rotation and show partial coverage.
- Inference profile ARNs and application inference profiles are not supported in this release ([MODELS.md](MODELS.md)).
- The fleet trust shape, the onboarding stack with its StackSet and discovery through a delegated administrator were checked on AWS with one member account only. A role in a third account, an account that joins the organization later, a StackSet created from a delegated administrator and discovery through a resource-based delegation policy were not checked (the Maturity section of the README has the scope).
- Scale was checked only at the smallest size. The largest organization checked on AWS had two accounts, so the limits above for large fleets (25 accounts in one interactive request, 2,000 imported members, runs to cover a fleet) are design constants, Modelled or Assumed.

## User journeys

### A. First run

1. Deploy the hub, create a user in the group `quota-approvers`, and sign in.
2. Start one fleet scan from the Dashboard so the quota lists are cached.
3. Ask a question in Chat and read the `trace:` id and the cost line under the answer.

### B. Onboard an organization

1. Update the stack with `AllowedOrganizationIds=<o-id>`.
2. Register the organization, deploy the onboarding stack once with the external id, choose Verify, Check accounts, wait for the StackSet instances, then Import.
3. Accounts become active as their roles verify. Details: [ORGANIZATIONS.md](ORGANIZATIONS.md).

### C. Define a workload and read its dashboard

1. Open Workloads and create a workload: services, accounts and Regions.
2. Choose Scan now, or wait for the schedule.
3. Open the workload dashboard, read the counts and the closest quotas, and choose Ask about this workload to ask in Chat. Details: [WORKLOADS.md](WORKLOADS.md).

## Design rules

- Authorization is decided in code from the token claims. The model is told which accounts the caller may use only so it can route a question; it cannot widen that set.
- An audit event is written before the response is returned, and before any AWS call that changes something.
- The application roles can append to the audit table and cannot update or delete from it.
- Anything that can spend model tokens has a cap: per user per day, per scan per day, and a concurrency ceiling.
- A broken plug-in is isolated and reported; it never stops the agent.
- Every deploy-time setting is a stack parameter that becomes a Lambda environment variable; nothing is edited by hand on a deployed function.
- Names that come from other accounts are untrusted text and never reach the system prompt.

## Testing without AWS

| Suite | Command | Needs |
|---|---|---|
| CDK stack and constructs (assertions on the synthesized template) | `npm run test:cdk` | Node.js |
| Console | `npm run test:frontend` | Node.js |
| Agent, audit, accounts, organizations, workloads, plug-ins, fleet scan, HTTP routes (offline fakes and moto) | `npm run test:python` | Python 3.12 or later with the development requirements |
| Scripts, templates and documents | `python -m pytest scripts/tests` | Python with the development requirements |
| Acceptance against a deployed stack | `python scripts/verify_deployment.py --stack <stack> --region <region>` | AWS credentials, Python with `boto3` and `requests` |

Trust semantics, StackSet acceptance and reads through a delegated administrator were checked on AWS with one member account only. The global default model resolved in five Regions and a direct call to it succeeded in three. The Maturity section of the README says what was checked on AWS and what was not.

## Regenerate the diagrams

The three pictures of this solution (`docs/images/architecture.png`, `docs/images/accounts-and-organizations.png` and `docs/images/scan-and-audit-flow.png`) are drawn by the scripts in `docs/images/diagrams/`; the PNG files are committed, so nobody needs the scripts to read the documents. Only contributors who change a picture need the Python package `diagrams` and Graphviz (the `dot` and `neato` programs on the `PATH`). Run the commands from the solution folder (the folder that contains `package.json`):

```bash
pip install diagrams==0.25.1
python docs/images/diagrams/architecture.py docs/images
python docs/images/diagrams/accounts_and_organizations.py docs/images
python docs/images/diagrams/scan_and_audit_flow.py docs/images
```

[docs/images/diagrams/README.md](images/diagrams/README.md) has the details. Keep the alt text and the numbered list under each picture, here and in the README, in step with the nodes and numbers.

## Documentation references

AWS documentation that the documents of this solution rely on.

| Topic | Link |
|---|---|
| Amazon Bedrock inference profiles | [Use an inference profile](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-use.html) |
| Geographic cross-Region inference | [Geographic inference](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html) |
| Global cross-Region inference | [Global inference](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html) |
| Prompt caching | [Prompt caching](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html) |
| Model lifecycle | [Model lifecycle](https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle.html) |
| Converse API | [Converse](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html) |
| Bedrock pricing | [Pricing](https://aws.amazon.com/bedrock/pricing/) |
| AWS Organizations ListAccounts | [ListAccounts](https://docs.aws.amazon.com/organizations/latest/APIReference/API_ListAccounts.html) |
| Delegated administrators | [Delegated administrator](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_integrate_delegated_admin.html) |
| Resource control policies | [RCPs](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_rcps.html) |
| StackSets and Organizations | [Service-managed StackSets](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-associate-stackset-with-org.html) |
| External IDs | [Third-party access](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_common-scenarios_third-party.html) |
| IAM quotas | [IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html) |
| Service Quotas | [User guide](https://docs.aws.amazon.com/servicequotas/latest/userguide/intro.html) |

## More documents

[IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md), [COST_ESTIMATE.md](COST_ESTIMATE.md), [MODELS.md](MODELS.md), [ORGANIZATIONS.md](ORGANIZATIONS.md), [WORKLOADS.md](WORKLOADS.md), [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md), [PERMISSIONS.md](PERMISSIONS.md), [SECURITY_SCOPE.md](SECURITY_SCOPE.md), [ISOLATION.md](ISOLATION.md), [AUDIT.md](AUDIT.md), [OPERATIONS.md](OPERATIONS.md), [PLUGINS.md](PLUGINS.md) and [SERVICES.md](SERVICES.md).
