# Implementation guide

> **Sample content, not for production use without additional security testing.** Provided as is, with no warranty of workmanship or fitness for purpose, and no claim of compliance with any regulation or standard.

How to plan, deploy, configure and operate Multi-Account Quota Agent, from one account to an organization (sized by model for about a thousand accounts; the largest organization tested had two). Read it top to bottom once; later you will come back to sections 7 to 9. This guide stands on its own: the other documents go deeper on one subject each and are linked where you need them.

## Quick answers

| You want to | Do this | Section |
|---|---|---|
| Give Multi-Account Quota Agent an AWS organization id, or a delegated administrator, next to account ids | Deploy with `--parameters AllowedOrganizationIds=<o-id>`, register the organization in the console or with `PUT /organizations/{org_id}`, deploy the onboarding stack once. Account ids keep working. | [7](#7-onboard-accounts) |
| Choose the Amazon Bedrock model and know what it costs | `ModelId` is a free-text parameter with the default `global.anthropic.claude-sonnet-4-6`. Look up your id with three commands, leave the prices at 0 for the default. The default costs about 0.0193 USD of Bedrock for a simple answer (Measured on a stack deployed from the default build before this release, warm prompt cache). | [5](#5-choose-and-configure-the-model), [MODELS.md](MODELS.md) |
| See a dashboard per part of your estate | Create workloads: each is a saved scope of services, accounts and Regions with its own dashboard. There are no pre-built types. | [8](#8-create-workloads), [WORKLOADS.md](WORKLOADS.md) |
| Know what is not covered | Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [SERVICES.md](SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it. | [SERVICES.md](SERVICES.md) |
| Know the monthly cost | About 29 USD a month fixed plus about 0.023 USD an answer on the default model (Measured on a stack deployed from the default build before this release, warm prompt cache; about 0.046 USD for the first question after five quiet minutes, Modelled), before scan costs that grow with accounts. | [COST_ESTIMATE.md](COST_ESTIMATE.md) |

## 1. Before you start

**Audience.** An engineer who deploys to AWS with the AWS CDK and, for an organization, works with the person who owns the management account.

**Time.** The first deployment bundles the Python dependencies and takes several minutes. Onboarding an organization adds the time of your change process for one stack in the management account.

**Checklist.**

| Need | Why | Check |
|---|---|---|
| An AWS account and credentials that can create IAM roles, Lambda, API Gateway, CloudFront, WAF, Cognito, DynamoDB, S3, KMS, SNS, Budgets, Bedrock guardrails and CloudFormation resources | the hub stack creates them ([PERMISSIONS.md](PERMISSIONS.md)) | `aws sts get-caller-identity` |
| Node.js 20 or later and npm | the CDK app and the console build | `node --version` |
| Python 3 with `pip` and network access, or Docker | the CDK app bundles the agent dependencies; the scripts in `scripts/` need Python 3.10 or later, and the Python test suites need 3.12 or later | `python3 --version` |
| AWS CLI v2 | sign-in setup, spoke deployment, the verification script | `aws --version` |
| A bootstrapped CDK environment | once per account and Region, and yours may be bootstrapped already. The bootstrap command runs the CDK app, so section 4 runs it after the install and the build | section 4 |
| Lambda concurrency limit of at least 111 | the stack reserves 10 executions for the agent and 1 for the scanner, and Lambda keeps 100 unreserved (the limit must be 101 plus `AgentReservedConcurrency`) | `aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions` |
| Amazon Bedrock model access in the stack Region for the model you choose | chat and the scan summary call it | [MODELS.md](MODELS.md) |
| For an organization: all features enabled; trusted access for CloudFormation StackSets; the management account or a delegated administrator for StackSets | the onboarding stack needs them | `aws cloudformation describe-organizations-access` must print `ENABLED` (see below) |

On a lower Lambda limit (new accounts start at 10; any limit below 111 is too low), deploy with `--parameters AgentReservedConcurrency=0`, which skips both reservations, or request a quota increase first.

The stack also sets the API Gateway logging setting of the account in the stack Region: it creates a role for API Gateway logs and names it in the setting, which belongs to the account and the Region, not to one API. If other REST APIs of that Region log through another role, check that before you deploy (`aws apigateway get-account --region <region> --query cloudwatchRoleArn` names the role in use). Section 10 says what stays after a destroy.

For an organization, check and, if needed, activate trusted access in the management account. Trust the answer of CloudFormation: AWS Organizations may list the StackSets service principal as enabled while CloudFormation says `DISABLED`, and then the onboarding stack fails with "You must enable organizations access to operate a service managed stack set".

```bash
aws cloudformation describe-organizations-access    # expect Status ENABLED
aws cloudformation activate-organizations-access    # only if it printed DISABLED; it creates a service-linked role
```

Trusted access is a setting of the whole organization, and the clean-up in section 10 does not switch it off. `aws cloudformation deactivate-organizations-access` exists, but AWS refuses it while an account is registered as a delegated administrator for StackSets, so the activation cannot always be undone. After a successful deactivation the management account can no longer create or manage service-managed StackSets for the organization ([DeactivateOrganizationsAccess](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_DeactivateOrganizationsAccess.html)), and the service-linked role that the activation created stays. The details are in [ORGANIZATIONS.md](ORGANIZATIONS.md#trusted-access-for-stacksets-check-it-activate-it).

## 2. Plan the deployment

| Decision | Options | Guidance |
|---|---|---|
| Model | the default global profile; a geography profile (`us.`, `eu.`, `au.`, `jp.`); a foundation model id | Keep the default unless data must stay in one geography. A global profile may process requests in any supported commercial Region. See [MODELS.md](MODELS.md). |
| Region | one Region for the hub | Everything Multi-Account Quota Agent stores stays there. A geography profile must fit it. The CDK commands and the `aws` commands of this guide use the Region of your profile or of the shell variable `AWS_REGION`, so set it before the first command; `scripts/verify_deployment.py` does not read it and takes `--region`. |
| Account pattern | one account; a few account ids; an organization; both | Up to 25 ids in `AllowedSpokeAccountIds` and 10 organization ids. Bigger fleets use organizations. |
| Workloads | one dashboard per part of your estate | Start with the workload All accounts, then add workloads for production and test ([WORKLOADS.md](WORKLOADS.md)). |
| Cost levers | `FleetScanSchedule`, workload scoping, Regions per account, the OUs you import | The scan, not the model, grows with the number of accounts ([COST_ESTIMATE.md](COST_ESTIMATE.md), section 10). |

## 3. Parameters you will set

All parameters are CloudFormation parameters of the hub stack, passed with `--parameters Name=Value` on `cdk deploy`. The full generated list is in the README, section Configuration reference. These matter most:

| Parameter | Default | Set it when | Notes |
|---|---|---|---|
| `ModelId` | `global.anthropic.claude-sonnet-4-6` | you want another model or a geography profile | Free text, ids only, at most 128 characters. |
| `ProactiveModelId` | empty (same as `ModelId`) | you want a different model for the scan summary and for event analyses | A cheaper model saves at most about 3 USD a month. |
| `InputUsdPerMillion`, `OutputUsdPerMillion` | 0 and 0 | you change `ModelId` and want a cost estimate and the spend alarm | 0 means the built-in price for the default model and "price not set" for any other. |
| `AllowedSpokeAccountIds` | empty | you want to limit the accounts the hub may assume a role in | At most 25 ids. With organizations listed, Multi-Account Quota Agent enforces the list, not IAM. |
| `AllowedOrganizationIds` | empty | you want to onboard by organization id | Up to 10 ids; empty keeps organization onboarding off (HTTP 409). |
| `OrgSyncSchedule` | `rate(1 day)` | you want another sync frequency | Active only while `AllowedOrganizationIds` is set. |
| `FleetScanSchedule` | `rate(3 hours)` | you want to trade freshness for cost | Each step of the schedule changes the CloudWatch reads. |
| `FleetScanModelMaxPerDay` | 4 | you want fewer or more scan summaries | A cap on model calls a day, whatever the schedule. |
| `BedrockHourlyUsdThreshold` | 10 | you know your expected spend | The alarm notifies; it stops nothing. |
| `AlertEmail` | empty | you want e-mail for alarms and budgets | Confirm the SNS subscription. |
| `AgentReservedConcurrency` | 10 | your Lambda limit is below 111 (use 0) | 0 skips both reservations. |

## 4. Deploy the hub

Get the solution folder (clone the repository that contains it, or download that folder) and run every command of this section from the folder that contains `package.json` (the root of this solution, for example the folder AI-ML/multi-account-quota-agent when you cloned the collection repository); the `npm run` scripts change into the right directory themselves.

```bash
npm run install:all
npm run build
(cd source/resources && npx cdk bootstrap)          # once per account and Region; skip it if they are bootstrapped already
npm run deploy -- -c stackName=multi-account-quota-agent --parameters AlertEmail=you@example.com
```

`cdk bootstrap` runs the CDK app, so it must come after the install and the build. The deploy command asks you to approve the IAM changes of the stack. In a shell that cannot answer the question (a script or a pipeline), CDK stops because it has no terminal to ask: add `--require-approval never` to the deploy command there.

If you already know the organization you will onboard, pass its id now, because the default keeps organization onboarding off and a first attempt would be HTTP 409:

```bash
npm run deploy -- -c stackName=multi-account-quota-agent --parameters AllowedOrganizationIds=o-abcde12345
```

The stack name is `multi-account-quota-agent` unless you pass a different `-c stackName=<name>` to every deploy and destroy command (2 to 31 characters: lowercase letters, digits and hyphens, starting with a letter, without `aws`, `amazon` or `cognito`). When the deploy finishes, read the outputs: `FrontendUrl`, `UserPoolId`, `AgentRoleArn`, `ScannerRoleArn`, `EffectiveModelId`, `EffectiveProactiveModelId`.

```bash
aws cloudformation describe-stacks --stack-name multi-account-quota-agent --query 'Stacks[0].Outputs'
```

Sign-up is disabled, so an administrator creates users. Put your first user in the approver group, which can register accounts and organizations, create workloads and start scans:

```bash
POOL=$(aws cloudformation describe-stacks --stack-name multi-account-quota-agent \
  --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)
aws cognito-idp admin-create-user --user-pool-id "$POOL" --username you@example.com \
  --message-action SUPPRESS --user-attributes Name=email,Value=you@example.com Name=email_verified,Value=true
aws cognito-idp admin-set-user-password --user-pool-id "$POOL" --username you@example.com \
  --password '<12 or more characters with upper, lower, digit and symbol>' --permanent
aws cognito-idp admin-add-user-to-group --user-pool-id "$POOL" --username you@example.com --group-name quota-approvers
```

Use `quota-viewers` for people who only ask questions and read dashboards. A user who signs in before being added to a group must sign out and in again. Open `FrontendUrl`, sign in, and choose **Scan fleet** on the Dashboard to start one fleet scan so that the quota lists are cached.

## 5. Choose and configure the model

The default needs no change. To use another model, look up its id and deploy with the new value and the prices (from the root of the solution):

```bash
npm run deploy -- -c stackName=multi-account-quota-agent --parameters ModelId=<id> --parameters InputUsdPerMillion=<price> --parameters OutputUsdPerMillion=<price>
```

CDK keeps the previous value of every parameter you do not name. In the console you can instead choose CloudFormation, the stack, **Update**, **Use existing template** and change the parameters. `aws cloudformation deploy` cannot deploy the hub, because the template references assets. Leave the prices at 0 to show no cost estimate for a model other than the default.

If you deployed the spoke demo (`-c deploySpokeDemo=true`, section 6), repeat the demo context on every later deploy of the hub, here and in section 7. The demo stack imports two outputs of the hub stack, and CloudFormation does not allow a change to an output that another stack imports ([exported outputs](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-cfn-stack-exports.html)). Without the context the app has one stack, the hub template no longer has those two outputs and CloudFormation rejects the update. With the context the app has two stacks, so the command names both with `--all` and qualifies each parameter with the stack it belongs to:

```bash
npm run deploy -- --all -c stackName=multi-account-quota-agent -c deploySpokeDemo=true -c spokeExternalId=<external id of the demo> \
  --parameters multi-account-quota-agent:ModelId=<id> --parameters multi-account-quota-agent:InputUsdPerMillion=<price> --parameters multi-account-quota-agent:OutputUsdPerMillion=<price>
```

Use the external id of the demo. If you no longer have it, pass any valid value (16 to 1224 characters): the demo stack keeps the id it has, because CDK keeps the previous value of a parameter you do not name.

[MODELS.md](MODELS.md) has the look-up commands, the three id shapes, the geography versus global choice, the token usage and cost of the default, and the error reasons. After a change, choose **Clear chat**.

## 6. Verify

The script is meant for a test or demo deployment, not for a production account that holds real users. A real run, also one limited with `--only`, creates four temporary Cognito users in the user pool of the stack, one of them an approver, and deletes them when it ends. The users sign in with a password only, so `MfaMode` must be `OFF` or `OPTIONAL` on that stack. A full run also subscribes one SQS queue to the alert topic, creates and deletes a few workloads, starts a fleet scan and workload scans, and, when a demo spoke exists, registers the hub account as a spoke and removes it again. A fleet scan can call the scan model for its summary and publish it to the alert topic, so the address in `AlertEmail` can receive a message. It writes audit records, which are append-only and stay. The operator needs the permissions listed in [scripts/README.md](../scripts/README.md), which also lists what the run changes, and `--dry-run` prints the plan without calling anything.

```bash
# from the root of the solution
python3 -m venv .venv && . .venv/bin/activate
pip install boto3==1.43.109 requests==2.34.2
python scripts/verify_deployment.py --stack multi-account-quota-agent --region <region> --no-model-calls
```

`--no-model-calls` skips the five checks that are marked as calling the model: the isolation of conversations between users, the refusal of an increase request from a user who is not an approver, the model probe, and one chat check each in the workloads and multi-account groups. Two checks that depend on the isolation check are skipped with it: the chat audit record and the absence of prompt text in the logs. The multi-account checks are skipped as well when no demo spoke exists (see below). A skipped check does not change the exit code, so a run with skipped checks can end with 0: read the skipped checks in the output and in the report. A check that passed found what it looks for on this stack (the Checks table in [scripts/README.md](../scripts/README.md) lists them). The run does not show that conversations are isolated between users: for that, run `python scripts/verify_deployment.py --stack multi-account-quota-agent --region <region> --only isolation`, without `--no-model-calls`. It does not show that the account registry works (the multi-account checks below), and it does not show that your organization roles work (the organization checks below).

Before the first chat:

1. Submit the Anthropic use case details once in the Amazon Bedrock console if your account has not used an Anthropic model.
2. In a production account, read the model id from the `EffectiveModelId` output of the stack and ask one question in **Chat**. On a test or demo stack, run `python scripts/verify_deployment.py --stack multi-account-quota-agent --region <region> --only model` (it creates the temporary users described above). The script compares the configuration, simulates the IAM statements and makes two real calls with a tool, one through the agent function and one through the scanner function.
3. A new account may start with low tokens-per-minute quotas for the model. Check Service Quotas and request an increase if chat is throttled.

The multi-account checks register the hub account itself as a demo spoke. They run when the stack `<stack>-spoke-demo` exists (deploy the hub with `-c deploySpokeDemo=true`, see [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md); once the demo stack exists, every later deploy of the hub must repeat that context, see section 5) or when `--spoke-role-arn` names a spoke role in the hub account; otherwise they are skipped. A spoke in another account is checked with **Verify** on its row in the console, not with this script.

The import round trip of the organization checks runs only when you pass `--organization-id o-abcde12345 --org-reader-role-arn <onboarding stack output OrgReaderRoleArn> --org-external-id <the external id the onboarding stack was deployed with>`. It registers the organization with all organizational units in scope and without the management account, counts and imports its accounts, and removes the registration again with its accounts disabled, so use it for an organization that is not registered in the stack. If the organization is already registered, the check is skipped and the registration stays as it is. `--skip-organizations` leaves the organization checks out.

## 7. Onboard accounts

### 7.1 One account

Register the account in the console (**Accounts**, **Add account or organization**, enter the 12-digit id), deploy the spoke template in that account with the external id shown once, and choose **Verify**. [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md) has the three deployment paths (one command, a StackSet, the console).

### 7.2 An organization from the management account

1. Update the hub with `AllowedOrganizationIds=<o-id>` (section 4; with the demo context of section 5 if you deployed the demo).
2. Register the organization: **Accounts**, **Add account or organization**, enter the `o-` id. Registering stores its scope and runs a quick verify; it imports nothing. In the wizard choose "In another account" or "In this account" for the account that holds the reader role (for another account, also give its type: the management account or a delegated administrator), choose "The whole organization" or "Selected organizational units", and copy the external id: it is shown once and is shared by every account of the organization.
3. In the management account, deploy the onboarding stack in the Region where you want the StackSet to live. Copy the **Deploy command** that the wizard shows in its step **Deploy the roles**: it deploys `spoke/multi-account-quota-agent-org-onboarding.template.yaml` as the stack `multi-account-quota-agent-org-onboarding`, with `--capabilities CAPABILITY_NAMED_IAM`, `DeployedIn=ManagementAccount` and your values ([ORGANIZATIONS.md](ORGANIZATIONS.md#3-deploy-the-onboarding-stack) writes the command out). Target the same OUs you include. A StackSet is a regional resource, so run every later StackSet command in that Region.
4. Choose **Verify**, then **Check accounts**: a dry run that counts what an import would create and writes no account.
5. Wait until the StackSet instances are `CURRENT`, then choose **Import**.

Registering an organization in the console, or with `PUT /organizations/{org_id}`, after `AllowedOrganizationIds` allow-lists it is how you give an organization id when you configure the solution. Every command is in [ORGANIZATIONS.md](ORGANIZATIONS.md).

### 7.3 A delegated administrator

You do not need the management account for daily work. Deploy the onboarding stack in an account that is registered as a delegated administrator for CloudFormation StackSets, with `DeployedIn=DelegatedAdmin`. Three facts from AWS: any delegated administrator, of any service, gets the Organizations read actions; Service Quotas has no delegated administrator; StackSets has one. A delegated administrator for StackSets has full deploy rights across the organization, so choose it with care ([delegated administrator](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-delegated-admin.html)). Only the reader role of the onboarding stack was checked in a delegated administrator; creating the StackSet from a delegated administrator was not run ([ORGANIZATIONS.md](ORGANIZATIONS.md), section Known limitation).

### 7.4 Combine ids and organizations

Account ids and organizations coexist. An account id that belongs to a registered organization converts the imported account to a manual account that keeps the organization's external id. With organizations listed, `AllowedSpokeAccountIds` is enforced by Multi-Account Quota Agent, not by IAM.

### 7.5 What the import does and does not do

- The first sync only counts. **Import** starts the import and is a decision of an approver. Only the first Import is a decision; later syncs import new members of the scope without one.
- The import reads the organization with `ListAccounts` in the Region `us-east-1` and stores each `ACTIVE` account in scope as a registered account with the status `pending_role`. Multi-Account Quota Agent verifies each role and promotes the account to `active`.
- If you lost the external id, read it back from the hub account (it is not a secret): `aws ssm get-parameter --with-decryption --name "<ExternalIdParameterPrefix output><o-id>/external-id" --query Parameter.Value --output text`.
- Wait until the StackSet instances are `CURRENT`, then import. The scope that you target in the StackSet must be the scope that you include, because excluding an OU in Multi-Account Quota Agent only skips the import.
- Whoever controls OU placement in the organization controls which accounts Multi-Account Quota Agent may import, and the account whose reader role you register can list every account, name and OU. A sync never widens the groups of an existing account by itself.
- A sync never deletes an account. The management account is not imported unless you include it, and StackSets never deploy to it.

### 7.6 Scale advice and cost

Importing a large organization multiplies the cost of the scheduled scan, because the scan reads usage metrics for every account and Region. The numbers are Assumed: about 2.88 USD a month per account and Region at the default schedule, so 2,880 USD a month if a scan of 1,000 accounts in one Region completed every time. One scan run covers about 3,000 account-Region-service units, so runs to cover the fleet = ceil(accounts x Regions x services / 3,000): 1,000 accounts and 23 services need 8 runs (24 hours at the 3-hour default) in one Region and 23 runs (about 70 hours) in three. In practice the rotation needs 24 runs, about 72 hours: a run covers 43 whole accounts in three Regions, and the hub account is read in every run and sits outside the rotation, so the other 999 are covered in ceil(999 / 42) runs ([WORKLOADS.md](WORKLOADS.md), section 6). A large fleet is read in rotation and the dashboards show partial coverage.

Create scoped workloads for the accounts you care about, then turn the scan of All accounts off: choose **Workloads**, the row All accounts, **Edit**; or call `PUT /workloads/all` with `{"scan_enabled": false, "revision": <n>}`. Further levers: `FleetScanSchedule`, the Regions per account (`default_regions`) and the OUs you import ([COST_ESTIMATE.md](COST_ESTIMATE.md), section 10).

## 8. Create workloads

A workload is a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan. Create one per part of your estate:

1. Open **Workloads**, choose **Create workload** and give it a name.
2. Choose services from the catalog, or type a Service Quotas service code for a service beyond the main set.
3. Choose accounts: all you can scan, or ids, an organization, or an OU (`o-abcde12345/ou-ab12-cd34ef56`).
4. Choose Regions, or leave them empty for each account's own Regions.
5. Review and create. Choose **Scan now** to fill the dashboard; otherwise it fills at the next scheduled scan.

Model "production" and "test" as two workloads of the same services and different accounts, OU selectors or Regions. Quotas belong to an account and a Region, so two workloads that share an account and a Region and a service show the same quota twice rather than two environments. In chat, pick a workload next to the account selector, or choose **Ask about this workload** on its dashboard. See [WORKLOADS.md](WORKLOADS.md).

## 9. Operate

| Task | How |
|---|---|
| Alarms | Subscribe an address with `AlertEmail`. The alarms and first actions are in [OPERATIONS.md](OPERATIONS.md). |
| Weekly check | Read the `fleet.scan_completed` events (`truncated`, `targets_skipped`, `targets_unreachable`), the organization status (`partial`, `interrupted`) and the spend alarm. |
| Add an OU | Add it to the organization configuration and to `TargetOrganizationalUnitIds` of the onboarding stack, wait for the instances, check and import. |
| Rotate the organization external id | By hand: update the onboarding stack with the new `ExternalId`, then `aws ssm put-parameter --overwrite` on the organization parameter. A short window of failed assumptions follows. These steps were not run on AWS ([ORGANIZATIONS.md](ORGANIZATIONS.md)). |
| Change the model | Section 5. |
| Control cost | Workload scoping, `FleetScanSchedule`, `UserDailyMaxTokens`, `BedrockHourlyUsdThreshold`, `MonthlyBudgetUsd`. |

## 10. Clean up

Run the steps in this order. Step 3 follows the documented AWS procedure for StackSets and was checked with one member account ([ORGANIZATIONS.md](ORGANIZATIONS.md), section Clean up, has the timings). Step 2 was checked only through the API, with `members=disable`; the **Remove** button of the console, the choice to remove the accounts instead of disabling them and a fleet of many accounts were not checked.

Before you start, read the stack outputs `AuditTableName` and `AuditArchiveBucketName`: the stack and its outputs are gone after the destroy, while the table and the bucket stay (see the table below).

```bash
aws cloudformation describe-stacks --stack-name <stack> --query "Stacks[0].Outputs[?OutputKey=='AuditTableName' || OutputKey=='AuditArchiveBucketName'].[OutputKey,OutputValue]" --output text
```

1. Optional: delete your workloads in the console.
2. Delete registered organizations in the console (**Remove**) and choose **Remove its accounts**; the default, **Disable its accounts**, keeps the imported accounts in the list and keeps the external id parameter of the organization.
3. Delete the organization stack. The deletion of StackSet instances is asynchronous, so delete the instances first and poll until they are gone:

   ```bash
   OP=$(aws cloudformation delete-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke \
     --deployment-targets OrganizationalUnitIds=<ou> --regions <spoke-region> --no-retain-stacks \
     --call-as SELF --query OperationId --output text)
   aws cloudformation describe-stack-set-operation --stack-set-name MultiAccountQuotaAgent-Spoke \
     --operation-id $OP --call-as SELF --query StackSetOperation.Status --output text
   ```

   Repeat the second command until it prints `SUCCEEDED`, then delete the onboarding stack (`aws cloudformation delete-stack --stack-name multi-account-quota-agent-org-onboarding`, the name in the command of the wizard). A StackSet is a regional resource, so run all of these commands in the Region where you deployed the onboarding stack. If the status is `FAILED` or `STOPPED`, read `aws cloudformation list-stack-set-operation-results --stack-set-name MultiAccountQuotaAgent-Spoke --operation-id $OP --call-as SELF`, fix the cause and delete the instances again. Use `--call-as DELEGATED_ADMIN` in the StackSet commands when the onboarding stack lives in a delegated administrator; that variant was not run.
4. Delete spoke stacks in accounts you registered by id (`aws cloudformation delete-stack --stack-name multi-account-quota-agent-spoke`), or remove the accounts on the Accounts page first.
5. Destroy the hub from the root of the solution: `npm run destroy -- -c stackName=<stack>`. The command runs the CDK app, so a checkout without `node_modules` or without `frontend/build` needs `npm run install:all` and `npm run build` first. If you deployed the spoke demo, it is a second stack, `<stack>-spoke-demo`; destroy both with `npm run destroy -- --all -c stackName=<stack> -c deploySpokeDemo=true -c spokeExternalId=<id>`.

What remains after the destroy (the README, section Clean up, has the same list):

| Remains | Why | To remove it | Cost |
|---|---|---|---|
| The audit table | retained on purpose, whatever `RetainAuditData` says; point-in-time recovery is on, and deletion protection is on with the default `RetainAuditData=Yes` | if deletion protection is on, switch it off with `aws dynamodb update-table --table-name <table> --no-deletion-protection-enabled`, then `aws dynamodb delete-table --table-name <table>` | storage only |
| The audit archive bucket | locked objects cannot be deleted before their retention date | empty and delete it after `AuditRetentionDays` (at once only in `GOVERNANCE` mode with the bypass permission) | storage only |
| The key of the archive | customer managed key of the bucket | read its id before you delete the bucket (`aws s3api get-bucket-encryption --bucket <bucket> --query "ServerSideEncryptionConfiguration.Rules[0].ApplyServerSideEncryptionByDefault.KMSMasterKeyID" --output text`), then `aws kms schedule-key-deletion --key-id <key> --pending-window-in-days 7` once the bucket is gone | about 1 USD a month until it is deleted |
| SecureString parameters under `/multi-account-quota-agent/<stack>/accounts/` | the application created them for the external ids | remove the accounts on the Accounts page before the destroy (accounts imported from an organization go with it when you choose **Remove its accounts**), or `aws ssm delete-parameters --names ...` afterwards | standard parameters are free |
| The role that API Gateway uses to write logs, and the account setting that names it | CDK keeps the role when the stack is deleted, and deleting the stack does not reset the setting. The setting belongs to the account and the Region, not to one API, so afterwards it still names this role and the REST APIs of the Region that log through it keep using it | Leave it unless you are sure that no other API of the Region needs it (`aws apigateway get-account --region <region> --query cloudwatchRoleArn` names the role in use). To remove it, point the setting at another role first (`aws apigateway update-account --region <region> --patch-operations op=replace,path=/cloudwatchRoleArn,value=<role ARN>`), then detach its managed policy and delete the role (`aws iam detach-role-policy`, `aws iam delete-role`) | none |
| Resources of a deployment that failed and rolled back | CloudFormation keeps the retained resources that it had already created, and the next attempt creates new ones, so the first set belongs to no stack (for example an audit table, an archive bucket and a logging role) | remove them as in the rows above, after you check that they are empty | storage only |
| Log groups of the CDK helper functions | the functions that CDK adds for the console upload and for the removal of buckets write log groups that remain after the destroy | `aws logs delete-log-group --log-group-name <name>` for the groups whose names start with `/aws/lambda/<stack>-Custom` | none |
| Trusted access for CloudFormation StackSets and its service-linked role | `activate-organizations-access` (section 1) switched trusted access on for the whole organization and created a service-linked role in the management account | no step of this clean-up reverses them: `aws cloudformation deactivate-organizations-access` is refused while an account is registered as a delegated administrator for StackSets, and the service-linked role stays after a deactivation | none |
| The CDK bootstrap stack (`CDKToolkit` unless you named it otherwise) and the assets that this stack uploaded to its bucket | shared by every CDK app of the account and Region | leave them unless nothing else uses them | storage only |

The state table is deleted with the stack, and with it your workloads.

## 11. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `cdk deploy` fails on `frontend/build` | the console is not built | Run `npm run install:all` and `npm run build` from the root of the solution. |
| Deploy fails on the Lambda concurrency | the account limit is below 111 | Deploy with `AgentReservedConcurrency=0`. |
| Chat says the model is not available | access, profile or id problem | Read the reason: [MODELS.md](MODELS.md), Troubleshooting. |
| Organization registration returns HTTP 409 `organizations_disabled` | `AllowedOrganizationIds` is empty | Update the stack with the organization id (section 4; with the demo context of section 5 if you deployed the demo). |
| Accounts stay `pending_role` | the StackSet is still running, or the external id differs | Check `aws cloudformation list-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke --query "length(Summaries[?Status=='CURRENT'])"`, then choose **Sync**. |
| The onboarding stack fails with "You must enable organizations access to operate a service managed stack set" | StackSets trusted access is `DISABLED` in CloudFormation, even if AWS Organizations lists the principal | Run `aws cloudformation activate-organizations-access` in the management account (section 1), delete the stack that rolled back, then deploy again. |
| The spoke demo or a spoke stack fails because `MultiAccountQuotaAgentSpokeRole` exists | the role name is global to the account | Deploy the demo in an account that holds no other Multi-Account Quota Agent stack ([MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)). |
| The StackSet operation partly failed and the onboarding stack rolled back | more than 10 percent of the member accounts rejected the role: a service control policy (SCP) that denies `iam:CreateRole`, or a role named `MultiAccountQuotaAgentSpokeRole` that exists already | `aws cloudformation list-stack-set-operation-results --stack-set-name MultiAccountQuotaAgent-Spoke --operation-id <id>`; fix the cause, or deploy with `CreateSpokeStackSet=false` and roll the role out with your own pipeline. Delete the stack that rolled back first (it is left in the state `ROLLBACK_COMPLETE`), then deploy again. |
| A workload dashboard shows "No scan yet" | no scan has run since you created it | Choose **Scan now** or wait for the schedule. |
| Quotas are inspected but not measured | they publish no usage metric and no plug-in covers them | The dashboard shows "No usage data"; see [SERVICES.md](SERVICES.md). |
| A scan is partial | the fleet is larger than one run covers | Narrow the workloads or accept rotation ([WORKLOADS.md](WORKLOADS.md)). |
