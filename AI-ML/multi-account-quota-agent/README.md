# Multi-Account Quota Agent on AWS

> **Disclaimer:** Before using this solution, you should consider conducting your own independent assessment to ensure that your use would comply with your own specific security and quality control practices and standards, as well as the laws, rules, and regulations that govern you and your content.

> This is sample code, for non-production usage. You should work with your security and legal teams to meet your organizational security, regulatory and compliance requirements before deployment.

Multi-Account Quota Agent on AWS watches AWS service quotas. It reads quota values and usage from Service Quotas and
CloudWatch, answers questions about them in plain language, forecasts when a quota will run out, scans a fleet of
accounts and Regions on a schedule, and shows one dashboard for each workload you define. It runs in your account and
records an audit trail of each action it takes, such as questions, pipeline runs, scans, increase requests and changes to
accounts, organizations and workloads, keeping hashes instead of prompt and answer text by default. It changes nothing by
itself: requests for quota increases are off by default and, when enabled, need an approver and are written to the audit
trail before any AWS call is made.

It is not an AWS service or product and it is not supported. It creates resources that incur charges, including Amazon
Bedrock model usage (see [Cost](#cost)). Read the [hardening checklist](#hardening-checklist),
[docs/ISOLATION.md](docs/ISOLATION.md) and [docs/AUDIT.md](docs/AUDIT.md) for what it does and does not guarantee.

Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (reference architecture), [docs/IMPLEMENTATION_GUIDE.md](docs/IMPLEMENTATION_GUIDE.md) and [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md).

> **Maturity:** version 1.1.0 (see [CHANGELOG.md](CHANGELOG.md)). This code was checked with the offline test suites
> (Python, CDK, console and scripts), `cdk synth` and cfn-lint on every template. On 2026-10-13 a test stack was also
> deployed in one Region of one sandbox account, with a sandbox organization that has one member account, and checked there.
> On 2026-10-14 a clean copy of this solution folder was deployed in us-west-2 by following the
> [implementation guide](docs/IMPLEMENTATION_GUIDE.md); that deployment is not a row of the Maturity table, because the table
> lists single checks. On 2026-10-15 the acceptance script `verify_deployment.py` passed its core groups on that stack
> (36 passed, 0 failed, 1 skipped; the organization and multi-account groups were not run there), and the cost figures
> were measured on it.
> The changes made after those runs were checked with the offline suites, `cdk synth` and cfn-lint only and have not been
> deployed: the narrower quota increase permission and the `IncreaseRegions` parameter of the spoke templates, the https
> check of the Slack post helper, the CORS header rule, the masking of the Slack reply and of the scan summary, the Region
> name check, the bounded patterns of the Region and list parameters, and the CloudFormation Guard Metadata of the two
> roles with inline policies.
> 6 of 25 live checks are recorded as passed, 15 as partly run and 4 have not been run. A check that says Not run is described as designed, not tested on AWS. A check that says
> Partly run has a Note that says which cases ran and which did not. The checks, with their dates, are in the
> [Maturity](#maturity) section. Apart from the runs of the clean copy described above, every statement in this README about the
> result of a check on AWS is backed by a row of that table.

## Overview

Multi-Account Quota Agent reads Service Quotas and CloudWatch in the hub account (the account that runs the agent) and in the accounts
you register (the spokes). No AWS API reads Service Quotas across an organization, so every member account still needs the read-only role; a StackSet can roll it
out for you. Four questions people ask first, answered:

| You ask | Answer | Details |
|---|---|---|
| Can I give an organization id, or use a delegated administrator, next to account ids? | Yes. Set the stack parameter `AllowedOrganizationIds` to your organization id, register the organization in the console or with `PUT /organizations/{org_id}`, and deploy the onboarding template once, in the management account or in a member account that is registered as a delegated administrator for CloudFormation StackSets. Then an approver chooses Import. Account ids keep working. On AWS this was tried only in a sandbox organization with one member account, and a StackSet created from a delegated administrator was not run (the [Maturity](#maturity) table has the details). | [Add accounts or an organization](#add-accounts-or-an-organization), [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md) |
| Which Amazon Bedrock model does it use, can I choose, and what does it cost? | `ModelId` is a free-text parameter that takes a model id or an inference profile id. The default is `global.anthropic.claude-sonnet-4-6`. Two commands list the ids of other models, and a third, in [docs/MODELS.md](docs/MODELS.md), lists the models behind one profile id. At US list prices the stack costs about 29.02 USD a month with nobody asking questions, plus about 0.023 USD all in for a simple answer on the default model with a warm prompt cache, and about 0.046 USD for the first question after five quiet minutes (Modelled). The scheduled scan costs more with every account and Region you add. The warm figure was measured once. | [Choose a model](#choose-a-model), [Cost](#cost), [docs/MODELS.md](docs/MODELS.md) |
| Can I get a dashboard for each part of my estate? | Yes. A workload is a saved scope of services, accounts and Regions with its own dashboard. You can define up to 50 workloads of your own; there are no pre-built types. | [Create a workload](#create-a-workload), [docs/WORKLOADS.md](docs/WORKLOADS.md) |
| What is not covered? | Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [docs/SERVICES.md](docs/SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it. | [Known limitations](#known-limitations), [docs/SERVICES.md](docs/SERVICES.md#services-that-publish-no-usage-data) |

What you get:

- A console (Dashboard, Workloads, Pipeline, Chat, Runs, Accounts, About) on CloudFront, signed in through Amazon
  Cognito. Every answer and every run has a **View audit trail** button that shows the records stored for it.
- A REST API and one agent Lambda function built on the Strands Agents SDK with 17 built-in tools (the Trusted Advisor plug-in, enabled by default, adds one more), backed by an
  Amazon Bedrock model and a Bedrock guardrail.
- Onboarding of accounts by account id, by AWS organization id, or through a delegated administrator.
- A saved scope of services, accounts and Regions per workload, each with a dashboard that survives a reload.
- A detect, predict, diagnose, act and report pipeline for a chosen set of services, accounts and Regions. The act step
  recommends quota increases; it submits them only when `AllowQuotaIncrease` is on and an approver sets `auto_increase`
  in the API call (see [Security and isolation](#security-and-isolation)).
- A scheduled fleet scan that sends one summary per scan and spends a capped number of model calls per day.
- An append-only audit table streamed to an S3 bucket with Object Lock.
- Plug-ins for usage sources, tools and notifiers.

### Use cases

- **Watch many accounts.** Register the accounts you care about, or a whole organization, and read their quotas from one place.
- **Know before a launch fails.** Ask in chat whether one of eight common actions (an EC2 instance, a G5 instance, an Elastic IP address, a NAT gateway, a Lambda function, an RDS instance, a DynamoDB table or an Application Load Balancer) would breach its quota, or open the dashboard of the workload that owns it.
- **One dashboard per team or environment.** Separate production and test by accounts, organizational units (OUs) or Regions.
- **Scheduled coverage.** A scan every 3 hours by default keeps the dashboards and the cached quota lists fresh.
- **Evidence.** Every question, scan and change is in an append-only audit trail with the caller's identity.

## Contents

1. [Overview](#overview)
2. [Documents](#documents)
3. [Architecture](#architecture)
4. [Prerequisites](#prerequisites)
5. [Deploy](#deploy)
6. [Usage](#usage)
7. [Permissions](#permissions)
8. [Cost](#cost)
9. [Audit](#audit)
10. [Security and isolation](#security-and-isolation)
11. [Hardening checklist](#hardening-checklist)
12. [Plug-ins](#plug-ins)
13. [Service catalog](#service-catalog)
14. [Known limitations](#known-limitations)
15. [Maturity](#maturity)
16. [Configuration reference](#configuration-reference)
17. [Troubleshooting](#troubleshooting)
18. [Testing without AWS](#testing-without-aws)
19. [Clean up](#clean-up)
20. [Project structure](#project-structure)
21. [Related resources](#related-resources)
22. [Contributing](#contributing)
23. [Security](#security)
24. [License](#license)

## Documents

| Document | What it is |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | The reference architecture: components, data flows, state, trust boundaries, scale, design decisions |
| [docs/IMPLEMENTATION_GUIDE.md](docs/IMPLEMENTATION_GUIDE.md) | Plan, deploy, configure and operate, from one account to an organization (sized by model for about a thousand accounts; the largest organization tested had two) |
| [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md) | What it costs, with Measured, Modelled and Assumed labels, by model and by number of accounts |
| [docs/MODELS.md](docs/MODELS.md) | Choose and check the Amazon Bedrock model; token usage and cost of the default |
| [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md) | Onboard accounts by organization id or through a delegated administrator |
| [docs/WORKLOADS.md](docs/WORKLOADS.md) | Define workloads and read their dashboards |
| [docs/PERMISSIONS.md](docs/PERMISSIONS.md) | The IAM permissions of every role and template |
| [docs/SECURITY_SCOPE.md](docs/SECURITY_SCOPE.md) | What it does and does not do, with the test behind each claim |
| [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md) | The trust model and the three ways to deploy the spoke role |
| [docs/ISOLATION.md](docs/ISOLATION.md) | Who can see what |
| [docs/AUDIT.md](docs/AUDIT.md) | What is recorded, retention, tamper evidence, data location |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Alarms, limits, runbooks, rotation |
| [docs/COST.md](docs/COST.md) | How the cost figures were measured and what controls them |
| [docs/SERVICES.md](docs/SERVICES.md) | The service catalog, how usage is found, services without quota data |
| [docs/PLUGINS.md](docs/PLUGINS.md) | Writing and testing plug-ins |
| [docs/DEMO.md](docs/DEMO.md) | A timed eight-minute demonstration |
| [docs/SECURITY_SCAN_JUSTIFICATION.md](docs/SECURITY_SCAN_JUSTIFICATION.md) | The security scan results and the reason given for each reported item (the raw Bandit output is `docs/bandit_scan_results.txt`) |

## Architecture

![Architecture diagram, read left to right inside one Hub account (one Region). A user opens the console (CloudFront and S3) and signs in with the Cognito user pool; the console calls AWS WAF and an API Gateway REST API with a Cognito authorizer, which invokes the agent Lambda function (Strands agent). The agent reads external ids from Parameter Store, calls an Amazon Bedrock model (parameter ModelId) through a Bedrock guardrail, keeps the account registry, workloads and dashboard snapshots in a DynamoDB state table, and writes every action to an append-only DynamoDB audit table whose stream feeds an exporter Lambda function and an S3 audit archive with Object Lock and SSE-KMS. An EventBridge schedule (every 3 hours by default) starts the scanner Lambda function, which writes snapshots to the state table, calls the model through the same guardrail, and sends alerts to an Amazon SNS topic; a second schedule (daily by default) starts the OrgSync Lambda function (organizations only), which imports accounts into the state table. The agent and the scanner assume the ServiceQuotaAgentSpokeRole in a separate Spoke account (one per monitored account), and OrgSync assumes ServiceQuotaAgentOrgReaderRole in the Organization management account or delegated administrator, where a service-managed StackSet rolls the spoke role out.](docs/images/architecture.png)

The stack in `source/resources/lib/service-quota-agent.stack.ts` creates everything inside the orange box labeled Hub account (one
Region), the **hub**. Other accounts are **spokes**: they hold one read-only IAM role and nothing else.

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

The numbers in the picture are the steps of this list. A number that appears twice marks two edges of the same step: 1 is the sign-in at Cognito and the ID token that the console sends, 4 is the agent and the scanner each assuming the spoke role, 6 is the daily schedule that starts OrgSync and OrgSync assuming the organization reader role, and 10 is the scanner writing the snapshots and calling the model. Step 12 is on the edge from the agent to the audit table; the stream, exporter and archive hops carry no number. Steps 8 and 11 are on the edge between the agent and the state table, and step 5 is on the edge from OrgSync to the state table. The picture leaves out the CloudWatch alarms and the budget, the DynamoDB stream and the KMS key as separate icons (the stream and SSE-KMS are written as words), the dead-letter queues of the Lambda functions, and the call that starts OrgSync when an approver chooses Check accounts or Import. The scan and audit flow has its own picture in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#2-the-scheduled-scan-and-the-audit-pipeline).

### One request

```mermaid
sequenceDiagram
  actor U as User
  participant C as Console
  participant G as Cognito
  participant A as API Gateway
  participant L as Agent Lambda
  participant S as State table
  participant M as Bedrock model
  participant Q as Quota APIs
  participant D as Audit table
  U->>C: open the console
  C->>G: authorization code flow
  G-->>C: ID token with the groups in the claims
  U->>C: ask a question
  C->>A: POST /query with the ID token
  A->>A: WAF rules, token validation
  A->>L: proxy event with the claims
  L->>S: daily cap check, load this user's session
  L->>M: model call with the guardrail
  M-->>L: tool request
  L->>Q: read quotas and usage with the hub role or an assumed spoke role
  Q-->>L: result
  L->>M: model call with the tool result
  M-->>L: answer
  L->>D: put audit event with identity, correlation id, hashes, tokens
  L->>S: save the session
  L-->>C: answer and X-Correlation-Id
```

### Audit data flow

```mermaid
flowchart LR
  ev["Each action:<br/>chat, pipeline, increase,<br/>account, organization,<br/>workload, scan, denial"] -->|"PutItem only"| table[("Audit table<br/>point-in-time recovery, deletion protection")]
  table -->|"new and old images"| stream["DynamoDB stream"]
  stream --> exp["Exporter Lambda<br/>batches of up to 100"]
  exp -->|"JSON Lines, never overwritten"| bucket[("S3 bucket<br/>versioned, Object Lock,<br/>own KMS key")]
  exp -. "failures" .-> dlq["Dead-letter queue and alarm"]
  table --> gsi["Indexes: corr, actor-time"]
  gsi --> read["GET /audit/events<br/>own events; approvers: all"]
```

### Accounts and organizations

![Accounts and organizations. On the left, the hub account contains a Hub roles box with the agent role and the scanner role, a Parameter Store entry for the external ids that the roles read, and the OrgSync Lambda function that runs as the scanner role. Below the hub, pattern A is a single account registered by account id; from the hub roles a blue arrow numbered 4 goes down to its ServiceQuotaAgentSpokeRole. On the right, an AWS organization registered by organization id holds pattern B, a management account with ServiceQuotaAgentOrgReaderRole and the ServiceQuotaAgent-Spoke StackSet, the member accounts of the chosen organizational units with ServiceQuotaAgentSpokeRole, and pattern C, a delegated administrator account with the same reader role and StackSet; blue AssumeRole arrows from the hub roles are numbered 6 to the two reader roles and 4 to the member spoke role, and dashed arrows numbered 7 show the StackSet in B or C creating the member spoke role.](docs/images/accounts-and-organizations.png)

The numbers in the picture are the steps of [How it works](#how-it-works):

- **Step 4.** Tools read Service Quotas, CloudWatch and other APIs through the read-only ServiceQuotaAgentSpokeRole that the hub agent role or scanner role assumes with the ExternalId and the session tags qs-actor and qs-correlation: in a single account (A) and in each member account.
- **Step 6.** Registering an organization, Check accounts and the OrgSync schedule read the organization through ServiceQuotaAgentOrgReaderRole, in the management account (B) or in a delegated administrator (C); OrgSync runs as the scanner role.
- **Step 7.** The organization onboarding template, deployed once in the management account or a delegated administrator, creates the reader role and the service-managed StackSet ServiceQuotaAgent-Spoke, which creates ServiceQuotaAgentSpokeRole in the member accounts of the OUs you choose.

The agent role and the scanner role are drawn as one box because both assume the spoke role and the organization reader role; the StackSet in B or C is one stack deployed once. The picture leaves out the session name (`qs-` plus the actor sub, described in [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md)), the reading of an organization with the hub's own role when the organization is read from the hub account itself (step 6), and the registry in the state table.

## Prerequisites

| Need | Why |
|---|---|
| An AWS account and credentials that can create IAM roles, Lambda, API Gateway, CloudFront, WAF, Cognito, DynamoDB, S3, KMS, Bedrock guardrails, Budgets and CloudFormation resources | the stack creates all of them |
| The standard AWS partition and commercial Regions | Multi-Account Quota Agent was built and tried only in the standard `aws` partition. AWS GovCloud (US) and the China Regions were not tried, and the Organizations calls are addressed to us-east-1 whatever the Region of the hub |
| Amazon Bedrock model access in the stack Region for the model you choose; the default `global.anthropic.claude-sonnet-4-6` is a global inference profile; any model id can be set, see [Choose a model](#choose-a-model). Submit the Anthropic use case details once in the Amazon Bedrock console before the first chat. After the deploy, and before the first chat, check the model as described in [First run](#first-run). A new account may start with low tokens-per-minute quotas for the model: check Service Quotas and request an increase if chat is throttled | chat and the scan summary call the model |
| A Lambda concurrency limit of at least 111, or `--parameters AgentReservedConcurrency=0` | the stack reserves 10 executions for the agent and 1 for the scanner, and Lambda keeps 100 unreserved. New accounts start at 10: check with `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions` |
| The API Gateway logging setting of the account in the stack Region | the stack creates a role for API Gateway logs and names it in the account setting of the Region, which belongs to the account and the Region, not to one API. If other REST APIs of that Region log through another role, check that first (`aws apigateway get-account --region <region> --query cloudwatchRoleArn`); Clean up says what stays after a destroy |
| Node.js 20 or later and npm | the CDK app and the console build |
| Python 3 with `pip` and network access | the CDK app bundles the Lambda dependencies locally with `pip` (Linux wheels for Python 3.12, whatever your host). If that fails and Docker is running, it falls back to a Docker build. Set `SERVICE_QUOTA_AGENT_PYTHON` to pick the interpreter; the scripts in `scripts/` need Python 3.10 or later, and the Python test suites need 3.12 or later |
| AWS CLI v2 | sign-in setup, spoke deployment and the verification script |
| A bootstrapped CDK environment | CDK deployments need the bootstrap stack, once per account and Region. The command runs the CDK app, so run it after `npm run install:all` and `npm run build` (step 3 of [Install](#install)): `(cd source/resources && npx cdk bootstrap)` |
| For an organization: all features enabled, trusted access for CloudFormation StackSets (`aws cloudformation describe-organizations-access` must print `ENABLED`), and the management account or a delegated administrator for StackSets | the onboarding stack ([docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md) has the commands) |
| A support plan that allows the AWS Support API (AWS Business Support+, AWS Enterprise Support or AWS Unified Operations), only if you want the Trusted Advisor tool to return data | the `trusted_advisor` plug-in and the spoke parameter `EnableTrustedAdvisor` read the Trusted Advisor service-limit checks through the [AWS Support API](https://docs.aws.amazon.com/awssupport/latest/APIReference/Welcome.html); on the Basic plan the Service Limits checks are visible in the Trusted Advisor console only (see the [Trusted Advisor documentation](https://docs.aws.amazon.com/awssupport/latest/user/trusted-advisor.html)), so the tool answers that it is unavailable instead of failing |
| The Python package `diagrams` and Graphviz, only if you change a diagram | contributors regenerate the pictures with the scripts in `docs/images/diagrams/` (`pip install diagrams==0.25.1`, `dot` and `neato` on the `PATH`; run them from the solution folder); the PNG files are committed, so nobody needs them to read the documents |

The CDK commands and the `aws` commands use the Region of your profile or of the shell variable `AWS_REGION`: set it before the first command. `scripts/verify_deployment.py` does not read it and takes `--region`.

## Deploy

### Install

Get the solution folder first (clone the repository that contains it, or download that folder).

Four commands. Run the commands from the folder that contains `package.json` (the root of this solution, for example the folder AI-ML/multi-account-quota-agent when you cloned the collection repository):

```bash
npm run install:all
npm run build
(cd source/resources && npx cdk bootstrap)    # once per account and Region
npm run deploy -- -c stackName=service-quota-agent --parameters AlertEmail=you@example.com
```

The other commands of this README that name a path also run from that folder.

If you already know the AWS organization you will onboard, pass its id now. The default keeps organization onboarding
off, and a first attempt to register an organization would answer HTTP 409 until you update the stack:

```bash
npm run deploy -- -c stackName=service-quota-agent --parameters AllowedOrganizationIds=o-abcde12345
```

1. `npm run install:all` runs `npm ci` in `source/resources` and `frontend`.
2. `npm run build` builds the console into `frontend/build` and type-checks the CDK app.
3. `npx cdk bootstrap`, run in `source/resources`, prepares the account and Region for CDK deployments. It runs the CDK app, so it needs steps 1 and 2. Skip it when the environment is bootstrapped already.
4. `npm run deploy` runs `cdk deploy`. Everything after `--` goes to `cdk deploy`. CDK asks you to approve the IAM changes of the stack before it creates them; in a shell that cannot answer, such as a script, add `--require-approval never` after the `--`.

`-c stackName=<name>` is the CDK context for the stack name (default `service-quota-agent`; 2 to 31 lowercase letters, digits
and hyphens, starting with a letter, and not containing `aws`, `amazon` or `cognito`, because it becomes part of the
Cognito sign-in domain). Stack parameters are passed with `--parameters Name=Value`; the full list is in the
[configuration reference](#configuration-reference). `npm run synth` writes the template without deploying. `npm run test` runs
the CDK, console and agent test suites; `python -m pytest scripts/tests` runs the tests of the scripts and documents (see
[Testing without AWS](#testing-without-aws)).

When the deploy finishes, the stack outputs include the console address (`FrontendUrl`), the user pool
(`UserPoolId`), the model ids in use (`EffectiveModelId` and `EffectiveProactiveModelId`) and the command for deploying
a spoke (`SpokeDeployCommand`). Read them again at any time:

```bash
aws cloudformation describe-stacks --stack-name service-quota-agent --query 'Stacks[0].Outputs'
```

The first deployment bundles the Python dependencies and takes several minutes.

### Choose a model

`ModelId` is free text. It takes a Bedrock model id or an inference profile id (never an ARN), at most 128 characters,
and the default is `global.anthropic.claude-sonnet-4-6`. `ProactiveModelId` (default empty) is the model of the scan
summary and of event analyses; empty means the same model as `ModelId`. A global inference profile may process requests
in any supported commercial Region; use a profile with a geography prefix such as `us.`, `eu.`, `au.` or `jp.` to keep
processing inside one geography. Look up the id of another model in the Region of your stack:

```bash
aws bedrock list-foundation-models --region <region> --by-output-modality TEXT --by-inference-type ON_DEMAND \
  --query "modelSummaries[?modelLifecycle.status=='ACTIVE' && responseStreamingSupported].[modelId,providerName,modelName]" --output table
aws bedrock list-inference-profiles --region <region> --type-equals SYSTEM_DEFINED \
  --query "inferenceProfileSummaries[?status=='ACTIVE'].[inferenceProfileId,inferenceProfileName]" --output table
```

To change the model, run the same CDK command with the new values; CDK keeps the previous value of every parameter you
do not name:

```bash
npm run deploy -- -c stackName=<stack> --parameters ModelId=<id> --parameters InputUsdPerMillion=<price> --parameters OutputUsdPerMillion=<price>
```

If you also deployed the spoke demo (see [Add accounts or an organization](#add-accounts-or-an-organization)), repeat the
demo context on this command, as shown there.

In the console you can instead choose CloudFormation, the stack, **Update**, **Use existing template**, and change the
parameters. `aws cloudformation deploy` cannot deploy this template, because it references assets. Enter the prices from
the Amazon Bedrock pricing page; at 0 only the default model is priced and any other model shows "price not set" with no
term in the spend alarm. After a change, check the model as described in [First run](#first-run) and choose **Clear chat**. Token usage and cost of the default, the three id shapes and the error reasons are in
[docs/MODELS.md](docs/MODELS.md). Inference profile ARNs and application inference profiles are not supported in this release.

### First run

After the deploy: create a user, sign in, choose **Scan fleet** on the Dashboard to start one fleet scan so the quota lists are cached, then ask questions. Add
other accounts when you want them read.

Self sign-up is disabled. An administrator creates users and puts them in one of two Cognito groups:
`quota-approvers` can register accounts and organizations, create workloads, start fleet scans, request quota
increases (when enabled) and read every user's audit records; `quota-viewers` can ask questions, run pipelines and
read dashboards and sees only their own runs and records.

```bash
POOL=$(aws cloudformation describe-stacks --stack-name service-quota-agent \
  --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)

aws cognito-idp admin-create-user --user-pool-id "$POOL" --username you@example.com \
  --message-action SUPPRESS \
  --user-attributes Name=email,Value=you@example.com Name=email_verified,Value=true
aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username you@example.com \
  --password '<12 or more characters with upper, lower, digit and symbol>' --permanent
aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL" --username you@example.com \
  --group-name quota-approvers
```

Open the `FrontendUrl` output and sign in. Use `quota-viewers` for people who only ask questions. Multi-factor
authentication is optional by default; set `MfaMode=REQUIRED` to enforce it.

**Check the model.** Before the first chat, make sure the model answers in the stack Region. In a production account, read the
model id from the `EffectiveModelId` output of the stack and ask one question in **Chat**. On a test or demo stack you can run
the acceptance script instead. It creates four temporary Cognito users (one an approver) and leaves audit records, so do not
run it in an account that holds real users (what a run changes is in [Demo walkthrough](#demo-walkthrough)):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install boto3==1.43.109 requests==2.34.2
python scripts/verify_deployment.py --stack <stack> --region <region> --only model
```

Quota lists of the larger services (Amazon Bedrock lists over a thousand quotas) take longer to read than an interactive
answer may spend, so they are cached for four hours and refreshed by the scheduled fleet scan. After the first deployment,
sign in as an approver and choose **Scan fleet** on the **Dashboard** (or call `POST /fleet/scan`); until it has run, the first
broad questions may report the biggest services as incomplete.

### Add accounts or an organization

Registering an organization in the console or with `PUT /organizations/{org_id}`, after `AllowedOrganizationIds`
allow-lists its id, is how you give an organization id when you configure the solution. Account ids work as before.

**An organization.** The hub imports the member accounts of an AWS organization; each member still needs the read-only
role, which one service-managed StackSet rolls out to the OUs you choose.

1. Set `AllowedOrganizationIds=<o-id>` (see [Install](#install)).
2. In the console open **Accounts**, choose **Add account or organization**, and enter the organization id. The wizard
   asks which account holds the organization reader role (the management account or a delegated administrator), which
   OUs to include, and shows the external id **once**: it is one value for the whole organization and is not a secret.
3. Deploy `spoke/service-quota-agent-org-onboarding.template.yaml` once, in the management account or the delegated
   administrator (the parameters and resources are listed below).
4. Choose **Verify**, then **Check accounts** (a dry run that writes no account), wait until the StackSet instances are
   `CURRENT`, then choose **Import**. Imported accounts have the status Pending role until their role verifies. After
   this first import, the scheduled sync imports the accounts that join the scope without another decision.

Parameters of the onboarding template:

| Parameter | Default | Allowed | Meaning |
|---|---|---|---|
| `DeployedIn` | ManagementAccount | ManagementAccount, DelegatedAdmin | ManagementAccount when this stack runs in the management account of the organization. DelegatedAdmin when it runs in an account registered as a delegated administrator for CloudFormation StackSets. |
| `HubAccountId` | required | pattern `^[0-9]{12}$` | 12-digit id of the account that runs Multi-Account Quota Agent. |
| `HubAgentRoleArn` | required | pattern `^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$` | ARN of the agent role in the hub account (stack output AgentRoleArn). |
| `HubScannerRoleArn` | required | pattern `^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$` | ARN of the fleet scanner role in the hub account (stack output ScannerRoleArn). |
| `ExternalId` | required | pattern `^[A-Za-z0-9+=,.@:/_-]+$` | External id returned once when the organization is registered in Multi-Account Quota Agent. One value for the organization reader role and for every account that the StackSet reaches. Not a secret. |
| `CreateOrgReaderRole` | true | true, false | Create the organization reader role in this account. Set to false when the account is not the management account or a delegated administrator for CloudFormation StackSets, or when the role exists already. |
| `CreateSpokeStackSet` | true | true, false | Create the StackSet that deploys the spoke role. Set to false if you roll service-quota-agent-spoke.template.yaml out with your own pipeline (use TrustMode=PrincipalArnCondition and the same external id). |
| `EnableDiagnosticReads` | false | true, false | Let the Multi-Account Quota Agent hub run CloudWatch Logs Insights queries and CloudTrail event lookups in every member account. Leave it false unless you want the throttle and event-correlation tools in all of them. |
| `TargetOrganizationalUnitIds` | empty | pattern `^$\|^(ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}\|r-[0-9a-z]{4,32})(,(ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}\|r-[0-9a-z]{4,32})){0,584}$` | Comma-separated ids of the OUs that receive the spoke role, or the id of the organization root (r-...) for every account. A parent OU includes its child OUs. Leave empty to create no StackSet. |
| `SpokeRegion` | us-east-1 | pattern `^[a-z]{2}(-[a-z]+){1,16}-[0-9]{1,2}$` | The one Region in which the StackSet creates the spoke role in each account. IAM roles are global, so one Region is enough. |
| `StackSetName` | ServiceQuotaAgent-Spoke | pattern `^[a-zA-Z][a-zA-Z0-9-]{0,127}$` | Name of the StackSet. |
| `EnableTrustedAdvisor` | true | true, false | Allow reading Trusted Advisor service limit checks in the member accounts (needs a support plan that allows the AWS Support API to return data). |

Resources it creates:

| Resource | Type | Created when |
|---|---|---|
| `OrgReaderRole` | `AWS::IAM::Role` | CreateOrgReaderRole is true |
| `SpokeStackSet` | `AWS::CloudFormation::StackSet` | CreateSpokeStackSet is true and TargetOrganizationalUnitIds is not empty |

Every command and the troubleshooting are in [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md).

**A single account.** A spoke is any AWS account, in any organization, that you want Multi-Account Quota Agent to read. The hub never
holds standing credentials for it: it assumes a read-only role that trusts exactly the hub's agent role (and optionally
its scanner role) and requires an external id.

1. **Register it in the hub.** As an approver, open **Accounts**, choose **Add account or organization**, enter the
   12-digit id, an alias, the Regions to read and the groups that may use it. The external id is shown once. (API:
   `PUT /accounts/{account_id}`.)
2. **Deploy the spoke template** in the spoke account, by one of three paths. Template: `spoke/service-quota-agent-spoke.template.yaml`;
   parameters: `HubAccountId`, `HubAgentRoleArn`, `HubScannerRoleArn`, `ExternalId`, `SpokeRoleName`, `TrustMode`, `AllowIncreaseRequests`, `IncreaseRegions`, `EnableTrustedAdvisor`, `EnableLogsInsights`, `EnableCloudTrailLookup`.
3. **Verify** from the Accounts page (`POST /accounts/{account_id}/verify`). The status becomes `active` or shows
   the reason.

**Path 1, one CLI command** (the `SpokeDeployCommand` stack output prints it with the hub values filled in):

```bash
aws cloudformation deploy --template-file spoke/service-quota-agent-spoke.template.yaml \
  --stack-name service-quota-agent-spoke --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides HubAccountId=<hub account id> \
    HubAgentRoleArn=<AgentRoleArn output> \
    HubScannerRoleArn=<ScannerRoleArn output> \
    ExternalId=<external id shown at registration>
```

**Path 2, a StackSet** for many accounts (service-managed permissions for an organization, self-managed for
accounts outside it): [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md) has the `create-stack-set` and
`create-stack-instances` commands.

**Path 3, the console:** in the spoke account choose CloudFormation, **Create stack**, upload
`spoke/service-quota-agent-spoke.template.yaml`, enter the parameters and acknowledge the IAM role.

To try the path without a second account, deploy the hub together with a demo stack that deploys the same template in the
hub account. The app then has two stacks, so the command names both with `--all`, and every `--parameters` is qualified
with the stack it belongs to:

```bash
EXT=$(openssl rand -hex 16)
npm run deploy -- --all -c stackName=service-quota-agent -c deploySpokeDemo=true -c spokeExternalId=$EXT \
  --parameters service-quota-agent:AlertEmail=you@example.com
```

The demo stack is `<stack>-spoke-demo`. The role it creates is named `ServiceQuotaAgentSpokeRole`, a name that is global to the
account, so the demo cannot be deployed next to another Multi-Account Quota Agent stack in the same account. Once the demo stack exists,
repeat the same context (`--all -c deploySpokeDemo=true -c spokeExternalId=$EXT`, each `--parameters` qualified by its
stack) on every later deploy of the hub: the demo stack imports two outputs of the hub stack, and CloudFormation does not
let an update remove an output that another stack imports.

### Create a workload

A workload is a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan. As an
approver, open **Workloads**, choose **Create workload**, give it a name, pick services from the catalog (or type a
service code), choose accounts (all you can scan, ids, an organization or an OU) and Regions, and create it. Choose
**Scan now** to fill the dashboard; otherwise the next scheduled scan does. Model production and test as two workloads of
different accounts, OUs or Regions: quotas belong to an account and a Region, so two workloads that share an account, a
Region and a service show the same quota in both dashboards and cannot separate two environments. [docs/WORKLOADS.md](docs/WORKLOADS.md) has the limits, the dashboard fields and who sees what.

## Usage

### Console pages

| Page | What it does |
|---|---|
| Dashboard | The overview of all workloads, and the latest pipeline run in this browser |
| Workloads | Create, edit and delete workloads (approvers); open a workload dashboard |
| Pipeline | Run detect, predict, diagnose, act and report over services, accounts and Regions; a run started here only recommends quota increases |
| Chat | Ask in plain language; choose a workload to scope the question |
| Runs | The pipeline runs you started (approvers see all) |
| Accounts | Accounts and organizations: register, verify, sync, import |
| About | What this deployment is, the AI model in use, capabilities and limits |

### Ask a question

Open **Chat** and ask in plain language, or name a tool to be exact. Two prompts that work on any account:

```text
Use scan_live_quotas for the lambda service with threshold_pct 0 and show usage against limit as a table.
```

```text
Use predict_exhaustion for service_code lambda, quota_code L-B99A9384 with 14 days of history and explain the confidence.
```

Under each answer the console shows a `trace:` id and a list-price cost estimate ("price not set" for a model without a
price). The trace id finds every audit record of the request (see [Audit](#audit)). On a quiet account the forecast has
low confidence and says so. The **Pipeline** page runs the detect, predict, diagnose, act and report sequence over the
default services, or the ones you choose, and **Runs** lists the results. The page only recommends quota increases; it
never submits one.

### Call the API

Every route except `GET /health` takes the ID token of a signed-in user in the `Authorization` header, with no prefix. To
call the API from a shell, read the endpoint and get a token for a user that you created in [First run](#first-run):

```bash
STACK=service-quota-agent
out() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(out ApiEndpoint); API=${API%/}      # the output ends with a slash
ID_TOKEN=$(aws cognito-idp admin-initiate-auth --user-pool-id "$(out UserPoolId)" --client-id "$(out UserPoolClientId)" \
  --auth-flow ADMIN_USER_PASSWORD_AUTH --auth-parameters '{"USERNAME":"you@example.com","PASSWORD":"<your password>"}' \
  --query AuthenticationResult.IdToken --output text)
curl -sS -H "Authorization: $ID_TOKEN" "$API/model"
```

The token is valid for 60 minutes. The approver routes (register accounts and organizations, create workloads, start fleet
scans) need a user in the group `quota-approvers`. With `MfaMode=REQUIRED` the sign-in call returns a challenge and no
token; use the console then. The `curl` examples of [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md) and
[docs/WORKLOADS.md](docs/WORKLOADS.md) use `$API` and `$ID_TOKEN` in the same way.

### Demo walkthrough

[docs/DEMO.md](docs/DEMO.md) is a timed eight-minute script with the exact prompts and the evidence to show.

The verification script is meant for a test or demo deployment. Every real run, also one limited with `--only`, creates
four temporary Cognito users in the user pool of the stack, one of them in the approver group, and deletes them when it
ends. A full run also subscribes a queue to the alert topic, creates and deletes workloads, starts a fleet scan (the scan
can send its summary to the subscribers of the alert topic) and writes audit records that stay; with a demo spoke it also
registers and removes an account. [scripts/README.md](scripts/README.md) describes the changes in detail and lists the
permissions the operator needs, and `--dry-run` prints the plan without calling anything.

Check a deployment before you show it:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install boto3==1.43.109 requests==2.34.2
python scripts/verify_deployment.py --stack service-quota-agent --region <region> --no-model-calls
```

`--no-model-calls` skips the checks that spend Bedrock tokens. The suite's flags: `--archive-wait`, `--audit-wait`, `--cloudtrail-wait`, `--dry-run`, `--fleet-wait`, `--json`, `--list`, `--metrics-wait`, `--no-model-calls`, `--no-update-spoke`, `--only`, `--org-external-id`, `--org-reader-role-arn`, `--org-sync-wait`, `--organization-id`, `--profile`, `--region`, `--skip`, `--skip-organizations`, `--spoke-external-id`, `--spoke-role-arn`, `--spoke-stack`, `--stack`, `--strict`, `--test-alarm-notification`, `--workload-wait`.

## Permissions

The IAM permissions of the solution, by identity. [docs/PERMISSIONS.md](docs/PERMISSIONS.md) lists every statement with its
actions, resources and conditions.

| Identity | What it can do | Details |
|---|---|---|
| Deployer | Create the stack and its IAM roles; for the organization stack, create a StackSet and a role | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |
| Hub agent role | Serve the API: read quotas, append audit records, read and write the registry, call Amazon Bedrock for the configured model ids, assume spoke roles | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |
| Hub scanner role | Run the scheduled scan and the organization sync: read quotas, call the scan model, assume spoke roles; no write access to external ids | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |
| Spoke role | Read-only in each monitored account; trusts the two hub roles and requires an external id | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |
| Organization reader role | Six read-only AWS Organizations actions in the management account or a delegated administrator | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |
| StackSet | Service-managed roles that CloudFormation creates to roll the spoke role out | [docs/PERMISSIONS.md](docs/PERMISSIONS.md) |

By default no statement in the spoke and organization templates is a write action; the reads are not limited to quota
data, and the fleet rollout leaves out Logs Insights and CloudTrail reads unless you enable them. Tests:
`test_spoke_templates_allow_only_read_actions` and `test_fleet_stackset_parameters_disable_diagnostic_reads`
(see [docs/SECURITY_SCOPE.md](docs/SECURITY_SCOPE.md)).

## Cost

The per-question figure is **measured** (the default build, version 1.1.0: 5 questions on 2026-10-15, 08:11 to 08:13 UTC, prompt caching on and warm; the request charges are modelled; see docs/COST_ESTIMATE.md), priced at list.

Labels: **Measured** is read from CloudWatch or Lambda logs on a deployed stack; **Modelled** is arithmetic on list prices,
or a measured value extended past what was measured; **Assumed** is an input nobody checked.

There are two parts.

- **Fixed:** what the stack costs with nobody asking questions (web ACL and rules, three customer managed keys, alarms, a
  dashboard, custom metrics, the scheduled scan's CloudWatch reads and Lambda time, and a ceiling for the scan's
  summarizing model calls that applies only when a scan finds new quotas near their limit). About
  **29.02 USD per month** at US list prices, counted from the stack template and modelled from stated
  assumptions (the split is in section 2 of [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md)); about
  21.68 USD with the free tiers of a new account.
- **Variable:** model tokens plus a small amount of Lambda, Guardrail and API charges, about
  **0.023 USD per simple question** (measured on `global.anthropic.claude-sonnet-4-6`, the default model, with a
  warm prompt cache). The first question after five quiet minutes writes the prompt cache again and costs about
  0.046 USD (Modelled).

```text
per_question = bedrock + lambda + guardrail + requests
monthly      = fixed + per_question x questions_per_day x 30
bedrock      = (input x price_in + output x price_out + cache_read x price_cache_read + cache_write x price_cache_write) / 1,000,000
```

Here `input` counts only the input tokens that are not served from the prompt cache. The cache prices are 0.1 times
`price_in` for a read and 1.25 times `price_in` for a write. `requests` (API Gateway, WAF, X-Ray, logs and DynamoDB
writes) is about 0.00003 USD (Modelled). The full formula with the worked numbers is in [docs/COST.md](docs/COST.md).

| Questions per day | Fixed (USD per month) | Answers (USD per month, warm cache) | Total (USD per month) |
|---|---|---|---|
| 10 | 29.02 | 6.97 | 35.99 |
| 50 | 29.02 | 34.87 | 63.89 |
| 200 | 29.02 | 139.46 | 168.48 |
| 1,000 | 29.02 | 697.31 | 726.33 |

A deployment that is asked a few questions an hour pays closer to the cold figure of 0.046 USD an
answer (Modelled) than to the warm figure that this table uses.

The monthly figures price the default (global) profile, assume a 30-day month and use list prices without free tiers. The
measurement is five simple demo questions on a warm function with prompt caching on. It was made on 2026-10-15 on a stack deployed from the default build of version 1.1.0 on 2026-10-14. The agent code changed after that deployment only in comments, the version string, a printed command, a greeting and one sentence of a tool description; the tool description is part of the cached prompt, so its effect on the token count was not measured. Read the per-question figure as a
floor: a question that calls several tools with long results costs more, and a cold prompt cache with long answers costs
more than three times as much (the "high" column in [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md)).

**By model.** The tokens of an answer are Measured on one stack with the default model; the default row is Measured and the price of every other model is Modelled from its list price.

| Class | Profile | Input | Output | Cache read | Cache write | Bedrock USD per answer with caching | without caching | Label |
|---|---|---|---|---|---|---|---|---|
| sonnet | `us.anthropic.claude-sonnet-4-6` | 3.30 | 16.50 | 0.33 | 4.125 | 0.0212 | 0.0570 | tokens Measured on the global profile, price Modelled |
| sonnet | `global.anthropic.claude-sonnet-4-6` (the default) | 3.00 | 15.00 | 0.30 | 3.75 | 0.0193 | 0.0518 | Measured (tokens and cache of the default build, warm cache; list price) |
| haiku | `us.anthropic.claude-haiku-4-5-20251001-v1:0` | 1.10 | 5.50 | 0.11 | 1.375 | 0.0071 | 0.0190 | Sonnet tokens reused, price Modelled, untested |
| haiku | `global.anthropic.claude-haiku-4-5-20251001-v1:0` | 1.00 | 5.00 | 0.10 | 1.25 | 0.0064 | 0.0173 | Sonnet tokens reused, price Modelled, untested |
| other | any other model id | Pin | Pout | 0.1 x Pin | 1.25 x Pin | (3,218 Pin + 12,035 x 0.1 Pin + 0 x 1.25 Pin + 403 Pout) / 1e6 | (15,253 Pin + 403 Pout) / 1e6 | Assumed (other tokenizers and models without caching differ) |

The model card of Claude Haiku 4.5 listed an end of life no sooner than 2026-10-16
and a Legacy period of at least 6 months when it was read on 2026-10-16. Read the lifecycle block of the model card before you choose it
([docs/MODELS.md](docs/MODELS.md#lifecycle-and-end-of-life)).

A model without a price in the table is not priced by Multi-Account Quota Agent: enter its prices in `InputUsdPerMillion` and
`OutputUsdPerMillion`, or the console shows "price not set" ([docs/MODELS.md](docs/MODELS.md)).

**By number of accounts.** The model does not grow with the number of accounts; the scheduled scan does. At the default
schedule one account in one Region costs about 2.88 USD a month in CloudWatch reads (Assumed). One scan run covers about
3,000 account-Region-service tasks, so what you pay today for a large fleet is capped by run capacity (about 376 USD a
month at the 3-hour default and an assumed 2 seconds a task, 751 USD at 1 second), and what you would pay if every scan of
1,000 accounts completed is 2,880 USD in one Region (Assumed). Runs to cover the fleet = ceil(accounts x Regions x
services / 3,000): 1,000 accounts and 23 services need 8 runs (24 hours at the 3-hour default) in one Region and 23 to 24
runs (about 70 hours) in three. Levers, in order of effect: workload scoping, `FleetScanSchedule`, the Regions per account and the OUs you
import. Importing a large organization multiplies the scan bill unless you scope it: create workloads for the accounts
you care about, then turn the scan of All accounts off ([docs/IMPLEMENTATION_GUIDE.md](docs/IMPLEMENTATION_GUIDE.md),
section 7.6). Each registered organization also writes four custom metrics while organization onboarding is on, up to
12 USD a month for 10 organizations (Modelled). The estimate models no charge for AWS Organizations calls or for StackSets
(Assumed): the AWS Organizations FAQ says that the service is offered at no additional charge, and the CloudFormation
pricing page does not name StackSets (row LIVE-05 of the [Maturity](#maturity) table; section 10 of
[docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md)).

The controls that bound the bill: a daily request and token cap per user (`UserDailyMaxRequests`,
`UserDailyMaxTokens`), a reserved-concurrency ceiling on the agent (`AgentReservedConcurrency`), a cap on the fleet
scan's model calls (`FleetScanModelMaxPerDay`), an optional different model for scheduled analysis (`ProactiveModelId`),
an hourly Bedrock spend alarm (`BedrockHourlyUsdThreshold`) and a monthly budget (`MonthlyBudgetUsd`). The alarm and the
budget notify; they do not stop anything. The method, the formulas and what was and was not measured are in
[docs/COST.md](docs/COST.md). Measure your own deployment with
`python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions <n>`.

## Audit

[docs/AUDIT.md](docs/AUDIT.md) states this precisely. Summary:

- **What is recorded.** One event per action, written before the response is returned: questions, session clears,
  pipeline runs, increase requests and refusals, scans, account and organization changes, workload changes, role
  assumptions, denied requests, model probes and audit reads. Each carries the caller's Cognito `sub`, user name, e-mail
  address, groups and source IP, a correlation id, the model and token counts, the tools called (name, argument hash,
  duration, status) and SHA-256 hashes and lengths of the prompt and the answer. A failed model call stores the reason
  (`model_config:<reason>` or `model:<reason>`). When a record cannot be written, the answer is still returned and the
  `AuditWriteFailed` metric and alarm report it; a quota increase request is the exception and is refused (see
  [Security and isolation](#security-and-isolation)).
- **What is not recorded.** Prompt and answer text (only hashes and lengths; the code can store a redacted prefix, but the stack has no parameter for it, see [docs/AUDIT.md](docs/AUDIT.md)), tool
  arguments and results, and the reads the agent makes in AWS (those are in CloudTrail under the agent role, or under
  a role session named after the actor in spoke accounts).
- **Where it is stored.** The audit table in your account, and a copy of every event in a versioned S3 bucket with
  Object Lock and its own KMS key. Both stay in your account and Region. Questions and tool results go to Amazon Bedrock;
  with a global inference profile they may be processed in any supported commercial Region.
- **Retention.** `AuditRetentionDays` (default 400) for the time to live (TTL) of the table, for the Object Lock retention of the archive
  and for a lifecycle rule that expires the archive objects after the same number of days and removes noncurrent versions
  the same number of days after they become noncurrent. After that the records are gone unless you copied them elsewhere.
  `AuditLockMode` is `GOVERNANCE` or `COMPLIANCE`; in `COMPLIANCE` nobody, including the root user, can shorten it.
- **Tamper resistance.** The application roles may only put, get and query audit items and are explicitly denied
  update and delete; writes are conditional, so a record cannot be overwritten; the table stream feeds the
  Object Lock bucket, so a later change by someone else leaves a copy; point-in-time recovery and deletion protection
  are on. This does not protect against an account administrator in `GOVERNANCE` mode or give you a copy in a second
  account; the document names the two measures: `COMPLIANCE` mode and replication of the bucket to a separate account.
- **Query and export.** The Runs and Accounts pages and `GET /audit/events` (your own events; approvers see all).
  Directly: `aws dynamodb query` on the `corr` index for one request or the `actor-time` index for one person, and
  `aws s3 sync` of the archive bucket for a full export as JSON Lines.

## Security and isolation

- **Authentication.** Cognito user pool, administrator-created users, a 12-character password policy, optional or
  required authenticator-app (TOTP) MFA, authorization code flow, 60-minute tokens, revocable refresh tokens.
- **Authorization.** Two groups. Authorization is enforced in the Lambda and the tools on the claims of the validated
  token, never by the model.
- **Between users.** Sessions are keyed by the caller's `sub`; runs and audit events are visible to their owner and
  to approvers; usage caps are per user.
- **Between accounts.** A user sees a registered account only if their groups intersect its `allowed_groups`;
  approvers see all; an unregistered account id is refused even if a role exists. Imported organization accounts follow
  the same rules. A workload grants no access. The hub's own account is the exception: every signed-in user can use it,
  including the tools that read CloudTrail events and Lambda log groups, so deploy the hub in an account whose activity you
  are willing to show.
- **Spoke roles.** Read-only, trusted by exact role ARN (or, in fleet mode, by the hub account and the role ARNs through
  a condition) plus an external id, with session names and tags that name the actor in the spoke's CloudTrail.
- **Model safety.** A Bedrock guardrail (a prompt-attack filter on input; content filters for sexual, hate, violence, insults and misconduct content; blocking of AWS access keys, secret keys, card numbers and passwords; anonymization of e-mail addresses), a published guardrail version rather than
  the draft, a fixed tool set, and names of imported accounts and organizational units kept out of the system prompt.
- **Edge.** A regional WAF with managed rule groups and a per-IP rate rule on the API, API Gateway throttling, TLS
  only, CloudFront in front of a private S3 bucket. The body-size rule of the common rule set only counts requests,
  because a workload or an organization can legitimately send more than 8 KB; the agent refuses a body above 128 KiB
  with HTTP 413.
- **Data at rest.** KMS keys for logs and the audit archive, encrypted tables, public access blocked, SSL enforced.
- **What it is not.** One deployment is one trust domain: do not share it between unrelated tenants. Approvers see
  everything. Read [docs/ISOLATION.md](docs/ISOLATION.md) and [docs/SECURITY_SCOPE.md](docs/SECURITY_SCOPE.md), and test it
  on a test or demo stack with `python scripts/verify_deployment.py --stack <stack> --region <region> --only isolation`.

Quota increase requests are off (`AllowQuotaIncrease=false`). When on, only approvers can use them, the event is audited
before the AWS call (the call is refused when that record cannot be written, whatever `AUDIT_FAIL_CLOSED` says), a pending
request for the same quota is refused, and a request above five times the current value (`MAX_QUOTA_INCREASE_MULTIPLE`) is
refused; the cap is not checked for a quota whose current value is 0. There are two paths:

- **In the chat,** the first call for a request only prepares it and a later message of the same approver within 10 minutes
  submits it (a safeguard, not an authentication of the person). The chat tool has no way around the cap.
- **In the API,** an approver can send `POST /pipeline` with `auto_increase` set to true in the body. With the flag on, the
  act step then submits up to five requests per run, each for 1.5 times the current limit of an adjustable quota whose
  usage is at 80 percent or more, without a second message. For a caller who is not an approver, or on a deployment with
  the flag off, the run only recommends and says so in `config.auto_increase_note`. The console always sends
  `auto_increase` as false, so a run started there only recommends.

For an account that you registered, the spoke role must also allow increases: its stack parameter `AllowIncreaseRequests`
is `false` by default. When it is `true`, the role may request increases only for quotas of its own account and only in the
Regions that the parameter `IncreaseRegions` lists (the Region of the spoke stack when the list is empty), so list every
Region that you registered for the account. Neither path was run on AWS with the flag on.

## Hardening checklist

The defaults let a first deployment work in a few minutes. Decide each of these before you point Multi-Account Quota Agent at
accounts that matter:

| Area | Default | For production |
|---|---|---|
| Audit retention | `AuditLockMode=GOVERNANCE`: a principal with the bypass permission can shorten or remove the lock | `COMPLIANCE`, which nobody can shorten, including the root user. Locked objects cannot be deleted before their retention date, so choose it deliberately |
| Audit copy | One archive bucket in the hub account | Replicate the archive bucket to a bucket in a separate account ([docs/AUDIT.md](docs/AUDIT.md)); this stack does not build that copy |
| Sign-in | `MfaMode=OPTIONAL` | `MfaMode=REQUIRED` |
| Spoke accounts | `AllowedSpokeAccountIds` is empty: the hub may assume the spoke role name in any account | List the 12-digit ids of the accounts you register (at most 25) |
| Organizations | `AllowedOrganizationIds` is empty: organization onboarding is off | List only the organizations you onboard (at most 10). Whoever controls OU placement in an organization controls which accounts can be imported, so keep OU changes with its owners |
| Organization-wide external id | One value for the whole organization; it is not a secret (AWS does not document that CloudFormation hides it in `describe-stack-set`, and the trust policy of the role shows it) | Rotate it by hand when staff leave ([docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md)) |
| Allow-list enforcement | With organizations listed, the account allow-list is enforced by Multi-Account Quota Agent, not by IAM | Keep the trust policy of each spoke role as the boundary and consider a resource control policy in the target organization |
| Alerts | `AlertEmail` is empty: no e-mail for alarms or the budget | Set it and confirm the SNS subscription |
| Spend | The spend alarm and the budget only notify; per-user daily caps apply | Set `MonthlyBudgetUsd`, `BedrockHourlyUsdThreshold`, `UserDailyMaxRequests` and `UserDailyMaxTokens` for your usage; set both price parameters when you change `ModelId` |
| Model location | `ModelId` is a global inference profile, which may process requests in any supported commercial Region | Use a profile with the prefix of your geography (`us.`, `eu.`, `au.`, `jp.`) if prompts must stay in a geography |
| Quota increases | `AllowQuotaIncrease=false` | Leave it off until the approval process around it is defined. When it is on, an approver can submit through the chat (two messages) and through `POST /pipeline` with `auto_increase` (one call) |
| Hub account | Every signed-in user can ask about the hub's own account, including CloudTrail principals and Lambda throttling logs | Deploy the hub in a dedicated account |
| Tenancy | One deployment is one trust domain; approvers see every user's records | Do not share a deployment between unrelated teams or customers |
| IAM | The roles are written for this sample | Review `source/resources/lib/agent-policies.ts`, `spoke/service-quota-agent-spoke.template.yaml` and `spoke/service-quota-agent-org-onboarding.template.yaml` against your own policies |

## Plug-ins

A plug-in adds a usage source for quotas that have no usage metric, an extra tool for the chat agent, or a
notifier for the fleet scan. Plug-ins load from the `Plugins` parameter and are health-checked; a plug-in that fails to
load or throws is skipped and reported by `GET /plugins` and the About page. A slow plug-in still spends the time budget
of the request.

| Id | Kind | What it does |
|---|---|---|
| `bedrock_usage` | usage_provider | Bedrock usage provider. |
| `eventbridge_notifier` | notifier | Puts one EventBridge event per finding (plus a scan summary event) on an event bus. |
| `slack_notifier` | notifier | Posts a scan summary to a Slack incoming webhook. |
| `sns_notifier` | notifier | Publishes a scan summary to an SNS topic (email, SMS, Lambda, chat bridges subscribe to it). |
| `trusted_advisor` | tool | Trusted Advisor service-limit tool. |

To write one: implement a class with `id`, `name`, `version`, `kind`, `required_iam`, `healthcheck()` and the method
of its kind (`supports` and `get_usage`, `tools`, or `notify`), put the module in the Lambda bundle, and enable it
with `module:<python module>:<Class>` in the `Plugins` JSON. Get AWS clients only through the factory you are
given, so authorization and role assumption apply. [docs/PLUGINS.md](docs/PLUGINS.md) has a complete webhook
notifier, a tool and a usage provider, and how to test them without AWS. The interfaces are in
`source/lambda/services/quotaIntelligenceAgent/src/plugins/base.py`.

## Service catalog

`source/lambda/services/quotaIntelligenceAgent/src/catalog/services.json` lists 64 AWS service codes in
11 categories. 23 are marked `default`: those are scanned when a pipeline run
or the fleet scan names no services. Edit the `default` flags and redeploy to change them; name services in a
request, or in a workload, to override them. Usage comes from each quota's own CloudWatch metric, then from a usage-provider
plug-in, and a quota with neither is listed without utilization. [docs/SERVICES.md](docs/SERVICES.md) explains the
sources, severity levels, the Bedrock quota handling and how to check a service that may expose no quota data.

The agent's tools: `analyze_usage_trend`, `compare_accounts`, `correlate_events`, `estimate_cost_impact`, `fleet_overview`, `quota_health_summary`, `list_accounts`, `scan_live_quotas`, `get_quota_history`, `multi_region_rollup`, `predict_exhaustion`, `get_quota_details`, `request_quota_increase`, `analyze_throttle_events`, `what_if_simulation`, `list_workloads`, `workload_overview`. The Trusted Advisor plug-in, enabled by default, adds `trusted_advisor_service_limits`.

API routes (all except `/health` need a Cognito token):

| Method | Path |
|---|---|
| POST | `/query` |
| POST | `/pipeline` |
| GET | `/pipeline/status` |
| GET | `/pipeline/runs` |
| DELETE | `/session/{session_id}` |
| GET | `/audit/events` |
| GET | `/accounts` |
| PUT | `/accounts/{account_id}` |
| DELETE | `/accounts/{account_id}` |
| POST | `/accounts/{account_id}/verify` |
| GET | `/plugins` |
| POST | `/fleet/scan` |
| GET | `/catalog` |
| GET | `/model` |
| GET | `/accounts/summary` |
| POST | `/accounts/resolve` |
| GET | `/organizations` |
| GET | `/organizations/{org_id}` |
| PUT | `/organizations/{org_id}` |
| DELETE | `/organizations/{org_id}` |
| GET | `/organizations/{org_id}/ous` |
| POST | `/organizations/{org_id}/sync` |
| POST | `/organizations/{org_id}/verify` |
| GET | `/workloads` |
| POST | `/workloads` |
| PUT | `/workloads/{workload_id}` |
| DELETE | `/workloads/{workload_id}` |
| GET | `/workloads/{workload_id}/dashboard` |
| GET | `/health` |

## Known limitations

- Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [docs/SERVICES.md](docs/SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it.
  In one account on 2026-10-13, MediaLive, MediaConnect, MediaPackage and MediaStore listed quotas but none with a usage
  metric, MediaTailor listed none, and MediaConvert had a usage metric for 30 of its 74 ([docs/SERVICES.md](docs/SERVICES.md)).
- Organization-wide trust is broader than a list of ids, and with organizations listed the account allow-list is enforced
  by Multi-Account Quota Agent and not by IAM.
- The state table has point-in-time recovery, and deleting the stack deletes it, with your workloads.
- Scans past about 3,000 account-Region-service units cover the fleet in rotation and show partial coverage. Importing a
  large organization multiplies the scan bill unless you scope it: create workloads, then turn the scan of All accounts off.
- Scale was tried only in a small sandbox. One interactive request (chat, pipeline or compare) reads at most 25 accounts
  and one organization import is capped at 2,000 members, but the largest organization tested on AWS had two accounts, and
  a scan that needs several runs to cover a fleet was not tried. The figures for large fleets in
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md) are Modelled or Assumed.
- Inference profile ARNs and application inference profiles are not supported in this release
  ([docs/MODELS.md](docs/MODELS.md)).
- The Maturity table lists the fleet trust shape (`TrustMode=PrincipalArnCondition`) as Partly run on 2026-10-13, in a
  sandbox organization with one member account. The agent role and the scanner role of the hub assumed the spoke role in
  the member account, and an administrator session of the hub account was refused even with the right external id. A role
  in a third account and a wrong external id presented by an allowed hub role were not run.
- The onboarding stack with its service-managed StackSet, and discovery through a delegated administrator, are also Partly
  run on 2026-10-13, in the same organization. The onboarding stack created its StackSet from the management account once
  StackSets trusted access was on, and the member account had one current instance; an account that joins or moves later,
  an organizational unit as the target and a clashing role were not run. Discovery, the import dry run and the import
  worked through the reader role of a delegated administrator; a StackSet created from a delegated administrator was not
  run.
- Discovery through a resource-based delegation policy is documented by AWS as a way to delegate the read actions; it is
  listed as a supported pattern only after its live check passed (the Maturity table then shows Passed and a date), and
  that part of the check was not run.
- The global default model is listed on its model card in the Amazon Bedrock documentation. In one account on 2026-10-13
  its profile was active in us-east-1, eu-west-1, ap-southeast-2, sa-east-1 and ap-south-1, and a direct call with a tool
  configuration succeeded in the first three. Whether it can be called from the Region of your stack is checked by
  `verify_deployment.py --only model` on a test stack (see [First run](#first-run) for a production stack), not assumed.

## Maturity

Items that need real AWS behaviour are listed here with the date of their check. A row that says Passed was observed as
its Note describes. A row that says Partly run ran in part: its Note says which cases ran and which did not. A row that says
Failed ran and did not give the expected result. A row that says Not run is described as designed, not tested on AWS; its
Note says what the check needs and what it decides. 6 of 25 live checks are recorded as passed, 15 as partly run and 4 have not been run. The column What it checks names the check as
designed; the Status and the Note say what ran. Some runs used a build of version 1.1.0 from before the last round of
fixes: the chat turns on other models (LIVE-08 and LIVE-11) and the discovery from the hub account itself (LIVE-16).
The check numbers are stable identifiers: a number is not reused or renumbered when a check is dropped, so the list can have a gap.

| Check | What it checks | Status | Date | Note |
|---|---|---|---|---|
| LIVE-01 | The global inference profile of the default model resolves in five Regions | Passed | 2026-10-13 | Read-only lookups in one account: the global inference profile of the default model, Claude Sonnet 4.6, was ACTIVE in us-east-1, eu-west-1, ap-southeast-2, sa-east-1 and ap-south-1, with the account id in its ARN. A direct call with a tool configuration also succeeded in the first three Regions. |
| LIVE-02 | Service Quotas and CloudWatch data of the AWS Elemental Media Services | Passed | 2026-10-13 | Read-only calls in one account and Region (us-east-1). MediaConvert listed 74 quotas, 30 with a usage metric; MediaLive, MediaConnect, MediaPackage and MediaStore listed quotas with none; MediaTailor none; no CloudWatch metrics in four namespaces. Not counted: elemental-inference, mediapackagev2. |
| LIVE-03 | Every AWS documentation link in the published documents returns 200 | Passed | 2026-10-16 | A plain HTTP GET of the 55 https links in the README, CHANGELOG.md and docs of this solution: 54 answered 200. The one other is the example address hooks.example.com in docs/PLUGINS.md, which is not meant to exist. |
| LIVE-04 | The model look-up commands are accepted in an EU Region | Partly run | 2026-10-13 | The three model look-up commands (list-foundation-models, list-inference-profiles, get-inference-profile) ran in eu-west-1 and their flags were accepted, with text output instead of table. The console model catalog and inference profile pages were not read, so their wording is not checked. |
| LIVE-05 | The pricing pages for AWS Organizations and StackSets, and the list price of the default model, are re-read | Partly run | 2026-10-14 | The AWS Organizations FAQ states the service is offered at no additional charge, and the Price List of 2026-10-12 shows Claude Sonnet 4.6 on the global profile at 3.00 input and 15.00 output USD per million tokens, as in this solution. The CloudFormation pricing page does not name StackSets. |
| LIVE-06 | ListAccounts returns Paths from the management account | Passed | 2026-10-14 | ListAccounts called from the management account of a sandbox organization with an SDK that models the field returned a Paths value for each of its two accounts. No account sat in an organizational unit, and this check did not repeat the call through a delegated administrator. |
| LIVE-07 | Model id shapes, price conditions, the spend alarm of four metrics, the environment envelope and 25 spoke account ids deploy | Partly run | 2026-10-13 | Stack created with the global model id and updated to eu, us and bare ids in one account (us-east-1); CloudFormation accepted the price conditions and the four-metric spend alarm once a Lambda resource policy overflow was fixed. Updates with 25 spoke account ids and at all maxima were not run. |
| LIVE-08 | Bedrock invoke with the shipped profile condition for global, us and eu ids in two Regions (the model probe) | Partly run | 2026-10-15 | The probe passed for the default global id in us-east-1 (after one probe fix) and us-west-2; the IAM simulator accepted both profile ARN forms. Chat turns on the first stack worked for the us, bare Nova Pro and global Sonnet 5.5 ids; the eu id was rejected. No stack in eu-west-1 or ap-southeast-2. |
| LIVE-09 | The CloudWatch dimension value of global and geography profile ids | Passed | 2026-10-13 | After direct model calls in us-east-1, eu-west-1 and ap-southeast-2, the AWS/Bedrock InputTokenCount metric listed the ModelId value exactly as sent, for global., us., eu., au. and bare ids. A stack's own calls were counted under the default global id; other ids were checked by direct calls only. |
| LIVE-11 | A generation 5 Claude model: probe and a chat turn within 25 seconds | Partly run | 2026-10-13 | A chat turn on a test stack set to global Claude Sonnet 5.5 in us-east-1 answered with live quota figures, with temperature unset and a 4,096 output token limit. Four generation 5 ids answered direct model calls in about 2 seconds. No model probe ran on a generation 5 id and the turn was not timed. |
| LIVE-12 | Amazon Nova and one more model family: probe, chat turn, real error texts captured | Partly run | 2026-10-13 | Amazon Nova Pro (bare id, us-east-1) answered one chat turn on a throwaway stack with prompt caching off. Direct calls captured real Bedrock error texts, now kept as a test fixture. Not run: the Nova probe, a second non-Claude family on a stack, three error classes. |
| LIVE-13 | Organizations calls through the reader role from a hub outside us-east-1 | Not run | not verified | No hub was deployed outside us-east-1, so the Organizations call through the reader role from another Region was not tried. The code addresses the Organizations endpoint in us-east-1. |
| LIVE-14 | The fleet trust shape (aws:PrincipalArn condition) through the product, with negative cases | Partly run | 2026-10-13 | In a sandbox organization with one member account, the hub agent and scanner roles assumed the member's spoke role under the fleet trust shape; a hub-account administrator session was refused even with the right external id. A third-account role and a wrong id from an allowed role were not run. |
| LIVE-15 | The onboarding stack and the service-managed StackSet in a sandbox organization | Partly run | 2026-10-13 | In a sandbox organization with one member account, the onboarding stack created its StackSet from the management account once StackSets trusted access was on, with one current instance. Account joins and moves, an OU as target, a clashing role and a delegated-administrator StackSet were not run. |
| LIVE-16 | The reader role in a management account, a delegated administrator and through a delegation policy | Partly run | 2026-10-13 | In a sandbox organization with one member account, discovery worked from the hub itself (the management account) and through a delegated administrator's reader role; import dry run, import and isolation checks passed. Not run: a separate management account, the delegation policy, a suspended member. |
| LIVE-17 | The aws:ResourceOrgID condition on sts:AssumeRole | Not run | not verified | Not run. The check would add an aws:ResourceOrgID condition to the hub role's assume statement, then call sts:AssumeRole into a member account and into a role of another organization, and again after removing the condition. The stack has no parameter for it and the agent does not use the key. |
| LIVE-18 | StackSet instance deletion and the order of stack deletion | Partly run | 2026-10-13 | In a sandbox organization with one member account, deleting the StackSet instance finished within 20 seconds and the onboarding stack was then deleted. Deleting the stack first also worked, and CloudFormation removed the instance with it. The delegated-administrator variant was not run. |
| LIVE-19 | Update of an existing stack through a reviewed change set | Partly run | 2026-10-13 | A stack created from an earlier unpublished build was updated twice in a test account. Both change sets listed no replaced or removed table, bucket, key or user pool, and both completed. The first kept the chat model and prices; the scan model was cleared on purpose. No verification run. |
| LIVE-20 | Workload scan: request lock, run lock, rotating cursor and the truncation metric | Partly run | 2026-10-15 | A workload scan wrote a dashboard snapshot with the id of the requested scan and the FleetScanTruncated metric was listed. On a second stack a repeated scan request answered 409, an unknown workload id 404 and the schedule read rate(3 hours). Not tried: the overlapping-run skip and cursor rotation. |
| LIVE-21 | Usage of GetMetricData and DynamoDB writes compared with the Assumed figures | Not run | not verified | Not run. It needs about a day of scans, then a comparison of CloudWatch GetMetricData usage with the query counts the scans recorded, and of DynamoDB write usage with the Assumed figures. Single scans in a two-account sandbox gave query counts only, so the figures stay labelled Assumed. |
| LIVE-22 | The workload dashboard in the console and the browser walk-through | Partly run | 2026-10-13 | A scripted browser walk on a throwaway stack signed in through the hosted sign-in page, created a workload in the wizard, scanned it and reloaded its dashboard; all nine steps passed. Charts, banners, the back button and the organization wizard were not checked. |
| LIVE-23 | Tokens and cost of the default model measured with five demo questions on a deployed stack | Passed | 2026-10-15 | Five questions with a warm prompt cache on a stack deployed on 2026-10-14: per question 3,218 input, 12,035 cache read, 403 output and 0 cache write tokens, 0.0232 USD all in at list price. The first question after five quiet minutes wrote 6,686 cache tokens and cost 0.0391 USD. |
| LIVE-24 | The published repository renders: Mermaid diagrams and images | Not run | not verified | Mermaid rendering can be checked only on the hosting service, after the code is pushed there. The check is then to open the README and docs/ARCHITECTURE.md on the repository page and confirm that every diagram renders, no title is clipped and the image is visible. |
| LIVE-25 | Client memory of the scanner on the Lambda runtime | Partly run | 2026-10-15 | One invoke of the scanner for one account in one Region on a deployed stack used 169 MB of 1,024 MB (Max Memory Used) in 19 seconds. The run over all registered accounts in three Regions and the growth per added client were not measured. |
| LIVE-26 | Diagnostic reads in a fleet member (Logs Insights and CloudTrail) | Partly run | 2026-10-13 | In a member account whose spoke role came from the organization StackSet with diagnostic reads off (the default), the chat reported the throttle analysis as UNAVAILABLE with an access-denied reason on CloudWatch Logs. The event-correlation tool and a narrower permission variant were not tried. |

## Configuration reference

### CDK context and build-time environment

| Name | Meaning |
|---|---|
| `stackName` (context) | stack name and prefix of resource names; default `service-quota-agent` |
| `deploySpokeDemo` (context) | `true` also deploys `<stack>-spoke-demo`, the spoke template in the hub account; once the demo stack exists, pass it on every deploy of the hub |
| `spokeExternalId` (context) | external id for the demo spoke; required with `deploySpokeDemo=true`, 16 to 1224 characters |
| `SERVICE_QUOTA_AGENT_PYTHON` | Python interpreter used to bundle the Lambda dependencies; default `python3` |
| `SERVICE_QUOTA_AGENT_BUNDLE_DIR` | use a pre-built Lambda bundle directory and skip bundling (tests, CI) |
| `SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR` | console build directory, an absolute path or one relative to `source/resources`; default `frontend/build` in the root of the solution |

### Stack parameters

Set with `--parameters Name=Value` on `cdk deploy`.

| Parameter | Default | Allowed | Meaning |
|---|---|---|---|
| `AllowQuotaIncrease` | `false` | true, false | Allow members of the approver group to submit quota increase requests through the agent |
| `AlertEmail` | empty | pattern `^$\|^[^@\s]+@[^@\s]+\.[^@\s]+$` | Optional e-mail address for alarm and budget notifications (leave empty to skip) |
| `MfaMode` | `OPTIONAL` | OFF, OPTIONAL, REQUIRED | Multi-factor authentication for Cognito users |
| `RetainAuditData` | `Yes` | Yes, No | Yes keeps deletion protection on the audit table. The audit table and the audit archive bucket are never deleted with the stack either way |
| `AuditRetentionDays` | `400` | minimum 1 | Days audit records stay in the table and under Object Lock in the archive bucket |
| `AuditLockMode` | `GOVERNANCE` | GOVERNANCE, COMPLIANCE | S3 Object Lock mode of the audit archive. COMPLIANCE cannot be shortened or removed by anyone, including the root user |
| `InputUsdPerMillion` | `0` | minimum 0 | List price in US dollars per million input tokens of the model in ModelId. See [docs/MODELS.md](docs/MODELS.md). |
| `OutputUsdPerMillion` | `0` | minimum 0 | List price in US dollars per million output tokens of the model in ModelId. See [docs/MODELS.md](docs/MODELS.md). |
| `BedrockHourlyUsdThreshold` | `10` | minimum 0 | Alarm when Bedrock spend of the configured models exceeds this amount in one hour |
| `MonthlyBudgetUsd` | `150` | minimum 1 | Monthly account cost budget; notifies at 50, 80 and 100 percent when AlertEmail is set |
| `AgentReservedConcurrency` | `10` | minimum 0 | Reserved concurrency of the agent function; caps parallel model spend. The fleet scanner reserves 1 more and Lambda keeps 100 executions of the account limit unreserved, so the account needs a Lambda concurrency limit of at least 101 plus this value (111 with the default 10). 0 skips the reservation of the agent and the scanner (needed when the account limit is below 111) |
| `Plugins` | `list of bedrock_usage, trusted_advisor, sns_notifier` |  | JSON list of enabled plug-ins (QS_PLUGINS). See docs/PLUGINS.md |
| `FleetScanEnabled` | `true` | true, false | Run the scheduled fleet scan across the hub and all registered accounts |
| `FleetScanSchedule` | `rate(3 hours)` | pattern `^(rate\|cron)\(.+\)$` | EventBridge schedule expression of the fleet scan; every 3 hours by default, which also refreshes the cached quota lists that stay fresh for 4 hours |
| `FleetScanModelMaxPerDay` | `4` | minimum 0 | Maximum model calls per day made by the fleet scan |
| `ScanRegions` | empty | pattern `^$\|^[a-z]{2}(-[a-z]+){1,16}-[0-9](,[a-z]{2}(-[a-z]+){1,16}-[0-9]){0,584}$` | Optional comma-separated regions the fleet scan and the pipeline cover by default (SCAN_REGIONS). Empty scans the region of this stack only |
| `AllowedSpokeAccountIds` | empty | pattern `^$\|^[0-9]{12}(,[0-9]{12}){0,24}$` | Optional comma-separated 12-digit account ids, at most 25, the hub may assume the spoke role in. Empty allows the spoke role name in any account. With AllowedOrganizationIds set the list is enforced by Multi-Account Quota Agent, not by IAM. |
| `AllowedOrganizationIds` | empty | pattern `^$\|^o-[a-z0-9]{10,32}(,o-[a-z0-9]{10,32}){0,9}$` | Optional comma-separated AWS Organizations ids (o-xxxxxxxxxx), at most 10, that may be registered by organization id. See [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md). |
| `OrgSyncSchedule` | `rate(1 day)` | pattern `^(rate\|cron)\(.+\)$` | EventBridge schedule of the organization sync that imports new accounts and marks accounts that left. Only active while AllowedOrganizationIds is set. Use Sync in the console after rolling out the onboarding stack. |
| `SpokeTemplateUrl` | empty | pattern `^$\|^https://.+$` | Optional HTTPS URL of the published spoke template, shown to users who register accounts |
| `ModelId` | `global.anthropic.claude-sonnet-4-6` | pattern `^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$` | Amazon Bedrock model id or inference profile id for chat. See [docs/MODELS.md](docs/MODELS.md). |
| `ProactiveModelId` | empty | pattern `^$\|^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$` | Optional. Model for the fleet scan summary and for event analyses, in the same formats as ModelId. Leave empty to use ModelId. A cheaper model saves little: the scan makes at most FleetScanModelMaxPerDay calls a day. The model needs tool use if you add your own event rule (see docs/OPERATIONS.md). The spend alarm does not count this model unless it is the same as ModelId. |
| `UserDailyMaxRequests` | `300` | minimum 1 | Chat and pipeline requests one user may make per day |
| `UserDailyMaxTokens` | `1500000` | minimum 1 | Model tokens one user may consume per day |
| `LogRetentionDays` | `30` | CloudWatch Logs retention values | Retention of every CloudWatch log group of the stack, in days |

### Stack outputs

| Output | Meaning |
|---|---|
| `FrontendUrl` | Multi-Account Quota Agent console: sign in with a Cognito user |
| `ApiEndpoint` | API endpoint of the agent |
| `UserPoolId` | Cognito user pool: create users and add them to quota-approvers or quota-viewers |
| `UserPoolClientId` | Cognito app client of the console |
| `CognitoDomain` | Cognito hosted UI domain used for sign-in |
| `AgentFunctionName` | Agent Lambda function |
| `FleetScannerFunctionName` | Fleet scanner Lambda function |
| `AuditExporterFunctionName` | Audit archive exporter Lambda function |
| `AuditTableName` | Audit table (append-only for the application roles) |
| `StateTableName` | Sessions, usage caps, cooldowns and the account registry |
| `AuditArchiveBucketName` | Object Lock bucket that holds the audit archive |
| `AlertTopicArn` | SNS topic for alarms and scan summaries |
| `GuardrailVersion` | Published Bedrock guardrail version used by the agent |
| `AgentRoleArn` | Principal that spoke accounts trust (HubAgentRoleArn) |
| `ScannerRoleArn` | Principal of the fleet scanner that spoke accounts also trust (HubScannerRoleArn) |
| `EffectiveModelId` | Bedrock model or inference profile id used for chat (the ModelId parameter) |
| `EffectiveProactiveModelId` | Bedrock model or inference profile id used for the fleet scan summary and event analyses (ProactiveModelId, or ModelId while that is empty) |
| `OrgSyncFunctionName` | Organization sync Lambda function (its schedule runs only while AllowedOrganizationIds is set) |
| `OrgOnboardingTemplate` | Onboarding template to deploy once in the management account or a delegated administrator of an organization |
| `ExternalIdParameterPrefix` | SSM prefix under which the external id of each registered organization is kept (the prefix, then the organization id, then /external-id); used to read a lost id back |
| `SpokeTemplate` | Spoke template to deploy in every account that should be monitored |
| `SpokeDeployCommand` | Run in each spoke account after registering it; the external id comes from the registration response |

CDK also adds an output named after the API (QuotaAgentAgentApiEndpoint followed by a hash) that repeats `ApiEndpoint`;
with the spoke demo it adds two ExportsOutput outputs that the demo stack imports.

### Lambda environment variables

Set by the stack to the value shown: from a stack parameter above, from a resource of the stack, or to a fixed value.
Change a setting through its stack parameter and redeploy; do not edit the variables by hand. "Default in code" is the
fallback when the variable is unset.

| Variable | Set by the stack to | Default in code | Read in `src/` |
|---|---|---|---|
| `ALERT_TOPIC_ARN` | `this.alerting.topic.topicArn` |  | plugins/builtin/sns_notifier.py |
| `ALLOWED_ORGANIZATION_IDS` | `params.allowedOrganizationIds.valueAsString` |  | accounts/registry.py |
| `ALLOWED_SPOKE_ACCOUNT_IDS` | `Token.asString(Fn.conditionIf(hasAllowedOrganizations.logicalId, params.allowedSpokeAccountIds.valueAsString, ""))` |  | accounts/registry.py |
| `ALLOW_QUOTA_INCREASE` | `params.allowQuotaIncrease.valueAsString` | `false` | agent/core.py, pipeline/orchestrator.py |
| `AUDIT_ARCHIVE_BUCKET` | `this.bucket.bucketName` |  | audit/exporter.py |
| `AUDIT_FAIL_CLOSED` | `"false"` | `false` | audit/writer.py |
| `AUDIT_STORE_PROMPT_PREFIX` | `"0"` | `0` | audit/writer.py |
| `AUDIT_TABLE` | `this.auditTable.tableName` |  | audit/reader.py, audit/writer.py |
| `AUDIT_TTL_DAYS` | `params.auditRetentionDays.valueAsString` | `400` | audit/writer.py |
| `AWS_LAMBDA_FUNCTION_NAME` | not set |  | tools/throttle_events.py |
| `AWS_LAMBDA_LOG_GROUP_NAME` | not set |  | tools/throttle_events.py |
| `AWS_REGION` | not set |  | accounts/org_sync.py, accounts/registry.py |
| `BEDROCK_GUARDRAIL_ID` | `guardrail.attrGuardrailId` |  | agent/model_config.py |
| `BEDROCK_GUARDRAIL_VERSION` | `this.guardrailVersion.attrVersion` |  | agent/model_config.py |
| `CORS_ALLOWED_ORIGINS` | `props.allowedOrigin` |  | api/http.py |
| `CRITICAL_THRESHOLD` | not set | `90.0` | api/deps.py |
| `DEFAULT_REGION` | `Aws.REGION` | `us-east-1` | accounts/registry.py, agent/model_probe.py |
| `ENABLE_PROMPT_CACHE` | `"true"` | `true` | agent/core.py, agent/model_probe.py |
| `FLEET_AUDIT_TOP_N` | not set | `10` | fleet/scanner.py |
| `FLEET_SCANNER_FUNCTION` | `this.scanner.function.functionName` |  | api/admin.py |
| `FLEET_SCAN_MODEL_MAX_PER_DAY` | `params.fleetScanModelMaxPerDay.valueAsString` |  | fleet/budget.py |
| `FLEET_SCAN_SCHEDULE` | `params.fleetScanSchedule.valueAsString` |  | api/workloads.py, workloads/schedule.py |
| `HUB_ACCOUNT_ID` | `Aws.ACCOUNT_ID` |  | accounts/registry.py, api/deps.py |
| `HUB_AGENT_ROLE_ARN` | `this.agentRole.roleArn` |  | accounts/registry.py |
| `HUB_SCANNER_ROLE_ARN` | `this.scanner.role.roleArn` |  | accounts/registry.py |
| `INCREASE_APPROVER_GROUP` | `APPROVER_GROUP` | `quota-approvers` | accounts/authz.py, accounts/org_sync.py |
| `LOG_LEVEL` | `"INFO"` | `INFO` | observability/logger.py |
| `MAX_OUTPUT_TOKENS` | not set | `1536` | agent/core.py |
| `MAX_QUOTA_INCREASE_MULTIPLE` | not set | `5` | tools/request_increase.py |
| `MODEL_ID` | `params.modelId.valueAsString` |  | agent/model_config.py, api/model_settings.py |
| `MODEL_INPUT_USD_PER_MILLION` | `chatInputPrice` |  | pricing.py |
| `MODEL_OUTPUT_USD_PER_MILLION` | `chatOutputPrice` |  | pricing.py |
| `ORG_MAX_MEMBERS` | `"2000"` | `2000` | accounts/org_sync.py |
| `ORG_READER_ROLE_NAME` | `ORG_READER_ROLE_NAME` | `ServiceQuotaAgentOrgReaderRole` | accounts/organizations.py |
| `ORG_SYNC_FUNCTION` | `organizations.syncFunctionName` |  | api/orgs.py |
| `ORG_VERIFY_BATCH` | `"200"` | `200` | accounts/org_sync.py |
| `OTEL_PYTHON_CONTEXT` | `"contextvars_context"` |  |  |
| `OTEL_SDK_DISABLED` | `"true"` |  |  |
| `OWN_LOG_GROUPS` | not set |  | tools/throttle_events.py |
| `PROACTIVE_COOLDOWN_SECONDS` | `"86400"` | `86400` | dedupe.py |
| `PROACTIVE_DAILY_MAX` | `"50"` | `50` | dedupe.py |
| `PROACTIVE_MODEL_ID` | `this.effectiveProactiveModelId` |  | agent/model_config.py, api/model_settings.py |
| `PROMPT_ACCOUNT_LIST_MAX` | `"20"` | `20` | agent/core.py |
| `QS_PLUGINS` | `params.plugins.valueAsString` |  | plugins/registry.py |
| `QUOTA_LIST_TTL_SECONDS` | not set | `14400` | tools/live_quota_scanner.py |
| `REGISTRY_CACHE_SECONDS` | not set | `10` | accounts/registry.py |
| `REGISTRY_LIST_CACHE_SECONDS` | `"60"` |  | accounts/registry.py |
| `SCAN_BUDGET_SECONDS` | not set | `12.0` | tools/live_quota_scanner.py |
| `SCAN_REGIONS` | `params.scanRegions.valueAsString` |  | catalog/__init__.py |
| `SCAN_SERVICES` | `(props.scanServices ?? readDefaultScanServices()).join(",")` |  | pipeline/orchestrator.py, tools/live_quota_scanner.py |
| `SESSION_MAX_MESSAGES` | `"20"` | `20` | session/store.py |
| `SESSION_TTL_SECONDS` | `"86400"` | `86400` | session/store.py |
| `SLACK_ALERT_CHANNEL` | not set |  | api/proactive.py, api/slack.py |
| `SLACK_BOT_TOKEN` | not set |  | api/slack.py |
| `SLACK_SIGNING_SECRET` | not set |  | api/slack.py |
| `SPOKE_ROLE_NAME` | `SPOKE_ROLE_NAME` | `ServiceQuotaAgentSpokeRole` | accounts/registry.py |
| `SPOKE_TEMPLATE_URL` | `params.spokeTemplateUrl.valueAsString` |  | accounts/registry.py |
| `SSM_PREFIX` | `this.ssmPrefix` | `/service-quota-agent` | accounts/registry.py |
| `STATE_TABLE` | `this.stateTable.tableName` |  | accounts/registry.py, dedupe.py |
| `USER_DAILY_MAX_REQUESTS` | `params.userDailyMaxRequests.valueAsString` | `300` | limits.py |
| `USER_DAILY_MAX_TOKENS` | `params.userDailyMaxTokens.valueAsString` | `1500000` | limits.py |
| `WARN_THRESHOLD` | not set | `80.0` | api/deps.py |

The three variables `SLACK_ALERT_CHANNEL`, `SLACK_BOT_TOKEN` and `SLACK_SIGNING_SECRET` are read by the Slack bot code (api/slack.py and
api/proactive.py). The stack does not set them and has no parameter for them, and this release documents no Slack bot setup. The
`slack_notifier` plug-in posts to an incoming webhook and does not use them.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `npm run deploy` fails with an error about `frontend/build` | run `npm run build` first; the stack deploys the built console |
| Local bundling fails and Docker is not running | the message says why `pip` failed (usually network); fix it, set `SERVICE_QUOTA_AGENT_PYTHON`, or start Docker |
| Deploy fails on the Lambda concurrency | the account limit is below 111; deploy with `--parameters AgentReservedConcurrency=0` |
| Chat says the model is not available, or access is refused | enable model access for `ModelId` in the stack Region, submit the Anthropic use case details once, and read the reason in [docs/MODELS.md](docs/MODELS.md); run `verify_deployment.py --only model` on a test stack |
| `stackName ... must not contain "aws"` | choose another name; it becomes part of the Cognito domain |
| Sign-in loops or returns to the login page | the browser holds a stale session: sign out, clear the site data of the console address and sign in again. A user who is in no group can sign in and can use the hub account only; groups are read from the token, so a user who was added to a group after signing in must sign out and in again |
| A question returns a gateway error after about 29 seconds | the request was too broad; name fewer services or one account or Region, or use the fleet scan |
| HTTP 429 `daily_limit` | the per-user cap; raise `UserDailyMaxRequests` or `UserDailyMaxTokens` after checking usage |
| HTTP 409 `organizations_disabled` | `AllowedOrganizationIds` is empty; update the stack with the organization id |
| Organization imported but accounts show Pending role | the spoke role is not there yet: wait for the StackSet instances to be `CURRENT`, then choose **Sync** ([docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md)) |
| The onboarding stack rolled back | read the stack events first. If the StackSet reports that organizations access must be enabled, see the next row. Otherwise more than 10 percent of the member accounts may have rejected the role (a service control policy or an existing role of the same name; this path has not been run on AWS). Delete the stack that rolled back (`aws cloudformation delete-stack --stack-name service-quota-agent-org-onboarding`; it is left in the state `ROLLBACK_COMPLETE`), then deploy again with `CreateSpokeStackSet=false` |
| The StackSet fails with "You must enable organizations access to operate a service managed stack set" | StackSets trusted access is off in CloudFormation: run `aws cloudformation activate-organizations-access` in the management account. The activation creates a service-linked role, and `aws cloudformation deactivate-organizations-access` is refused while a delegated administrator is registered for StackSets, so the activation cannot always be undone. Delete the onboarding stack that rolled back (it is left in the state `ROLLBACK_COMPLETE`), then deploy it again ([docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md)) |
| The spoke demo or a spoke stack fails because `ServiceQuotaAgentSpokeRole` exists | the role name is global to the account, so one account holds one spoke role: do not deploy the demo next to another Multi-Account Quota Agent stack ([docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md)) |
| A workload dashboard shows No scan yet | no scan has run since you created it: choose **Scan now** or wait for the schedule |
| Quotas inspected but not measured | they publish no usage metric and no plug-in covers them: [docs/SERVICES.md](docs/SERVICES.md) |
| Account stays `error` after Verify | the external id differs, the role name is not the default, or the trust policy names an old hub role ARN: [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md) |
| No alert e-mail | the SNS subscription is unconfirmed, or `AlertEmail` was empty at deploy time |

Operational runbooks, alarms and rotation are in [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Testing without AWS

No suite needs AWS credentials: the Python tests mock AWS with moto and set dummy credentials themselves.

```bash
npm run install:all                  # once: npm ci in source/resources and frontend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt      # Python test dependencies, pinned

npm run test:cdk                     # CDK app (Jest): synthesized template, IAM, parameters, counts
npm run test:frontend                # console
npm run test:python                  # agent (pytest): accounts, organizations, workloads, scan, models, routes
python -m pytest scripts/tests       # verification scripts, cost and document checks
python scripts/verify_deployment.py --stack service-quota-agent --region us-east-1 --dry-run   # plans the live checks, calls nothing
cfn-lint spoke/service-quota-agent-spoke.template.yaml spoke/service-quota-agent-org-onboarding.template.yaml
scripts/validate.sh                  # required files, license headers, secrets, account ids, Python syntax
```

`npm test` runs the first three suites. `scripts/validate.sh --tests` also runs the Python tests.

**Not verified live.** These need real AWS and are described as designed or modelled until a dated check is recorded in
the Maturity table: the refusal of a role in a third account and of a wrong external id from an allowed role under the
fleet trust shape, the trust after a hub role is re-created, an account that joins or leaves an organization after the
first rollout, a StackSet created from a delegated administrator, discovery from a hub that is itself a delegated
administrator, discovery through a resource-based delegation policy, AWS Organizations calls from a hub outside
us-east-1, the form of the inference profile ARN that IAM evaluates in a real call for the Bedrock grants (the policy
simulator accepted both forms), the real Bedrock error text for a model that is not enabled, for a conversation that
outgrows the context window and for a stored session with an unpaired tool result, the quota increase gate with
`AllowQuotaIncrease` set to `true` (the chat path and the pipeline path), the run lock and the rotating cursor of the
scheduled scan, the HTTP 409 `organizations_disabled` answer to a write, the enforcement of `AllowedSpokeAccountIds` by IAM,
a deployment with `AgentReservedConcurrency=0`, the manual rotation of an organization external id, the record of the actor
in the CloudTrail of a spoke account, the `multi_account` checks of `verify_deployment.py`, the CloudWatch and write costs
of a large scan, and the memory of the scanner over many accounts and Regions on the Lambda runtime. What ran, and what did
not, is in the Maturity table.

## Clean up

Remove things in this order. Step 2 follows the documented AWS procedure for StackSets. On 2026-10-13 its StackSet
commands and the deletion of the onboarding stack were run in a sandbox organization with one member account: deleting the
StackSet instance finished within 20 seconds and the onboarding stack was then deleted. Deleting the stack first also worked
there, and CloudFormation removed the instance with it, but keep the order below. The console button **Remove**, the variant
with `--call-as DELEGATED_ADMIN` and a fleet of many accounts were not tested.

Before you start, read the stack outputs `AuditTableName` and `AuditArchiveBucketName`: the stack and its outputs are gone
after the destroy, while the table and the bucket stay.

1. Optional: delete your workloads in the console.
2. Delete registered organizations in the console (**Remove**) and choose **Remove its accounts**; the default,
   **Disable its accounts**, keeps the imported accounts in the list and keeps the external id parameter of the
   organization (Disable was run through the API; choosing Remove and the console button were not tested). Then delete the StackSet instances and wait until the
   operation has succeeded: `aws cloudformation delete-stack-instances --stack-set-name ServiceQuotaAgent-Spoke
   --deployment-targets OrganizationalUnitIds=<ou> --regions <spoke-region> --no-retain-stacks --call-as SELF`, and
   `aws cloudformation describe-stack-set-operation` with the returned operation id until it prints `SUCCEEDED` (use
   `--call-as DELEGATED_ADMIN` in a delegated administrator). Then delete the onboarding stack
   (`aws cloudformation delete-stack --stack-name service-quota-agent-org-onboarding`; a StackSet is a regional resource, so run these
   commands in the Region where you deployed it; if the operation status is `FAILED` or `STOPPED`, read
   `aws cloudformation list-stack-set-operation-results` for the operation id, fix the cause and delete the instances again;
   [docs/ORGANIZATIONS.md](docs/ORGANIZATIONS.md)).
3. Remove spoke stacks in every account you registered by id (`aws cloudformation delete-stack --stack-name service-quota-agent-spoke`),
   or remove the accounts on the Accounts page first so the hub forgets their external ids (the SSM parameters below).
4. In the hub account: `npm run destroy -- -c stackName=<stack>`. The command runs the CDK app, so a checkout without
   `node_modules` or without `frontend/build` needs `npm run install:all` and `npm run build` first. If you deployed the spoke
   demo, it is a second stack, `<stack>-spoke-demo`: destroy both with
   `npm run destroy -- --all -c stackName=<stack> -c deploySpokeDemo=true -c spokeExternalId=<id>`.

What can remain after the destroy, on purpose or because the application, CDK or AWS created it:

| Remains | Why | To remove it | Cost |
|---|---|---|---|
| The audit table | retained so that the records outlive the stack, whatever `RetainAuditData` says; point-in-time recovery is on, and deletion protection is on with the default `RetainAuditData=Yes` | if deletion protection is on, switch it off with `aws dynamodb update-table --table-name <table> --no-deletion-protection-enabled`, then `aws dynamodb delete-table --table-name <table>` | storage only |
| The audit archive bucket | locked objects cannot be deleted before their retention date | empty and delete it after `AuditRetentionDays` (at once only in `GOVERNANCE` mode with the bypass permission) | storage only |
| The key of the archive | customer managed key of the bucket | read its id before you delete the bucket (`aws s3api get-bucket-encryption --bucket <bucket> --query "ServerSideEncryptionConfiguration.Rules[0].ApplyServerSideEncryptionByDefault.KMSMasterKeyID" --output text`), then `aws kms schedule-key-deletion --key-id <key> --pending-window-in-days 7` once the bucket is gone | about 1 USD a month until it is deleted |
| SecureString parameters under `/service-quota-agent/<stack>/accounts/` | the application created them for the external ids | remove the accounts on the Accounts page before the destroy (accounts imported from an organization go with it when you choose **Remove its accounts**), or `aws ssm delete-parameters --names ...` afterwards | standard parameters are free |
| The role that API Gateway uses to write logs, and the account setting that names it | CDK keeps the role when the stack is deleted, and deleting the stack does not reset the setting. The setting belongs to the account and the Region, not to one API, so afterwards it still names this role and the REST APIs of the Region that log through it keep using it | Leave it unless you are sure that no other API of the Region needs it (`aws apigateway get-account --region <region> --query cloudwatchRoleArn` names the role in use). To remove it, point the setting at another role first (`aws apigateway update-account --region <region> --patch-operations op=replace,path=/cloudwatchRoleArn,value=<role ARN>`), then detach its managed policy and delete the role (`aws iam detach-role-policy`, `aws iam delete-role`) | none |
| Resources of a deployment that failed and rolled back | CloudFormation keeps the retained resources that it had already created, and the next attempt creates new ones, so the first set belongs to no stack (for example an audit table, an archive bucket and a logging role) | remove them as in the rows above, after you check that they are empty | storage only |
| Log groups of the CDK helper functions | the functions that CDK adds for the console upload and for the removal of buckets write log groups that remain after the destroy | `aws logs delete-log-group --log-group-name <name>` for the groups whose names start with `/aws/lambda/<stack>-Custom` | none |
| Organization settings you changed for the onboarding | trusted access for StackSets is an organization-wide setting, and activating it created a service-linked role in the management account; a delegated administrator is an organization setting too | no step of this clean-up reverses them. `aws cloudformation deactivate-organizations-access` is refused while a delegated administrator for StackSets is registered; de-register it first, which affects whatever else uses it | none |
| The CDK bootstrap stack and the assets this stack uploaded to its bucket | shared by every CDK app of the account and Region | leave them unless nothing else uses them | storage only |

The state table is deleted with the stack, and with it your workloads.

## Project structure

| Path | Contents |
|---|---|
| `source/resources/` | CDK app: `bin/app.ts`, `lib/` (stack and constructs), `__tests__/` (Jest) |
| `source/lambda/services/quotaIntelligenceAgent/` | the Python agent: `src/`, `tests/` and its pinned `requirements.txt` |
| `frontend/` | React console (Cloudscape) and its tests |
| `spoke/service-quota-agent-spoke.template.yaml` | the role to deploy in each monitored account |
| `spoke/service-quota-agent-org-onboarding.template.yaml` | the organization reader role and the StackSet that rolls the spoke role out |
| `scripts/` | `verify_deployment.py`, `measure_cost.py`, `e2e_browser.py`, `validate.sh`, `sync_org_template.py` and the tests of the Python scripts and of the documents |
| `docs/` | architecture, implementation guide, cost, models, organizations, workloads, permissions, security scope, audit, isolation, multi-account, operations, plug-ins, services, demo and the security scan notes; `docs/images/` holds the three diagrams as PNG files and `docs/images/diagrams/` the scripts that draw them |
| `.env.example` | optional settings for the AWS CLI, `cdk` and the scripts: the AWS profile and Region, the external id of the demo spoke and build overrides |
| `requirements.txt`, `pyproject.toml` | pinned Python test and tooling dependencies, and project metadata; nothing is published to a package index |
| `NOTICE`, `THIRD-PARTY-LICENSES` | attributions and third-party licenses. The MIT-0 license is the `LICENSE` file at the root of the repository that holds this solution |
| `CHANGELOG.md` | the history of the releases. The contribution, conduct and security policies are `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md` at the root of the repository that holds this solution |

## Related resources

- [Service Quotas User Guide](https://docs.aws.amazon.com/servicequotas/latest/userguide/intro.html)
- [Strands Agents SDK](https://strandsagents.com/)
- [Amazon Bedrock inference profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-use.html),
  [geographic](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html) and
  [global](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html) cross-Region inference
- [Amazon Bedrock Guardrails](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails.html)
- [Amazon Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)
- [Delegated administrators in AWS Organizations](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_integrate_delegated_admin.html)
- [AWS CloudFormation StackSets with AWS Organizations](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-associate-stackset-with-org.html)
- [Amazon S3 Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)
- [The confused deputy problem](https://docs.aws.amazon.com/IAM/latest/UserGuide/confused-deputy.html), the reason
  the spoke role requires an external id
- [AWS Cloud Development Kit (AWS CDK) v2 Developer Guide](https://docs.aws.amazon.com/cdk/v2/guide/home.html)

## Contributing

See [CONTRIBUTING.md](../../CONTRIBUTING.md) for how to contribute and the [Code of Conduct](../../CODE_OF_CONDUCT.md).

## Security

To report a security issue, follow [SECURITY.md](../../SECURITY.md) and do not create a public GitHub issue. Bandit, Semgrep,
detect-secrets, pip-audit and npm audit were run on 2026-11-18 on a copy of the exported tree of version 1.1.0: Semgrep
with the four registry packs of the earlier scans and pip-audit reported nothing, Bandit reported 958 results (all of
Low severity, none Medium or High) and skipped 15 more that carry a reviewed `nosec` marker, detect-secrets reported 13
matches in test data, example values, test vectors and the Bandit report that quotes test lines, and skipped 14 more
that carry a marker, and npm audit reported 10 vulnerable packages in the development tooling of the root, 42 in the
development dependencies of the CDK app and 97 in react-scripts, the build tool of the console, with its dependencies,
and none in the production dependencies of the root or of the CDK app. Three further Semgrep packs (p/default,
p/security-audit, p/owasp-top-ten) reported 17 places that the scan document judges one by one.
[docs/SECURITY_SCAN_JUSTIFICATION.md](docs/SECURITY_SCAN_JUSTIFICATION.md) lists every result and the reason given for
each reported item.

## License

This sample is licensed under the MIT-0 License, the `LICENSE` file at the root of the repository that holds this
solution. Third-party packages and their licenses are listed in [THIRD-PARTY-LICENSES](THIRD-PARTY-LICENSES) and
[NOTICE](NOTICE).
