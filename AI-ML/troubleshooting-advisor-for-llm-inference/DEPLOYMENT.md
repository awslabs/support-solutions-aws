# Troubleshooting Advisor for LLM Inference: Deployment Guide

> **Disclaimer:** Before using this solution, you should consider conducting your own independent assessment to ensure that your use would comply with your own specific security and quality control practices and standards, as well as the laws, rules, and regulations that govern you and your content. All findings and recommendations this solution produces are advisory and must be independently verified.

This guide covers deploying the hub and spokes, workloads and tags, several accounts and Regions, registering who receives reports, running the MCP server locally, hosting it on Amazon Bedrock AgentCore Runtime, and watching metrics that are not Amazon Bedrock's own. For what the solution does, see the [README](README.md).

## Prerequisites

* AWS credentials that can create IAM roles, Lambda functions, DynamoDB tables, S3 buckets, SQS queues, EventBridge rules, CloudWatch alarms and dashboards, SES identities, and SSM parameters.
* Python 3.10+, [`uv`](https://docs.astral.sh/uv/getting-started/installation/), and Node.js (the CDK CLI runs through `npx aws-cdk@2`).
* A CDK-bootstrapped environment in the target Region: `npx aws-cdk@2 bootstrap aws://<ACCOUNT_ID>/<REGION>`. Use the same Region for bootstrap and deploy.
* Amazon Bedrock model access for the models you monitor, and for `llm_model_id` if you use `ask_tal`.

## How it fits together

The advisor has two parts, and you can deploy either or both with `-c deploy=...`:

| `deploy` | What you get | Use it when |
|---|---|---|
| `both` (default) | Hub and spoke in this account and Region | One account, getting started |
| `hub` | Incident handler, storage, email, dashboards, the event bus | The central account of a multi-account setup |
| `spoke` | Workload discovery, alarms, forwarding to the hub, a read-only role | Every other account and Region that has workloads |

* The **spoke** lives next to the workloads. It finds them, creates their CloudWatch alarms, and sends alarm changes to the hub.
* The **hub** receives events from every spoke, diagnoses (reading the spoke's metrics through a read-only role), stores incidents, and sends the emails.

The hub is the account you deploy `hub` or `both` into. If you do not say otherwise, that is the account and Region your CDK credentials point at.

## Deployment settings

Settings are passed as CDK context (`-c key=value`). The Makefile forwards `PREFIX`, `MODEL_IDS`, `EMAILS`, `HUB_BUS_ARN` and anything in `EXTRA`.

| Setting | Required | Default | Meaning |
|---|---|---|---|
| `deploy` | no | `both` | `hub`, `spoke` or `both`, see above |
| `notification_emails` | hub or both | | Comma-separated recipients of incident and recovery emails |
| `hub_bus_arn` | spoke only | | Where a spoke reports: the `HubBusArn` output of the hub |
| `auto_discover` | no | `true` | Watch every model that has traffic. `false` = only tagged inference profiles and `model_ids` (see [Workloads, tags and auto discovery](#workloads-tags-and-auto-discovery)) |
| `model_ids` | no | none | Model or inference profile ids that are always watched, exactly as they appear in the `ModelId` dimension of CloudWatch |
| `discovery_minutes` | no | `15` | How often a spoke re-checks for new, changed or removed workloads |
| `spoke_accounts` | no | none | Hub: comma-separated 12-digit account ids allowed to send events to the hub |
| `org_id` | no | none | Hub: allow every account of this AWS Organization (`o-...`) instead of listing accounts |
| `reader_trusted_roles` | no | none | Spoke: extra role ARNs (for example an operator role) allowed to assume the read-only role |
| `prefix` | no | `tal-advisor` | Names the stacks and every resource. Use the same prefix for the hub and all its spokes, and a different prefix for a separate deployment |
| `sender_email` | no | first recipient | The SES "from" address |
| `create_ses_identities` | no | `true` | Create SES identities for the sender and recipients. Set `false` if they already exist |
| `guardrails` | no | none | Comma-separated `<model_id>\|<guardrail_arn>\|<version>`. Adds a guardrail block-rate alarm and enables the guardrail diagnosis |
| `throttle_threshold` | no | `5` | Throttled calls per minute that trigger the throttle alarm (2 of 3 minutes) |
| `server_error_threshold` | no | `3` | 5xx per minute that trigger the server-error alarm |
| `latency_alarm` | no | `true` | Latency anomaly-band alarm (billed higher than a standard alarm). Workloads tagged `dev` never get it |
| `guardrail_block_pct` | no | `25` | Block rate (%) that triggers the guardrail alarm (needs at least 10 checks) |
| `llm_model_id` | no | `global.anthropic.claude-sonnet-4-6` | Model used by `ask_tal` |
| `retention_days` | no | `90` | How long reports and incident records are kept |
| `tags` | no | none | Comma-separated `key=value` tags applied to every resource |
| `deploy_hosted_mcp` | no | `false` | Also deploy the hosted MCP server (hub only, see below) |
| `create_default_alarms`, `create_dashboards`, `adapter_json` | no | `true`, `true`, none | For [your own metrics](#watching-your-own-metrics). With `create_default_alarms=false` no discovery runs |
| `standalone` | no | `false` | Spoke packaged for accounts without CDK, see [Install a spoke without CDK](#install-a-spoke-without-cdk) |

## Deploy

```bash
# one account: hub and spoke together (the default). Nothing else to list: every model with traffic is watched.
make deploy EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX>

# or separately
make deploy-hub   EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX> EXTRA="-c spoke_accounts=<ACCOUNT_ID>,<ACCOUNT_ID>"   # or -c org_id=<ORG_ID>
make deploy-spoke PREFIX=<PREFIX> HUB_BUS_ARN=<HUB_BUS_ARN>                                                  # in each other account/Region
```

`make deploy` creates the virtual environment, then runs `cdk deploy`. To preview first, run `make synth ...` or `npx aws-cdk@2 diff <PREFIX> -c ...`. The hub stack is `<PREFIX>` and the spoke stack is `<PREFIX>-spoke`. The hub outputs `HubBusArn`, `HubAccountId` and the two dashboard URLs.

A spoke starts working as soon as its stack finishes: the deployment runs the reconciler once, so the alarms exist when the stack is done. After that it re-checks every `discovery_minutes`.

## Email and the SES sandbox

New SES accounts are in the **sandbox**: they can only send to, and from, verified addresses. With `create_ses_identities=true` the stack requests verification for the sender and every recipient, and SES emails each address a link that must be clicked once. Until it is, sends fail, and the failure is recorded (see the "Email delivery" table on the investigation dashboard) without losing the incident.

To send to unverified recipients, [request SES production access](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html).

### Register or change recipients

The deploy seeds the recipient list once. After that, use the CLI (an operator action; it is intentionally not an MCP tool):

```bash
export TAL_PREFIX=<PREFIX> AWS_REGION=<REGION>
.venv/bin/tal-advisor recipients list
.venv/bin/tal-advisor recipients add <EMAIL>        # also creates the SES identity and triggers verification
.venv/bin/tal-advisor recipients remove <EMAIL>
```

Re-running `cdk deploy` does not reset the list.

## Verify the deployment

```bash
.venv/bin/tal-advisor test-email          # sends a sample incident email to every recipient
```

To exercise the real path (alarm, EventBridge, handler, email, recovery) without waiting for a failure, force an alarm state. The diagnosis will honestly say the latest window looks normal, because it is:

```bash
aws cloudwatch set-alarm-state --alarm-name <PREFIX>-<MODEL_SLUG>-throttles --state-value ALARM --state-reason "test"
# wait about 30 seconds, check your inbox, then clear it to get the recovery email:
aws cloudwatch set-alarm-state --alarm-name <PREFIX>-<MODEL_SLUG>-throttles --state-value OK --state-reason "test"
```

The model slug is the model id with non-alphanumeric characters replaced by `-`, in lower case. List alarms with `aws cloudwatch describe-alarms --alarm-name-prefix <PREFIX>-`.

## Workloads, tags and auto discovery

A **workload** is the thing you see in the fleet view and get paged for. Each spoke builds its list of workloads from three sources, in this order of precedence:

1. **Auto discovery (default).** Every `ModelId` that has Amazon Bedrock metrics in this account and Region becomes a workload named after the model. Nothing to configure, and a model that starts receiving traffic tomorrow is picked up at the next check. A model that stays silent for about two weeks drops off the list (CloudWatch stops listing it), and its alarms are removed.
2. **Tagged application inference profiles.** Put these tags on a [Bedrock application inference profile](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-create.html) to give it a name, an owner and a tier:

   | Tag | Value | Effect |
   |---|---|---|
   | `tal:workload` | any name | The workload's name. Profiles with the same name form one workload with one overall state |
   | `tal:owner` | any text | Shown in the fleet view, in incidents and in `list_workloads`, and usable as a filter |
   | `tal:tier` | `prod` (default) or `dev` | `dev` gets the throttle and server-error alarms only (no latency anomaly alarm) |
   | `tal:watch` | `false` or `true` | `false` opts the profile out of monitoring. `true` opts it in when auto discovery is off |

   CloudWatch reports an application inference profile under its **profile id** (the last part of its ARN) in the `ModelId` dimension, which is how a profile is told apart from the model behind it. A tagged profile that has no traffic yet is watched from the start.
3. **`model_ids`.** Models you always want watched, even before they have traffic.

To watch **only** what you tag (and `model_ids`), deploy the spoke with `-c auto_discover=false`. Untagged models are then ignored.

For each workload the spoke creates, named `<prefix>-<model-slug>-...`:

* alarms for throttles, server errors, and (unless the tier is `dev`) latency against a learned band, plus a guardrail block-rate alarm for guardrails you listed;
* one **composite alarm** `<prefix>-wl-<workload>` that is in `ALARM` when any of the workload's alarms is. It never opens an incident by itself; it gives the fleet view one state per workload.

The spoke only changes alarms it created itself (their description carries `"managed": "spoke"`). Alarms you create by hand, even with the advisor marker, are left alone, and a name that is already taken by one of them is skipped and reported in the spoke's notes.

To see what a spoke would change without changing anything: `aws lambda invoke --function-name <PREFIX>-reconciler --payload '{"dry_run": true}' --cli-binary-format raw-in-base64-out out.json`.

### Find the model IDs

To list what is currently being seen in a Region (this is what auto discovery uses):

```bash
aws cloudwatch list-metrics --namespace AWS/Bedrock --metric-name Invocations \
  --dimensions Name=ModelId --region <REGION> \
  --query 'Metrics[].Dimensions[?Name==`ModelId`].Value' --output text | tr '\t' '\n' | sort -u
```

### Shared models

Throttling and capacity limits apply to a model for the whole account and Region, so two workloads on one model see the same throttling.

* The **model's alarms** show the shared health ("this model is throttling").
* Give each workload its **own application inference profile** (and tag it) and its metrics are separate: you can tell which workload is calling and how much. Calls through a profile are counted under the profile's id, not the model's.
* If you cannot change how a workload calls the model, you cannot separate it with CloudWatch metrics alone. The incident names the model, and you check the workloads that use it in the fleet view (`list_workloads`) and in their own logs.
* Quota matching works on model names. For application inference profiles the report may say "quotas could not be matched" and fall back to traffic shape with lower confidence.

## Several accounts and Regions

1. Deploy the **hub** once, in the central account and Region, and tell it which accounts may report:

   ```bash
   make deploy-hub EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX> EXTRA="-c org_id=<ORG_ID>"                 # every account of the organization
   make deploy-hub EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX> EXTRA="-c spoke_accounts=<ID_1>,<ID_2>"    # or specific accounts
   ```

   Note the `HubBusArn` output. A spoke in the hub's own account needs no entry (and a spoke in another Region of the hub's account does not either).
2. Deploy a **spoke** in each account and Region that has workloads, with the same `PREFIX`:

   ```bash
   # from a shell with credentials for the target account and Region
   make deploy-spoke PREFIX=<PREFIX> HUB_BUS_ARN=<HUB_BUS_ARN>
   ```

   For accounts where you cannot run the CDK, use the [package](#install-a-spoke-without-cdk).
3. Check that the spoke reported in:

   ```bash
   export TAL_PREFIX=<PREFIX> AWS_REGION=<HUB_REGION>
   .venv/bin/tal-advisor workloads
   ```

   Each account and Region appears with its workloads and when it last reported. A spoke that has been silent for over an hour is marked stale.

**How the hub reads other accounts.** A spoke creates the role `<PREFIX>-reader-<REGION>`. It can only read CloudWatch metrics and list Service Quotas, only in its own Region, and only the hub's incident handler (`<PREFIX>-handler-role`) and hosted MCP role (`<PREFIX>-mcp-role`) in the hub account may assume it. To let an operator role run `diagnose_now` against a remote workload, list it with `-c reader_trusted_roles=<ROLE_ARN>` when deploying the spoke.

**Organizations.** With `org_id`, any account in your AWS Organization may send events to the hub bus. To roll spokes out to many accounts, create the package below and distribute it with your usual tooling (for example CloudFormation StackSets with the same template and the code bucket made readable to the organization). The StackSets rollout itself is not covered by this solution's tests.

### Install a spoke without CDK

For an account that has no CDK, or is outside your Organization, build a package once and hand it to that account's administrator. They need only the AWS CLI.

```bash
# where the hub's CDK is (needs Node.js): writes dist/spoke/{template.json, code.zip, install.sh, INSTALL.md}
make spoke-package PREFIX=<PREFIX> HUB_BUS_ARN=<HUB_BUS_ARN>
# options that should be baked in: EXTRA="-c auto_discover=false -c model_ids=<MODEL_ID> -c throttle_threshold=10"
```

Send the `dist/spoke` folder to the target account's administrator, who runs, once per Region that has workloads:

```bash
./install.sh --region <REGION> [--profile <PROFILE>] [--tag KEY=VALUE]...
./install.sh --region <REGION> --uninstall        # removes the stack and the alarms it created
```

`install.sh` creates a private, encrypted S3 bucket for the code (or use `--bucket`), uploads `code.zip`, and deploys `template.json` as the stack `<PREFIX>-spoke`. The template has no CDK assets and does not depend on CDK bootstrapping, and the same package installs into any account and Region. Then add that account to the hub (`spoke_accounts=...` and redeploy the hub). To update a spoke, build a new package and run `install.sh` again; the code and settings are replaced and the reconciler runs once.

The package contains the settings you chose at build time (prefix, hub, thresholds, discovery), so rebuild it to change them.

### Upgrading from a single-stack deployment

Earlier versions created the alarms in the main stack and watched only `model_ids`. After upgrading, the hub stack no longer owns alarms; the spoke stack (`<PREFIX>-spoke`) creates them within a minute of its deployment. The hub's alarm rule on the default bus is kept only for `deploy=hub`; with a spoke, alarms reach the hub through the spoke's forwarding rule. Auto discovery is now on by default; pass `-c auto_discover=false` to keep watching only `model_ids`.

## Command line

`tal-advisor` is the operator CLI (`.venv/bin/tal-advisor`, or `uv run tal-advisor`). Set `TAL_PREFIX` and `AWS_REGION` (the hub's Region), or pass `--prefix` and `--region`. It reads the hub, so run it with credentials for the hub account.

| Command | What it does |
|---|---|
| `workloads [--owner O] [--account A] [--region R] [--state S] [--name N]` | Every workload in every account and Region with owner, tier and overall state (alarms first), and when each spoke last reported. Use `--prefix` and the global `--region` for the hub; `--region` here filters by workload Region |
| `diagnose [--workload NAME] [--model ID] [--account A] [--target-region R] [--window MIN] [--format text\|json]` | Fresh diagnosis. For a workload in another account or Region the caller must be allowed to assume that spoke's reader role (see [Several accounts and Regions](#several-accounts-and-regions)) |
| `incidents [--limit N]`, `report <INCIDENT_ID> [--stage open\|update\|recovery] [--format text\|html\|json]` | Recent incidents and their stored reports |
| `recipients list\|add\|remove` | Who receives reports (an operator action, deliberately not an MCP tool) |
| `test-email` | Send a sample incident email to every recipient |

## Local MCP server

The server runs from this folder; nothing is published to a package index. Add it to your client:

```json
{
  "mcpServers": {
    "tal-advisor": {
      "command": "uv",
      "args": ["run", "--directory", "<PATH_TO_THIS_FOLDER>", "tal-advisor-mcp"],
      "env": { "TAL_PREFIX": "<PREFIX>", "AWS_REGION": "<REGION>", "FASTMCP_LOG_LEVEL": "ERROR" }
    }
  }
}
```

It uses your local AWS credentials (set `AWS_PROFILE` in `env` to choose a profile). Those credentials need read access to the stack's DynamoDB table and S3 bucket, `ssm:GetParameter` on `/<PREFIX>/*`, CloudWatch read, `servicequotas:ListServiceQuotas`, and `bedrock:InvokeModel` on the `ask_tal` model. To diagnose workloads in other accounts and Regions (`diagnose_now` with `workload`, `account` or `region`), your credentials must also be allowed to assume the spokes' reader roles, which by default trust only the hub's handler and hosted MCP roles; list your role with `-c reader_trusted_roles=<ROLE_ARN>` on the spoke. Without that, the tool answers with a clear message and everything else keeps working. To check it without an IDE: `TAL_PREFIX=<PREFIX> python scripts/mcp_smoke.py --ask "what is the current status?"`.

Set `TAL_DISABLE_LLM=1` in `env` to disable `ask_tal` entirely.

## Hosted MCP server (optional)

This deploys the same server on [Amazon Bedrock AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html) so a team can share it. It uses **direct code deployment**, so no Docker is needed; `uv` builds an arm64 bundle at deploy time (the bundle is never committed).

```bash
make deploy-with-hosted-mcp EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX>
```

Choose a Region that [supports AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html). The stack outputs `RuntimeArn` and also stores it in the SSM parameter `/<PREFIX>/mcp/runtime_arn`.

The hosted runtime runs as `<PREFIX>-mcp-role`, which every spoke trusts to read its metrics, so the hosted server can diagnose workloads in any connected account and Region without extra setup.

**Authentication** is IAM (SigV4): callers need `bedrock-agentcore:InvokeAgentRuntime` on the runtime. **Network mode** is `PUBLIC` (internet-reachable, authentication-gated). All callers share the runtime's execution role; deploy a separate stack per team that needs different access.

**Check it from a terminal:**

```bash
python scripts/invoke_hosted.py --arn <RUNTIME_ARN> --tool get_status
```

**Connect an IDE.** IDEs do not sign SigV4 requests, so use [`mcp-proxy-for-aws-cli`](https://github.com/aws/mcp-proxy-for-aws), which signs with your local credentials. URL-encode the runtime ARN (`:` becomes `%3A`, `/` becomes `%2F`):

```json
{
  "mcpServers": {
    "tal-advisor-hosted": {
      "command": "uvx",
      "args": ["mcp-proxy-for-aws-cli@latest",
               "https://bedrock-agentcore.<REGION>.amazonaws.com/runtimes/<URL_ENCODED_RUNTIME_ARN>/invocations?qualifier=DEFAULT",
               "--service", "bedrock-agentcore", "--region", "<REGION>"]
    }
  }
}
```

## Connect to the deployed server: step by step

There are two ways to connect: this **hosted** server (shared, reached over the internet with AWS sign-in) or the [local stdio server](#connect-to-the-local-server-stdio-step-by-step) (runs on your machine). Pick one.

This section is for people who did not deploy the solution and just want to use it from their IDE or assistant. It connects to the **hosted MCP server** (see [Hosted MCP server](#hosted-mcp-server-optional)). Plan on about 10 minutes.

**Before you start, ask the person who deployed the stack for:**

* the **Runtime ARN** (it looks like `arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:runtime/<NAME>`),
* the **Region** it runs in,
* confirmation that your AWS identity is allowed to call `bedrock-agentcore:InvokeAgentRuntime` on that runtime.

### Step 1. Install the tools

1. Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/) (it also provides `uvx`).
2. Install the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
3. Check both work:

   ```bash
   uv --version
   aws --version
   ```

### Step 2. Sign in to AWS

Sign in the way your organization normally does (for example `aws configure sso` followed by `aws sso login --profile <PROFILE>`). Then confirm you are signed in to the right account:

```bash
aws sts get-caller-identity --profile <PROFILE>
```

The account ID in the output must be the account where the server is deployed (or one that has been granted access).

### Step 3. Test the connection from a terminal

Run this from the solution folder before touching your IDE. If it works, the server and your permissions are fine:

```bash
AWS_PROFILE=<PROFILE> python scripts/invoke_hosted.py --arn <RUNTIME_ARN> --tool get_status
```

You should get a JSON status back. If you get an error, go to [Troubleshooting the connection](#troubleshooting-the-connection) below.

### Step 4. Build the server URL

Take the Runtime ARN and replace `:` with `%3A` and `/` with `%2F`. For example:

```
arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/my_runtime
becomes
arn%3Aaws%3Abedrock-agentcore%3Aus-east-1%3A123456789012%3Aruntime%2Fmy_runtime
```

The full URL is:

```
https://bedrock-agentcore.<REGION>.amazonaws.com/runtimes/<URL_ENCODED_RUNTIME_ARN>/invocations?qualifier=DEFAULT
```

### Step 5. Add the server to your IDE or assistant

Open your client's MCP settings file (for example `.kiro/settings/mcp.json`, `.cursor/mcp.json` or `claude_desktop_config.json`) and add:

```json
{
  "mcpServers": {
    "tal-advisor-hosted": {
      "command": "uvx",
      "args": ["mcp-proxy-for-aws-cli@latest",
               "<THE_URL_FROM_STEP_4>",
               "--service", "bedrock-agentcore", "--region", "<REGION>"],
      "env": { "AWS_PROFILE": "<PROFILE>" }
    }
  }
}
```

Your IDE cannot sign AWS requests itself. The `mcp-proxy-for-aws-cli` helper signs them with the credentials from Step 2, which is why you must be signed in.

### Step 6. Restart the client and check

1. Restart the IDE or reload its MCP servers.
2. Open the MCP server list. `tal-advisor-hosted` should show as connected, with tools such as `get_status`.
3. Ask: *"What is the current status of the advisor?"*

### Troubleshooting the connection

| Symptom | Likely cause and fix |
|---|---|
| `ExpiredToken` or `Unable to locate credentials` | Your sign-in expired. Repeat Step 2. |
| `AccessDeniedException` | Your identity lacks `bedrock-agentcore:InvokeAgentRuntime` on the runtime. Ask the deployer to grant it. |
| `ResourceNotFound` or `404` | The ARN or URL is wrong. Recheck the Region and the encoding in Step 4. |
| Server shows as failed in the IDE | Run the Step 3 command in a terminal to see the real error. Make sure `uvx` is on the IDE's PATH. |
| Works in terminal, not in IDE | Set `AWS_PROFILE` in the `env` block (Step 5), then restart the IDE. |

## Connect to the local server (stdio): step by step

Use this instead of the hosted server when the solution folder is on your own machine and you do not need a shared endpoint. The MCP server runs as a process started by your IDE, with your own AWS credentials. Plan on about 10 minutes.

**Before you start, ask the person who deployed the stack for:** the **prefix** (`PREFIX`) and the **Region** of the deployment.

### Step 1. Get the code and install the tools

1. Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
2. Clone this repository and note the full path of the solution folder (run `pwd` inside it). This is `<PATH_TO_THIS_FOLDER>`.
3. Check the tools work:

   ```bash
   uv --version
   aws --version
   ```

### Step 2. Sign in to AWS

Sign in the way your organization normally does (for example `aws configure sso`, then `aws sso login --profile <PROFILE>`). Confirm you are in the account where the stack is deployed:

```bash
aws sts get-caller-identity --profile <PROFILE>
```

Your identity needs read access to the stack's resources: the DynamoDB table and S3 bucket, `ssm:GetParameter` on `/<PREFIX>/*`, CloudWatch read, `servicequotas:ListServiceQuotas`, and `bedrock:InvokeModel` on the model used by `ask_tal`. If anything is denied later, ask the deployer to grant it.

### Step 3. Test from a terminal

From the solution folder:

```bash
AWS_PROFILE=<PROFILE> TAL_PREFIX=<PREFIX> AWS_REGION=<REGION> \
  python scripts/mcp_smoke.py --ask "what is the current status?"
```

The first run downloads dependencies, so it can take a minute. A readable status answer means the server and your permissions work.

### Step 4. Add the server to your IDE or assistant

Open your client's MCP settings file (for example `.kiro/settings/mcp.json`, `.cursor/mcp.json` or `claude_desktop_config.json`) and add:

```json
{
  "mcpServers": {
    "tal-advisor": {
      "command": "uv",
      "args": ["run", "--directory", "<PATH_TO_THIS_FOLDER>", "tal-advisor-mcp"],
      "env": {
        "TAL_PREFIX": "<PREFIX>",
        "AWS_REGION": "<REGION>",
        "AWS_PROFILE": "<PROFILE>",
        "FASTMCP_LOG_LEVEL": "ERROR"
      }
    }
  }
}
```

Use the full absolute path for `<PATH_TO_THIS_FOLDER>`. Add `"TAL_DISABLE_LLM": "1"` to `env` if you want to turn off the `ask_tal` tool.

### Step 5. Restart the client and check

1. Restart the IDE or reload its MCP servers.
2. `tal-advisor` should show as connected, with tools such as `get_status` and `list_incidents`.
3. Ask: *"What is the current status of the advisor?"*

### Troubleshooting the local connection

| Symptom | Likely cause and fix |
|---|---|
| `ExpiredToken` or `Unable to locate credentials` | Your sign-in expired. Repeat Step 2. |
| `AccessDenied` on DynamoDB, S3 or SSM | Your identity lacks read access. Ask the deployer for the permissions in Step 2. |
| `ParameterNotFound` for `/<PREFIX>/config` | Wrong `TAL_PREFIX` or `AWS_REGION`. Both must match the deployment. |
| Server shows as failed in the IDE | Run the Step 3 command to see the real error. Make sure `uv` is on the IDE's PATH and the folder path is absolute. |
| Works in terminal, not in IDE | Set `AWS_PROFILE` in the `env` block, then restart the IDE. |

## Watching your own metrics

By default the solution reads Amazon Bedrock's `AWS/Bedrock` metrics. If your application publishes its own metrics (for example through the CloudWatch embedded metric format), describe them instead and bring your own alarms:

1. Deploy with `-c create_default_alarms=false` (and optionally `-c create_dashboards=false`) and an adapter description:

```bash
EXTRA='-c create_default_alarms=false -c adapter_json={"type":"namespace","namespace":"MyApp/Inference","dimensions":{"Workload":"chat"},"mapping":{"requests":["Requests","Sum"],"throttles":["Throttles","Sum"],"p95":["Latency","p95"],"server_errors":["Errors","Sum",{"ErrorKind":"capacity_503"}]}}'
```

Keys you can map: `requests`, `throttles`, `client_errors`, `server_errors`, `input_tokens`, `output_tokens`, `p50`, `p95`, `ttft_p95`, `tpm_usage`, `guardrail_checks`, `guardrail_blocks`, `cold_starts`, and optionally `throttles_rpm` / `throttles_tpm` (throttles your application can attribute to the request-rate or token-rate limit, for example from the "Too many requests" and "Too many tokens" messages in the throttling exception; when provided they make that call decisive). If your `requests` metric already counts throttled calls, set `"requests_include_throttles": true` in the adapter description (the advisor counts throttled calls separately, as Amazon Bedrock does). Anything you do not map is treated as "not provided". If your metric source has known limits, declare them so the request-rate vs token-rate call uses them instead of Service Quotas: add `"quotas": {"rpm": <REQUESTS_PER_MINUTE>, "tpm": <TOKENS_PER_MINUTE>}` to the adapter description.

2. Create CloudWatch alarms yourself. Name each `<PREFIX>-<anything>` and set its description to JSON with the marker, naming what it watches:

```json
{"tal": 1, "model_id": "<SUBJECT_NAME>", "kind": "<LABEL>"}
```

The alarm's `ALARM` and `OK` transitions then open and close incidents exactly like the built-in ones. `<SUBJECT_NAME>` is whatever you want to appear as the watched subject.

## Keeping dependencies up to date

The deployed Lambda functions have no third-party dependencies: they use only the AWS SDK that the Lambda runtime provides. The MCP server and the CLI depend on `boto3` and the `mcp` Python SDK, and the CDK app and tests use `aws-cdk-lib`, `constructs`, `pytest` and `moto`. Every resolved version is pinned in `uv.lock`.

* `make audit` checks every pinned dependency for known vulnerabilities and fails on any finding. `make security` runs it as well.
* To update, run `uv lock --upgrade` (or `uv lock --upgrade-package <NAME>`), then `make test` and `make security`, and commit the new `uv.lock` on its own.
* This repository does not update dependencies for you. Refresh them on a schedule that suits you: run `uv lock --upgrade`, then `make test` and `make audit`.

## Tuning

* Too noisy: raise `throttle_threshold` / `server_error_threshold`, or set `latency_alarm=false`.
* Too quiet: lower them. Alarms use 2-of-3 one-minute datapoints, so a brief blip does not page you.
* Detection thresholds used by the classifier live in `Thresholds` in `src/tal_advisor/classifier.py` (share of throttled calls, quota utilisation, latency factor, guardrail block rate).
* Alarm storms: cap how many incident handlers run at once with `-c handler_concurrency=<N>` (Lambda reserved concurrency; unreserved by default). Lambda queues the extra alarm events and runs them as capacity frees up. Reserved concurrency comes out of your account's Lambda concurrency, and accounts with a low concurrency limit may reject it, so leave it unset there.

## Clean up

```bash
make destroy EMAILS=<YOUR_EMAIL> PREFIX=<PREFIX>
```

This removes the stacks, including the S3 bucket and its objects, the DynamoDB table, and the SES identities the stack created. It does not remove the CDK bootstrap stack or SES identities you created yourself.

## Troubleshooting

* **`AlreadyExists` for an SES identity during deploy**: the address is already registered. Redeploy with `-c create_ses_identities=false`.
* **Boto3 uses the wrong Region in your shell**: boto3 reads `AWS_DEFAULT_REGION`, not `AWS_REGION`. The CLI and MCP server accept both; other tools may not.
* **Hosted MCP: handshake fails**: confirm the runtime status is `READY` (`aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <RUNTIME_ID>`), the ARN is URL-encoded, and requests are signed for service `bedrock-agentcore`.
* **Hosted MCP stack fails to synth**: build the bundle first with `python scripts/build_mcp_bundle.py` (needs `uv`).
* **`destroy` fails on the access-log bucket**: log delivery wrote new objects after the bucket was emptied. Run the destroy again (or empty the `...reportsaccesslogs...` bucket first).
* **A spoke does not show up in `workloads`**: wait one discovery cycle, then check the spoke's reconciler log (`/aws/lambda/<PREFIX>-reconciler`), and that the hub allows the account (`spoke_accounts` or `org_id`). Events sent by an account the hub does not allow are dropped by EventBridge; look at the `<PREFIX>-forward-alarms` rule's dead-letter queue in the spoke.
* **`workloads` shows a workload as `UNKNOWN`**: its composite alarm has not changed state since the spoke started reporting. It updates on the next state change.
* **`Could not assume the reader role`**: the caller is not one of the roles the spoke trusts, see "How the hub reads other accounts".
* **A spoke's notes say "could not read inference profile tags"**: its role lacks `bedrock:ListInferenceProfiles` or `bedrock:ListTagsForResource`. Auto discovery still works; tag-based names and opt-out do not.
* **Handler errors**: open the "Handler errors" table on the investigation dashboard, or the log group `/aws/lambda/<PREFIX>-handler`.
