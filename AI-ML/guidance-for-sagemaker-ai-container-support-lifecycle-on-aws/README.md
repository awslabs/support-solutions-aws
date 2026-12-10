# Guidance for SageMaker AI Container Support Lifecycle on AWS

> **Disclaimer:** Before using this solution, you should consider conducting your own
> independent assessment to ensure that your use would comply with your own specific
> security and quality control practices and standards, as well as the laws, rules, and
> regulations that govern you and your content.
>
> This is sample code, for non-production usage. You should work with your security and legal teams
> to meet your organizational security, regulatory, and compliance requirements before deployment.

## Table of Contents

1. [Overview](#overview)
    - [Architecture](#architecture)
    - [How End of Patch is computed](#how-end-of-patch-is-computed)
    - [Try it without deploying](#try-it-without-deploying)
    - [Cost](#cost)
2. [Prerequisites](#prerequisites)
    - [Operating System](#operating-system)
    - [AWS account requirements](#aws-account-requirements)
    - [IAM permissions](#iam-permissions)
3. [Deployment Steps](#deployment-steps)
4. [Deployment Validation](#deployment-validation)
5. [Running the Guidance](#running-the-guidance)
6. [Next Steps](#next-steps)
7. [Cleanup](#cleanup)
8. [FAQ, known issues, additional considerations, and limitations](#faq-known-issues-additional-considerations-and-limitations)
9. [Revisions](#revisions)
10. [Notices](#notices)
11. [Security disclaimer](#security-disclaimer)
12. [License](#license)
13. [Authors](#authors)

## Overview

This Guidance finds the AWS Deep Learning Containers (DLC) images, including the Large Model
Inference (LMI) images built on Deep Java Library (DJL), that back your
[Amazon SageMaker AI](https://aws.amazon.com/sagemaker/) endpoints, inference components, and
Amazon SageMaker HyperPod clusters. It computes each container's End of Patch (EOP) date, flags
the containers that are past EOP or close to it, and names the recommended upgrade target and
the image to move to. EOP is the term the
[AWS Deep Learning Containers support policy](https://aws.github.io/deep-learning-containers/reference/support_policy/)
uses for the date after which an image no longer receives security patches or bug fixes. Field,
metric, and resource names keep their original `eol` spelling (for example `eol_date`,
`PAST_EOL`, and `DaysToEOL`), so they mean the EOP date.

**Why it matters.** A prebuilt SageMaker DLC stops receiving security, driver, and library
patches one year after its release, as described in the
[SageMaker pre-built container support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html).
An endpoint keeps serving on an unpatched image, and there is no built-in signal for it: no
[AWS Trusted Advisor](https://aws.amazon.com/premiumsupport/technology/trusted-advisor/) check,
no [AWS Health](https://aws.amazon.com/premiumsupport/technology/aws-health/) event, and no
console badge, unlike AWS Lambda runtimes, Amazon Elastic Kubernetes Service (Amazon EKS) versions, and
Amazon Relational Database Service (Amazon RDS) engines. Finding
the image is also slow: for an inference component it sits several layers down (endpoint,
inference component, model, image), and the images are spread across many accounts and Regions.
This Guidance gives SageMaker containers the same proactive end-of-patch visibility those
services already provide. The full problem statement is in
[docs/problem-statement.md](docs/problem-statement.md).

### Architecture

![Reference architecture](assets/images/guidance-architecture.png)

1. An Amazon EventBridge schedule (default once a day, set by `ScheduleExpression`) invokes the
   collector AWS Lambda function in the hub account.
2. For each member account, the function assumes a read-only AWS Identity and Access Management
   (IAM) spoke role through AWS Security Token Service (AWS STS), passing an `ExternalId`. You
   deploy the spoke role to member accounts with AWS CloudFormation StackSets. In single-account
   mode, the function scans its own account and skips this step.
3. In each Region listed in `ScanRegions`, the function lists SageMaker AI endpoints, inference
   components, and HyperPod clusters, and resolves each one to its container image URI. For an
   endpoint it reads both the production variants and the shadow variants, because a shadow variant
   runs a real container on replicated traffic. It reads each image two ways and cross-checks them:
   the images the endpoint reports as running, and the model that its endpoint configuration points
   to. A resource that reports no image is recorded as unknown, with the reason. All SageMaker calls
   are read-only (`List*` and `Describe*`).
4. The function parses each DLC image URI into framework and version, and computes its EOP date
   from a snapshot of DLC release metadata, bundled in the function and, when you turn on
   `EnableDataRefresh`, refreshed every week by a second AWS Lambda function that stores it in a
   private, encrypted Amazon S3 bucket. It classifies each container as past EOP,
   within the alert window (`AlertLeadDays`, default 90 days), supported, or unknown, and records
   the recommended upgrade target and image.
5. The function publishes the results to Amazon CloudWatch as metrics. The `MetricStrategy`
   parameter controls how many custom metrics are created.
6. The function compares each container's status with the previous run, stored in an Amazon
   DynamoDB table. When a container moves into the alert window or past EOP, it publishes one
   notification to an encrypted Amazon Simple Notification Service (Amazon SNS) topic, which
   emails the operations team. The email opens with the location of the full report.
7. Optionally (`EnableHtmlInventory`), the function writes an HTML report, which includes a legend of the bands and links to the AWS
   support policy and upgrade documentation, and a CSV file to a private
   Amazon Simple Storage Service (Amazon S3) bucket with Block Public Access turned on and AWS Key
   Management Service (AWS KMS) encryption.
8. If a whole run fails, the invocation goes to an Amazon Simple Queue Service (Amazon SQS)
   dead-letter queue, and a CloudWatch alarm on the queue depth notifies the same SNS topic. A second
   alarm, `eol-scanner-failed-targets`, notifies the same topic when an account or Region could not be
   scanned, because that does not fail the run. A third alarm, `eol-scanner-missed-run`, notifies the
   same topic when no run completes for `MissedRunAlarmDays` days, for example because the schedule was
   disabled.

### How End of Patch is computed

The Guidance takes the EOP date from the first of these that applies:
1. The date that the [AWS Deep Learning Containers support policy](https://aws.github.io/deep-learning-containers/reference/support_policy/)
   publishes for the framework version. The published windows vary by version, so this date always wins.
2. For DJL-LMI, which the published table does not list, six calendar months after the image's first
   release. The team that maintains DJL-LMI supports each release for six months, and rebuilding an
   image with patches does not restart that clock. When the table lists DJL-LMI, the Guidance uses the
   published dates.
3. For any other version that the table does not list, an estimate: the release date plus 365 days,
   per the [SageMaker pre-built container support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html).
   Treat this date as a fallback estimate, not as a published date.
Each record's `eol_source` says which one produced the date: `published-eol`, `release+6mo`, or
`release+365`.

The Guidance judges an image only when it comes from the AWS Deep Learning Containers registry for
its Region. An image in your own registry, even one named like a DLC, is classified as unknown with
the reason `not-aws-dlc`, so it is never reported as past EOP or supported by mistake. AWS Neuron
images are also classified as unknown (`neuron-unverified`), because they follow a different support path.

A DJL Large Model Inference (LMI) image is dated by its LMI release, read from the image tag
(`0.36.0-lmi22.0.0-cu129` is LMI 22.0.0), because many LMI releases ship on the same DJL Serving
version. An LMI version missing from the metadata is classified as unknown.
An image that is rebuilt with patches (for example, a `v1.1` release) keeps the date of its first release.
In practice, most LMI versions since LMI 17
have had no patch release after their `v1.0` release on the
[DLC GitHub releases page](https://github.com/aws/deep-learning-containers/releases?q=lmi): fixes
usually ship as the next LMI release. Treat the EOP date as the outer limit, and plan upgrades
toward `recommended_target`, which is always the newest LMI release.
An image past EOP can still be pulled and run, but it no longer receives patches, which is what
this Guidance flags. Release dates come from a snapshot of the DLC release metadata bundled with
the function. Contributors update the snapshot in this folder through reviewed pull requests, on a
best-effort basis and with no schedule promised, so check `snapshot_date` in
`src/eol/data/dlc_available_images.json` before you rely on it. To control how fresh your data is, see
[Maintain the data yourself](#maintain-the-data-yourself). A deployed stack keeps the
snapshot it was built with. Turn on `EnableDataRefresh` to keep it current without redeploying (see
[Keep the data current](#keep-the-data-current)), or **redeploy at least every 30 days**. If the
snapshot is older than `MetadataMaxAgeDays`, affected containers are classified as unknown, never as
a false "supported", and the `Why unknown` column in the inventory report says `stale-metadata`. The
Guidance sends one email to the alert topic when that starts, and sends it again only after the data
has been current and goes out of date again. While the data is out of date, a container that is past
EOP is not flagged.

### Try it without deploying

To see what the Guidance produces before you deploy anything, build a sample report. It needs no
AWS account and makes no network calls.

```bash
make demo
```

The command judges 26 synthetic container images from `examples/sample-fleet.json` with the same
code that the collector runs, and writes four files to `demo-output/`:

- `inventory.html` is the inventory report. Open it in a browser. It opens with a legend of the four bands,
  lists every container, explains each reason an image is `UNKNOWN`, and ends with links to the AWS pages
  for finding EOP dates and upgrading an image. The report that a deployed stack writes has the same layout,
  without the sample-data banner.
- `inventory.csv` is the same inventory for a spreadsheet, most urgent first.
- `alert.txt` is the email that the Guidance sends when containers move into the past EOP or
  approaching EOP bands. It opens with the location of the full report, then the fleet counts and the
  five most urgent containers.
- `records.json` holds the raw records.

The sample covers every band, and every reason that a container is not judged. For each container
that is past EOP or approaching it, the report names the recommended upgrade target and the image
to move to. The accounts
and names in the sample are placeholders, and the report says so in a banner.

To try your own images, edit the fleet file or pass `--fleet my-images.json`. The sample file sets its
own report date (`as_of`), so the result is the same every time, even after the bundled data is
refreshed. Pass `--as-of today` to judge the same images as of the current date. If the bundled data
is older than `MetadataMaxAgeDays` at the report date, every container is reported as unknown, as
the collector does. To refresh the data, see [docs/metadata-refresh.md](docs/metadata-refresh.md).

### Cost

You are responsible for the cost of the AWS services used while running this Guidance. As of
November 2026, the cost for running this Guidance with the default settings in the US East
(N. Virginia) Region is approximately $3.17 per month for scanning 1,000 container images once a
day across 20 member accounts and 3 Regions.

We recommend creating a [Budget](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html)
through [AWS Cost Explorer](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/) to help
manage costs. Prices are subject to change. For full details, refer to the pricing webpage for
each AWS service used in this Guidance.

### Sample Cost Table

The following table provides a sample cost breakdown for deploying this Guidance with the default
parameters in the US East (N. Virginia) Region for one month, with `EnableHtmlInventory` turned on.
The Lambda duration is an estimate; measure it on your own fleet. For the full breakdown, see the
[AWS Pricing Calculator estimate](https://calculator.aws/#/estimate?id=fd2b6ebfd89bf939ee9b674333d748c6c9079cd2).
Without the AWS Free Tier, AWS Lambda adds about $0.04 per month.

| AWS service | Dimensions | Cost [USD] |
| ----------- | ------------ | ------------ |
| AWS Lambda | 30 invocations, 512 MB, about 180 seconds each (2,700 GB-seconds), within the AWS Free Tier | $0.00 |
| Amazon EventBridge | 1 scheduled rule, 30 scheduled events | $0.00 |
| Amazon CloudWatch (metrics) | 6 custom metrics from embedded metric format (`MetricStrategy=emf`) | $1.80 |
| Amazon CloudWatch (alarms) | 3 standard-resolution alarms: dead-letter queue depth, failed targets, and missed runs | $0.30 |
| Amazon CloudWatch Logs | Under 0.1 GB of function logs ingested | $0.05 |
| Amazon DynamoDB | On-demand, 30,000 write and 15,000 read request units | $0.02 |
| Amazon SNS | Up to 30 email notifications | $0.00 |
| Amazon SQS | Dead-letter queue, normally empty | $0.00 |
| Amazon S3 | 30 HTML reports and 30 CSV files (under 10 MB), 120 PUT requests | $0.00 |
| AWS KMS | 1 customer managed key for the alert topic (created only when you do not supply `AlarmNotificationTopicArn`); AWS managed keys for Amazon S3 | $1.00 |
| AWS STS and IAM | Spoke role assumptions | $0.00 |
| **Total** | | **$3.17** |

Turning on `EnableDataRefresh` adds one alarm, about $0.10 per month. The weekly function and its
bucket cost less than $0.01.

CloudWatch prorates custom metrics by the hour and charges only for hours in which metrics are
sent, so a once-a-day schedule usually costs less than the metrics line above. The main cost lever
is the `MetricStrategy` parameter:

| `MetricStrategy` | What it emits | Custom metrics |
|---|---|---|
| `emf` (default) | Embedded metric format lines in the function log: image count per status, images scanned, failed targets | 6, whatever the fleet size |
| `aggregate` | `PutMetricData` image counts per status and per framework and status | A few dozen at most |
| `per-endpoint` | A `DaysToEOL` datapoint per image (account, Region, framework, source) | One per image: at 1,000 images, up to $300 per month at the first-tier rate of $0.30 per metric-month |

## Prerequisites

### Operating System

These deployment instructions are optimized to work on Amazon Linux 2023 and macOS. Deployment on
another operating system may require additional steps. You need:

- Python 3.12 or later
- [AWS Serverless Application Model (AWS SAM) CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
- [AWS CLI version 2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
- `git` and `make`

### AWS account requirements

- A hub account where you deploy the stack, with permissions to create the resources in
  `template.yaml` (Lambda, IAM role, EventBridge rule, SNS topic, AWS KMS key, SQS queue,
  DynamoDB table, CloudWatch alarm, and optionally S3 buckets and a data refresh function). The
  organization-wide stack (`template-organization.yaml`) adds AWS Step Functions, three Lambda functions, and a results
  bucket to the same kinds of resources; see [Scaling to many accounts and Regions](#scaling-to-many-accounts-and-regions).
- For cross-account scanning: an AWS Organizations organization, and permission to deploy
  CloudFormation StackSets to the target organizational units.

### IAM permissions

The Guidance creates its own IAM roles with the permissions below, so you do not create them by hand. The files in
[`iam/`](iam/) and the templates are the source of truth.

| Role | Created by | Permissions |
|---|---|---|
| Collector (single-account stack) | `template.yaml` | Read-only Amazon SageMaker AI (`ListEndpoints`, `DescribeEndpoint`, `DescribeEndpointConfig`, `DescribeModel`, `ListInferenceComponents`, `DescribeInferenceComponent`, `ListClusters`, `DescribeCluster`). `sts:AssumeRole` only on role ARNs that match `AllowedSpokeRoleArnPattern`. `cloudwatch:PutMetricData` only in the `SageMaker/ContainerEOL` namespace. `sns:Publish` on the alert topic. Item reads and writes on one DynamoDB table. `sqs:SendMessage` on the dead-letter queue. Optional `s3:PutObject` on the report bucket. |
| Discovery, worker, aggregator (organization stack) | `template-organization.yaml` | The same read-only SageMaker AI actions in the worker, plus `organizations:ListAccounts`, `ListAccountsForParent`, and `ListOrganizationalUnitsForParent` in discovery, and scoped `s3` access to the results bucket. The state machine can invoke only these functions. |
| Data refresh (optional) | Both templates | `s3:GetObject` and `s3:PutObject` on one object in a private bucket. |
| Spoke role | `deployment/spoke-role.yaml`, in each member account | The same read-only SageMaker AI actions. The trust policy names the hub collector role as the only principal and requires the `ExternalId`. It can also require your organization ID. |

The person who deploys the stack needs permission to create these resources through AWS CloudFormation: the Lambda
functions, IAM roles and policies (the deployment uses `CAPABILITY_NAMED_IAM`), an Amazon EventBridge rule, an SNS topic and
AWS KMS key, an SQS queue, a DynamoDB table, CloudWatch alarms, and optionally S3 buckets and, for the organization
stack, AWS Step Functions. To scan other accounts, you also need permission to deploy the spoke role there, for example with
CloudFormation StackSets. Use a sandbox or non-production account first.

### Supported Regions

Deploy the hub stack in any Region where SageMaker AI and the services above are available. The
collector scans the Regions you list in `ScanRegions`. The Guidance supports AWS commercial
Regions only; role ARNs use the `aws` partition. A scanned Region that is missing from the bundled
registry list reports its containers as unknown, with the reason `registry-unverified`.

## Deployment Steps

**One-step deploy**

To deploy the single-account stack in one step, run the deploy script from the repository folder. It
checks your tools and account, validates and builds the template, deploys it, and prints the stack
outputs:

```bash
deployment/deploy.sh --region us-east-1 --subscribe-email ops-team@example.com --invoke
```

`--subscribe-email` subscribes an address to the alert topic, and `--invoke` runs one scan and prints the
count of containers in each status. The script shows the account and Region and asks you to confirm before
it deploys. Add `--param KEY=VALUE` for any template parameter, `--stack org` for the organization-wide stack
(which needs `--param ExternalId=VALUE`), and `--dry-run` to print every command without running any. The
steps below show the same deployment one command at a time.

**Single account**

1. Clone the repository:
   ```bash
   git clone https://github.com/awslabs/support-solutions-aws.git
   ```
2. Change to the solution folder:
   ```bash
   cd support-solutions-aws/AI-ML/guidance-for-sagemaker-ai-container-support-lifecycle-on-aws
   ```
3. Confirm that your AWS CLI credentials point at the hub account:
   ```bash
   aws sts get-caller-identity
   ```
4. Build the application:
   ```bash
   make build
   ```
5. Deploy the stack (default name `eol-scanner`, default Region `us-east-1`):
   ```bash
   make deploy
   ```
   To choose another Region, run `make deploy REGION=us-west-2`. To set parameters, run SAM
   directly, for example:
   ```bash
   sam deploy --stack-name eol-scanner --region us-east-1 --resolve-s3 \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides EnableHtmlInventory=true ScanRegions=us-east-1,us-west-2
   ```
6. Capture the SNS topic Amazon Resource Name (ARN) from the stack outputs:
   ```bash
   aws cloudformation describe-stacks --stack-name eol-scanner \
     --query "Stacks[0].Outputs[?OutputKey=='AlertTopicArn'].OutputValue" --output text
   ```
7. Subscribe your operations team to the topic, then confirm the subscription from the email
   that Amazon SNS sends:
   ```bash
   aws sns subscribe --topic-arn <AlertTopicArn> --protocol email \
     --notification-endpoint ops-team@example.com
   ```

**Cross-account (hub and spoke)**

The hub stack scans member accounts by assuming a read-only spoke role in each one. Deploy the hub
first: the spoke role trusts the hub collector role by ARN, and IAM rejects a trust policy whose
principal does not exist yet.

1. Choose an external ID (any hard-to-guess string) and deploy the hub stack from the repository
   folder, listing the spoke role ARN for each member account. The spoke role is named
   `eol-scanner-spoke` by default, so its ARN is known before it exists:
   ```bash
   sam deploy --stack-name eol-scanner --region us-east-1 --resolve-s3 \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides \
       AllowedSpokeRoleArnPattern="arn:aws:iam::*:role/eol-scanner-spoke" \
       SpokeRoleArns="arn:aws:iam::123456789012:role/eol-scanner-spoke,arn:aws:iam::111111111111:role/eol-scanner-spoke" \
       ExternalId=<your-external-id> \
       ScanRegions=us-east-1,us-west-2
   ```
2. Capture the hub collector role ARN:
   ```bash
   aws cloudformation describe-stacks --stack-name eol-scanner --region us-east-1 \
     --query "Stacks[0].Outputs[?OutputKey=='CollectorRoleArn'].OutputValue" --output text
   ```
3. From the Organizations management account (or a CloudFormation delegated administrator),
   create a service-managed StackSet from `deployment/spoke-role.yaml`:
   ```bash
   aws cloudformation create-stack-set --stack-set-name eol-scanner-spoke \
     --template-body file://deployment/spoke-role.yaml \
     --permission-model SERVICE_MANAGED \
     --auto-deployment Enabled=true,RetainStacksOnAccountRemoval=false \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameters ParameterKey=HubCollectorRoleArn,ParameterValue=<CollectorRoleArn> \
                  ParameterKey=ExternalId,ParameterValue=<your-external-id> \
                  ParameterKey=OrganizationId,ParameterValue=<your-organization-id>
   ```
   `OrganizationId` (for example `o-a1b2c3d4e5`) is optional. When set, the spoke role also requires the
   caller to belong to your organization, so a role of the same name in another organization cannot use it.
4. Deploy the role to the organizational units to scan. IAM roles are global, so one Region is
   enough:
   ```bash
   aws cloudformation create-stack-instances --stack-set-name eol-scanner-spoke \
     --deployment-targets OrganizationalUnitIds=<ou-id> --regions us-east-1
   ```
   A service-managed StackSet does not deploy to the management account itself. To scan it, deploy
   `deployment/spoke-role.yaml` there as a regular stack.
   With spokes configured, the hub account itself is not scanned by default. If the hub account also
   runs SageMaker AI endpoints, add `ScanHubAccount=true` to the hub stack parameters.
5. Complete steps 6 and 7 of the single-account deployment to subscribe to alerts.

**Parameters**

| Parameter | Default | Description |
|---|---|---|
| `ScheduleExpression` | `rate(1 day)` | EventBridge schedule for the collector. |
| `AlertLeadDays` | `90` | Days before EOP at which a container enters the alert window. |
| `MetricStrategy` | `emf` | `emf`, `aggregate`, or `per-endpoint`; controls custom-metric count and cost (see [Cost](#cost)). |
| `MetadataMaxAgeDays` | `30` | If the bundled DLC metadata is older than this, affected containers are classified as unknown. |
| `MissedRunAlarmDays` | `2` | Days without a completed run before the `eol-scanner-missed-run` alarm rings. If you schedule runs less often than daily, set it to the days between runs plus one, up to 7. The alarm can ring once right after you deploy, until the first run completes; `deployment/deploy.sh --invoke` runs one scan. |
| `LogRetentionDays` | `365` | Days to keep the function logs in Amazon CloudWatch Logs. The logs hold account IDs, Regions, and endpoint names, so lower the value to match your data retention policy. The functions write to the log groups `/eol-scanner/<function>`, which the stack creates and deletes with it. |
| `EnableAccessLogging` | `false` | `true` writes S3 server access logs for the buckets this stack creates to a dedicated log bucket. The log bucket blocks public access, requires TLS, uses SSE-S3 encryption (S3 delivers access logs only to such a bucket), and expires its objects. Access logs are delivered on a best-effort basis, usually within a few hours. |
| `AccessLogRetentionDays` | `90` | Days to keep the S3 server access logs (1-3650). Used only when `EnableAccessLogging` is `true`. If you turn `EnableAccessLogging` off later, empty the access log bucket first; otherwise CloudFormation cannot delete it. |
| `EnableHtmlInventory` | `false` | `true` writes a private HTML report and a CSV file to an S3 bucket on each run. See [Share the report](docs/sharing-the-report.md). |
| `AlarmNotificationTopicArn` | _(empty)_ | Existing SNS topic for alerts. Empty creates an encrypted topic. A topic you supply must allow Amazon CloudWatch alarms to publish to it; if it is encrypted, use a customer managed key, because alarms cannot use the AWS managed `alias/aws/sns` key. |
| `ScanRegions` | _(empty)_ | Comma-separated Regions to scan. Empty scans the stack's own Region. |
| `AllowedSpokeRoleArnPattern` | _(empty)_ | ARN pattern of spoke roles the collector may assume. Empty means single-account. |
| `SpokeRoleArns` | _(empty)_ | Comma-separated spoke role ARNs; each must match `AllowedSpokeRoleArnPattern`. |
| `ScanHubAccount` | `auto` | Also scan the hub account itself. `auto` scans it only when `SpokeRoleArns` is empty; set `true` if the hub account also runs endpoints. |
| `ExternalId` | _(empty)_ | External ID the spoke roles require. |
| `MaxRetryAttempts` | `5` | Maximum SDK retries for throttled or transient SageMaker and STS calls. |
| `RetryMode` | `standard` | `standard` or `adaptive`; `adaptive` adds client-side rate limiting for large fan-outs. |
| `MaxConcurrentTargets` | `8` | Account and Region targets scanned in parallel (1-32). |
| `EnableDataRefresh` | `false` | `true` keeps the End of Patch data current through a weekly refresh function and a private S3 bucket. See [Keep the data current](#keep-the-data-current). |
| `DataRefreshSchedule` | `rate(7 days)` | Schedule for the refresh function. |
| `DataSourceUrl` | _the data file in this folder of `awslabs/support-solutions-aws`_ | The `raw.githubusercontent.com` URL of the data file that the refresh downloads. |

### Keep the data current

The data that decides each verdict ships inside the function, and it goes stale after
`MetadataMaxAgeDays` (30 days). Set `EnableDataRefresh=true` to keep it current without redeploying.
A weekly function downloads the published data file, checks it, and stores it in a private S3 bucket.
The scanner uses that copy when it is newer than the bundled one.

```bash
sam deploy --stack-name eol-scanner --region us-east-1 --resolve-s3 \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides EnableDataRefresh=true
```

The refresh keeps the data safe in four ways:
- The function downloads from one host over HTTPS only, refuses redirects, and caps the size.
- It stores the file only after it passes checks: the expected format, a snapshot date that is not older
  than the stored data or in the future, every framework present, and a registry account that matches the
  bundled one for each Region. Anything else is rejected and nothing is stored.
- It copies the file as published and never changes its snapshot date. If the source stops updating,
  the data ages and containers become unknown, as they do without the refresh.
- If anything fails, the scanner falls back to the data bundled in the package.

The first refresh runs within a week of deployment. To run it now:

```bash
aws lambda invoke --function-name eol-scanner-data-refresh --region us-east-1 out.json
```

A failed refresh raises the `eol-scanner-data-refresh-failed` alarm. By default the function downloads from
the data file of this Guidance in `awslabs/support-solutions-aws`. That file is updated on a best-effort basis
with no schedule promised, so the function can only keep your data as current as that file. Set `DataSourceUrl`
to a `raw.githubusercontent.com` URL in your own fork to control what it publishes. The refresh needs outbound
internet access, which the function has because it does not run in a VPC.

### Maintain the data yourself

If you need to control how fresh your data is, refresh it in your own copy of this Guidance and point your stack at it:

1. Fork the repository, or copy this folder into a repository you own.
2. From the Guidance folder, refresh the data, run the checks, and read the diff. The data decides security
   verdicts, so review it before you merge it. Set `GITHUB_TOKEN` to avoid GitHub API rate limits.
   ```bash
   make refresh-data
   make ci
   git diff src/eol/data/dlc_available_images.json
   ```
3. Run these steps on a schedule that you own, for example a weekly GitHub Actions workflow in your repository that
   opens a pull request for review. [docs/metadata-refresh.md](docs/metadata-refresh.md) has a sample workflow.
4. Deploy with `EnableDataRefresh=true` and set `DataSourceUrl` to the raw URL of the data file in your repository.
   The URL must start with `https://raw.githubusercontent.com/`, because the refresh function does not authenticate.
   ```bash
   sam deploy --stack-name eol-scanner --region us-east-1 --resolve-s3 \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides EnableDataRefresh=true \
       DataSourceUrl=https://raw.githubusercontent.com/<your-account>/<your-repository>/main/<path-to>/src/eol/data/dlc_available_images.json
   ```

If you cannot use a public GitHub repository, refresh the data in your copy and redeploy at least every 30 days instead.

### Scaling to many accounts and Regions

The default stack (`template.yaml`) runs one scheduled AWS Lambda function that scans your targets
in parallel (`MaxConcurrentTargets`). This suits a single account or a modest number of account and
Region combinations.

For a large AWS Organization (tens to hundreds of accounts across many Regions), deploy the
organization-wide stack (`template-organization.yaml`) in your hub account instead. It uses AWS Step
Functions to fan the work out, so a single function's timeout does not bound the run:

1. A discovery function lists your active accounts with AWS Organizations and expands them across
   the Regions you choose.
2. A Step Functions Distributed Map runs one worker function for each account and Region, so the
   scan scales horizontally.
3. An aggregator function combines the results and publishes the same metrics, alerts, and optional
   inventory as the single-account stack.

Deploy the stack in an account that can call `organizations:ListAccounts`. Use a delegated
administrator account for an AWS service, such as AWS CloudFormation StackSets, to keep the scan
code out of the management account. The Organizations list calls that discovery makes work from
such an account without a resource-based delegation policy. Deploy the spoke role in the management
account too, because discovery scans it through the same role as the other member accounts. Scan only the Regions you use to keep each run
fast and inexpensive. The single-account and organization-wide stacks use fixed resource names, so
do not deploy both in the same account and Region.

1. Build and deploy the stack from the repository folder:
   ```bash
   sam build --template-file template-organization.yaml
   sam deploy --stack-name eol-scanner-org --region us-east-1 --resolve-s3 \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides ExternalId=<your-external-id> ScanRegions=us-east-1,us-west-2
   ```
2. Capture the worker function role ARN. The spoke role trusts this role:
   ```bash
   aws lambda get-function-configuration --function-name eol-scanner-worker \
     --region us-east-1 --query Role --output text
   ```
3. Create and deploy the spoke role StackSet as in steps 3 and 4 of the cross-account
   instructions, passing the worker role ARN as `HubCollectorRoleArn`. Use the same
   `ExternalId` as the hub stack.
4. Subscribe to the alert topic as in steps 6 and 7 of the single-account instructions. This stack
   has no `AlertTopicArn` output, so read the topic from the stack resources:
   ```bash
   aws cloudformation describe-stack-resources --stack-name eol-scanner-org --region us-east-1 \
     --query "StackResources[?ResourceType=='AWS::SNS::Topic'].PhysicalResourceId" --output text
   ```
5. Start a run and watch it in the Step Functions console. The stack outputs
   `StateMachineArn` and `ResultsBucketName`:
   ```bash
   aws stepfunctions start-execution --state-machine-arn <StateMachineArn> --region us-east-1
   ```

These parameters are specific to the organization-wide stack. It also accepts `ScheduleExpression`,
`ScanRegions`, `ExternalId`, `AllowedSpokeRoleArnPattern`, `AlertLeadDays`, `MetadataMaxAgeDays`,
`MetricStrategy`, `AlarmNotificationTopicArn`, `LogRetentionDays`, `EnableAccessLogging`, `AccessLogRetentionDays`,
`EnableHtmlInventory`, `EnableDataRefresh`,
`DataRefreshSchedule`, and `DataSourceUrl` with the same meaning as above.

| Parameter | Default | Description |
|---|---|---|
| `OrgOuId` | _(empty)_ | Limits discovery to the active accounts in one organizational unit and every unit nested under it. Empty scans every active account in the organization. |
| `SpokeRoleName` | `eol-scanner-spoke` | Name of the spoke role in each member account. Keep it the same as the StackSet. |
| `MaxConcurrency` | `40` | Worker executions that run in parallel. The worker function reserves this much Lambda concurrency. |
| `ToleratedFailurePercentage` | `25` | Share of targets (0-100) whose worker may fail after retries before the run fails. |

One failing account does not stop the run. A member account that denies the role or is unreachable
is recorded as a failed target and counted in the `FailedTargets` metric, and the other accounts
still report. Each worker retries throttling and service errors automatically. If a worker still
crashes or times out, the run continues as long as the share of such targets stays within
`ToleratedFailurePercentage` (default 25), and the aggregator counts those targets as failed too.
Above that share the run fails, which shows in the Step Functions console and raises the
`eol-scanner-fanout-run-failed` alarm. A failed run publishes no metrics or alerts of its own, so
subscribe to the alert topic to hear about it. If you set `AlarmNotificationTopicArn` to your own
topic, the topic must let Amazon CloudWatch alarms publish to it. If it is encrypted, it needs a
customer managed key whose key policy allows `cloudwatch.amazonaws.com` to call `kms:Decrypt` and
`kms:GenerateDataKey*`, because alarms cannot use the AWS managed `alias/aws/sns` key. The topic
that the stack creates is already set up this way. Keep `MaxConcurrency` within your account's
Lambda concurrency quota.

## Deployment Validation

1. Confirm the stack status is `CREATE_COMPLETE`:
   ```bash
   aws cloudformation describe-stacks --stack-name eol-scanner \
     --query "Stacks[0].StackStatus" --output text
   ```
2. Confirm the collector function exists:
   ```bash
   aws lambda get-function --function-name eol-scanner-collector \
     --query "Configuration.State" --output text
   ```
3. In the Amazon SNS console, confirm that your email subscription shows **Confirmed**.

## Running the Guidance

The collector runs on its schedule. To run it now:

1. Invoke the function:
   ```bash
   aws lambda invoke --function-name eol-scanner-collector \
     --cli-binary-format raw-in-base64-out --payload '{}' result.json
   ```
2. Read the result. `succeeded` and `failed` list the account and Region targets, and `records`
   holds one entry per container image, for example:
   ```json
   {
     "image_uri": "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.29.0-lmi10.0.0-cu124",
     "framework": "djl-inference",
     "version": "0.29.0",
     "lmi_version": "10.0.0",
     "release_date": "2024-06-06",
     "eol_date": "2024-12-06",
     "eol_source": "release+6mo",
     "band": "PAST_EOL",
     "days_to_eol": -732,
     "action": "Upgrade now \u2014 container is past End of Patch; no further CVE fixes.",
     "recommended_target": "0.40.0-lmi31.0.0",
     "recommended_image": "763104351884.dkr.ecr.us-east-1.amazonaws.com/djl-inference:0.40.0-lmi31.0.0-cu130",
     "reason": null
   }
   ```
   `eol_source` is `published-eol` when the date comes from the AWS support policy page,
   `release+6mo` for a DJL-LMI image (six months after its first release), and `release+365` when it
   is an estimate of the release date plus 365 days. `recommended_target` is a framework
   version. `recommended_image` is the image to move to, in the same account and Region as the
   current image, with a tag that matches your hardware. It is `null` when the band needs no action,
   or when more than one tag fits and the Guidance does not guess. To act on it, follow the
   [upgrade guide](docs/upgrade-guide.md).
   Each record also names its source (`source_type`, `source_name`, `model_name`; `source_type` is
   `endpoint`, `endpoint-shadow`, `inference-component`, or `cluster`) and, for endpoints, how the
   image was found (`found_via`: `both` when the running image and the configured model agree,
   `deployed-image` or `model` when only one path found it). If an endpoint is running one image
   while its configuration names another, as during an update, both appear as separate records. Each
   record names its target (`target_account`, `target_region`). `band` is one of `PAST_EOL`, `RUNWAY` (within
   `AlertLeadDays` of EOP), `SUPPORTED`, or `UNKNOWN`. An `UNKNOWN` record carries a `reason`:
   `unparsed-image`, `no-image-found`, `not-aws-dlc`, `registry-unverified`, `neuron-unverified`,
   `framework-not-tracked`, `version-not-in-snapshot`, or `stale-metadata`. The inventory report
   shows it in the "Why unknown" column and explains each reason below the table. An inference component that reports no image, such as
   one that is still being created, appears as `no-image-found` with its status, so a gap in
   coverage is visible and not silent. An adapter component is not listed, because it runs inside
   its base component, which is scanned on its own.
   The Guidance does not write CSV or Excel files. To get a spreadsheet, convert the records:
   ```bash
   jq -r '.records[] | [.target_account, .target_region, .source_type, .source_name, .image_uri,
     .band, .eol_date, .days_to_eol, .recommended_target, .reason] | @csv' result.json > eol.csv
   ```
3. In the CloudWatch console, open the `SageMaker/ContainerEOL` namespace. `ImageCount` by `Band`
   shows how many containers are in each status, and `FailedTargets` shows targets the run could
   not scan.
4. When a container enters the alert window or passes EOP, the subscribed address receives an
   email with the subject `SageMaker AI container EOP: <n> past-EOP, <n> approaching`, listing each
   affected container, its recommended upgrade target, and the image to move to. The email opens with
   the location of the full report, then the fleet counts and the five most urgent containers. Each
   container has its own block, with the recommendation on its own line. Amazon SNS sends email as plain
   text, so the email marks what matters with capitals and rules, not bold type. A container that stays in the same
   status does not alert again.
5. If `EnableHtmlInventory` is `true`, download the latest report as a CSV file or an HTML page. The
   bucket is private and not served anywhere. Each run also keeps a dated copy under
   `inventory/<yyyy>/<mm>/<dd>/`:
   ```bash
   aws s3 cp s3://eol-scanner-inventory-<account-id>-<region>/inventory/latest/eol-inventory.csv .
   ```
   To give your stakeholders access, see [Share the report](docs/sharing-the-report.md).

## Next Steps

- Upgrade the containers that the report flags, with the [upgrade guide](docs/upgrade-guide.md).
- Lower or raise `AlertLeadDays` to match your patching cycle.
- Add `ScanRegions` and spoke accounts as your SageMaker footprint grows.
- Send alerts to your existing incident channel by setting `AlarmNotificationTopicArn`, or
  subscribe a chat or ticketing integration to the topic.
- Create CloudWatch alarms or dashboards on `ImageCount` where `Band` is `PAST_EOL`. The stack already
  alarms on `FailedTargets` (`eol-scanner-failed-targets`), so a member account whose role stops
  working does not go unnoticed.
- Turn on `EnableDataRefresh`, or redeploy at least every 30 days, to keep the DLC metadata current.
  Containers are classified as unknown, with the reason `stale-metadata`, once the data is older than
  `MetadataMaxAgeDays`. See [docs/metadata-refresh.md](docs/metadata-refresh.md).

## Cleanup

1. Empty the buckets first: the inventory bucket if you turned on `EnableHtmlInventory`, the data
   bucket if you turned on `EnableDataRefresh`, the access log bucket if you turned on `EnableAccessLogging`,
   and the results bucket of the organization-wide stack. These buckets are versioned, so delete
   all object versions (for example, with **Empty** in the Amazon S3 console); CloudFormation
   cannot delete a bucket that still holds objects.
2. Delete the stack. `make destroy` deletes the single-account stack; for the organization-wide
   stack, run `sam delete --stack-name eol-scanner-org --region us-east-1`:
   ```bash
   make destroy
   ```
   The customer managed key for the alert topic goes into a pending deletion state, and AWS KMS
   deletes it after the waiting period, which is 30 days by default. If you deployed an earlier
   version of this Guidance, its functions wrote to the log groups `/aws/lambda/eol-scanner-*`. Those
   groups have no retention period and remain after you update or delete the stack, so delete them
   or set a retention period on them.
3. If you deployed spoke roles, delete the stack instances, wait for the operation to finish,
   then delete the StackSet, from the account that created it:
   ```bash
   aws cloudformation delete-stack-instances --stack-set-name eol-scanner-spoke \
     --deployment-targets OrganizationalUnitIds=<ou-id> --regions us-east-1 --no-retain-stacks
   aws cloudformation delete-stack-set --stack-set-name eol-scanner-spoke
   ```

## FAQ, known issues, additional considerations, and limitations

**In scope:** AWS Deep Learning Containers (DLC) and DJL-LMI images that run on SageMaker AI
endpoints (real-time and serverless, including shadow variants), inference components, and
HyperPod clusters.

**Not scanned:** the Guidance reads only endpoints, inference components, and HyperPod clusters. It does not look
at training jobs, processing jobs, batch transform jobs, pipeline step definitions, or Amazon SageMaker
Studio and notebook applications. A container that runs only there is missing from the report, so a
clean report does not mean those containers are current.

**Not judged:** these images appear in the report as `UNKNOWN` with a reason, never as supported, even
though AWS publishes end of patch dates for some of them in the
[prebuilt SageMaker image support policy](https://docs.aws.amazon.com/sagemaker/latest/dg/pre-built-containers-support-policy.html):
- SageMaker AI framework containers for XGBoost and scikit-learn, and the built-in algorithm
  containers. They come from a different registry account, so the reason is `not-aws-dlc`.
- Hugging Face Text Generation Inference (TGI) and Text Embeddings Inference (TEI) containers, which
  have a 30-day patch window. The reason is `framework-not-tracked`.
- Your own images in Amazon Elastic Container Registry, including images that you build on top of a
  DLC, and AWS Marketplace model packages. The Guidance does not look inside an image that you build on a
  DLC, and its base image can be past EOP, so check the base image yourself.

**Known limits**

- A `SUPPORTED` verdict means the image's framework version is inside its support window. It does
  not mean that your endpoint runs the latest patches. An endpoint keeps the image that it was
  deployed with until you update it, so a supported image can still miss patches that AWS published
  after you deployed it. Patch updates for Deep Learning Containers are not in-place updates, so update
  the endpoint to a newer image to pick them up.
- Some images carry a note, shown in the `Note` column of the report and in the alert email. AWS
  states that it cannot fully patch Ubuntu-based PyTorch 2.8 to 2.10 images, so those images show the
  note even when the version is inside its support window. The band does not change.
- Containers that the Guidance cannot judge appear as `UNKNOWN` with a reason, not as
  supported. These include AWS Neuron images, frameworks the bundled data does not track (for
  example, vLLM and SGLang), and images whose URI the collector cannot parse.
- The verdicts depend on the data. Turn on `EnableDataRefresh` or redeploy at least every 30 days,
  or containers are reported as unknown with the reason `stale-metadata`. You get one email when that
  starts. Until you refresh the data, a container that is past EOP is not flagged.
- The Guidance names the image to move to. It does not change your endpoints. See the
  [upgrade guide](docs/upgrade-guide.md).

**Additional considerations**

- The collector is read-only against SageMaker AI. Its only writes are CloudWatch metrics in the
  `SageMaker/ContainerEOL` namespace, SNS notifications, the DynamoDB status table, and the
  optional S3 reports. With `EnableDataRefresh`, a separate function also writes one data file to its
  own bucket.
- Cross-account access uses a hub-and-spoke role with `sts:ExternalId`, and spoke role ARNs are
  checked against `AllowedSpokeRoleArnPattern`. The hub collector role is named
  `<stack-name>-collector-<region>`, so keep the stack name short enough for a 64-character IAM role
  name.
- The collector scans up to `MaxConcurrentTargets` account and Region targets at the same time, within
  a 15-minute Lambda timeout. Each target is a different account or Region, so parallel scans do not
  share SageMaker AI API limits. A target that fails is reported in `failed` and does not stop the run.
- There is no inbound network endpoint. With `EnableDataRefresh`, the refresh function makes one
  outbound HTTPS request a week to `raw.githubusercontent.com`. The inventory report is not served; serving it to any
  audience needs an authentication layer first.
- See the repository's [SECURITY.md](https://github.com/awslabs/support-solutions-aws/blob/main/SECURITY.md) to report a
  vulnerability, and [docs/threat-model.md](docs/threat-model.md) for the threat model.

For feedback, questions, or suggestions, open a GitHub issue in `awslabs/support-solutions-aws`. Include the
solution name, the steps to reproduce, and the expected and actual behavior.

## Revisions

- November 2026: initial release.

## Notices

*Customers are responsible for making their own independent assessment of the information in this
Guidance. This Guidance: (a) is for informational purposes only, (b) represents AWS current
product offerings and practices, which are subject to change without notice, and (c) does not
create any commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS
products or services are provided "as is" without warranties, representations, or conditions of
any kind, whether express or implied. AWS responsibilities and liabilities to its customers are
controlled by AWS agreements, and this Guidance is not part of, nor does it modify, any agreement
between AWS and its customers.*


## Security disclaimer

This is sample code, for non-production usage. You should work with your security and legal teams to meet your organizational security, regulatory, and compliance requirements before deployment.

## License

MIT-0. See the [LICENSE](../../LICENSE) at the repository root and the [NOTICE](NOTICE) file.

## Authors

- ToAnh Tran
- Tomas Dolezel
- Ashley Budman
