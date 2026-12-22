# Troubleshooting Advisor for LLM Inference

> **Disclaimer:** Before using this solution, you should consider conducting your own independent assessment to ensure that your use would comply with your own specific security and quality control practices and standards, as well as the laws, rules, and regulations that govern you and your content.

> **Before you deploy:** review the IAM permissions of the incident handler and the hosted MCP server, the email recipients you register, the authentication and network mode of the hosted MCP endpoint, and the data you allow a language model to read through `ask_tal` before deployment. All findings and recommendations this solution produces are advisory and must be independently verified.

> **Non-production sample:** This solution is sample code for demonstration and learning. It is not intended for production use as provided. Before you rely on it for production workloads, review, test and adapt it to your own security, availability and operational requirements, including the IAM permissions, alarm thresholds and email recipients.

## Overview

The advisor watches the Amazon Bedrock models your generative AI workloads call, in one account or across many accounts and Regions. When something goes wrong it works out **which kind of failure it is**, explains **why the obvious fix will not work**, and emails a report with **suggested actions you can copy and apply yourself**. When the problem clears, it emails a recovery report.

It also exposes the same knowledge to AI assistants and IDEs through a **Model Context Protocol (MCP) server**, so you can ask "what is wrong with my inference right now?" from Kiro, Cursor, VS Code, or your own agent.

There is no web interface. You interact with it through email, CloudWatch dashboards, a CLI, and MCP.

Already using, or planning to use, AWS Ops Agent? Use it with the `opsai-incident-triage` skill. See [Troubleshooting Advisor for LLM Inference and AWS Ops Agent](#troubleshooting-advisor-for-llm-inference-and-aws-ops-agent) for when the advisor helps instead.

## What it monitors

**By default, everything.** Deploy it and every Amazon Bedrock model that receives traffic in the account and Region is watched, including models that start getting traffic later. There is no list to maintain.

* **Workloads.** Tag an [application inference profile](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-create.html) with `tal:workload=<name>` (and optionally `tal:owner`, `tal:tier=prod|dev`) and it becomes a named workload with its own alarms and one overall state. `tal:watch=false` opts a profile out. Deploy with `-c auto_discover=false` to watch only what you tag.
* **Many workloads, one view.** `list_workloads` (MCP) or `tal-advisor workloads` shows every workload in every account and Region with its owner and state, alarms first.
* **Several accounts and Regions.** A small **spoke** in each account and Region creates the alarms and forwards them to one **hub**, which diagnoses, stores incidents and sends the emails. Accounts without CDK install a spoke from a ready-made package with only the AWS CLI. See [DEPLOYMENT.md](DEPLOYMENT.md#several-accounts-and-regions).
* **Shared models.** Throttling and capacity are shared by everything that uses a model. Give each workload its own application inference profile and its calls are measured separately; otherwise the incident names the model and the fleet view shows who uses it. See [Shared models](DEPLOYMENT.md#shared-models).

It reads CloudWatch metrics per model or profile, not per caller, so without separate inference profiles it cannot tell two workloads on one model apart.

## Use case

Several different failures look the same from the outside ("my AI app is failing or slow"), yet each needs a different fix:

| Failure | What you see | Why the tempting fix fails |
|---|---|---|
| Request-rate throttling | 429s while token use is modest | Cutting output tokens does nothing; the limit is requests per minute |
| Token-rate throttling | 429s with large prompts or replies | Retrying spends more tokens against the same budget |
| Capacity or availability errors | 5xx at any volume | A quota increase does not help; the errors are server-side |
| Latency regression | Slow, but no errors | Quotas and retries are irrelevant |
| Guardrail blocking legitimate traffic | Block rate jumps, no errors | The model is healthy; changing it cannot help |
| Cold starts (when a signal is provided) | First call of each session is slow | Nothing fails, so there is nothing to retry |

The full rules, thresholds, confidence levels and incident lifecycle are in [docs/DETECTION.md](docs/DETECTION.md).

**Benefits**

* **Faster, better-aimed response.** The email names the likely cause, shows the evidence against a baseline, and lists what was ruled out.
* **Actionable.** Each report carries ranked options with effort, risk, copy-paste examples, and how to verify the fix worked.
* **Read-only.** It reads metrics and sends email. It never changes your application or your account.
* **Works where you do.** Email for events, CloudWatch for dashboards, MCP for assistants.
* **Transparent and yours.** Open source, rule-based and deployed in your accounts, so you can review, approve and change every part of it. See [Troubleshooting Advisor for LLM Inference and AWS Ops Agent](#troubleshooting-advisor-for-llm-inference-and-aws-ops-agent).

## Troubleshooting Advisor for LLM Inference and AWS Ops Agent

[AWS Ops Agent](https://docs.aws.amazon.com/devopsagent/latest/userguide/production-operations-autonomous-incident-response.html) (formerly AWS DevOps Agent) is a managed agent that investigates incidents across your environment, correlates telemetry and recommends mitigations. **If you use Ops Agent, or plan to, use it with the [Incident Triage for AI Workloads](https://github.com/aws/tools-for-devops-agent/tree/main/skills/opsai-incident-triage) skill (`opsai-incident-triage`) from [Tools for AWS Ops Agent](https://aws.github.io/tools-for-devops-agent/).** That skill triages the same Amazon Bedrock symptoms (throttling, server errors, latency, guardrail interventions) inside an investigation. It is the recommended path for Ops Agent users.

The advisor is a bridge for teams that are not on Ops Agent yet, for example while their organization evaluates or rolls it out. It is narrower: an open-source sample for one problem, telling look-alike Amazon Bedrock inference failures apart, that you deploy and run without an agent. Choose it when one of these matters to you:

| If you need | The advisor gives you |
|---|---|
| Everything to run in your own accounts | You deploy it with AWS CDK in your accounts and it runs there. It reads only CloudWatch metrics and Service Quotas. Nothing leaves your accounts except the emails you configure and, if you use `ask_tal`, a request to the Bedrock model you choose. |
| Approval from a security team that reviews every new connection | A short, fixed list of read-only IAM permissions (see [Security considerations](#security-considerations)) and source code you can read before you deploy. |
| A diagnosis you can predict and explain | A rule-based classifier with documented thresholds and confidence levels ([docs/DETECTION.md](docs/DETECTION.md)). The same metrics give the same result. No language model is needed; `ask_tal` is optional and can be turned off. |
| To change how it works | Tune thresholds, add failure classes or remediation options, watch your own metrics through an adapter, or connect it to your internal tools. |
| The answers inside your own assistants | A read-only MCP server for Kiro, your IDE or your own agents. |
| Something that does not depend on which managed services you use | Only your AWS account and the services listed in [Prerequisites](#prerequisites). |

The two are not exclusive. While you move to Ops Agent, the advisor's email can name the Bedrock-specific cause alongside a wider Ops Agent investigation. When your organization standardizes on Ops Agent, use `opsai-incident-triage` there. The advisor's rules are written down in full in [docs/DETECTION.md](docs/DETECTION.md), so you can compare them with the skill's checks.

## Architecture and how it works

```mermaid
flowchart LR
  APP["Your workloads<br/>(call Amazon Bedrock)"] -->|AWS/Bedrock metrics| CW["Spoke, in every account and Region<br/>discovery + CloudWatch alarms"]
  CW -->|alarm changes, inventory| EB["Hub event bus<br/>(Amazon EventBridge)"]
  EB --> H["Incident handler<br/>(AWS Lambda)"]
  H -->|read metrics and quotas<br/>read-only role| CW
  H --> DB[("Amazon DynamoDB<br/>incidents + fleet")]
  H --> S3[("Amazon S3<br/>HTML / text / JSON reports")]
  H -->|incident + recovery emails| SES["Amazon SES"] --> U["You"]
  IDE["Assistant / IDE"] -->|MCP: stdio or SigV4| MCP["MCP server<br/>local, or on Amazon Bedrock AgentCore Runtime"]
  MCP --> DB
  MCP --> S3
  MCP -->|diagnose_now| CW
  MCP -->|ask_tal| BR["Amazon Bedrock<br/>(your chosen model)"]
```

1. In each account and Region, a **spoke** discovers the workloads and keeps CloudWatch alarms for them (throttles, server errors, a latency anomaly band, optionally guardrail block rate) plus one composite alarm per workload. Alarm changes are forwarded to the **hub** through EventBridge.
2. The hub's handler fetches the last 5 minutes and a 3-hour baseline, looks up your per-minute quotas, and runs a rule-based classifier. Every conclusion carries its evidence, what was ruled out, and a confidence.
3. It opens one incident per model, account and Region (repeat alarms do not spam you), stores the report, and emails it. If the diagnosis changes, you get an update. When the last alarm clears, you get a recovery email with the duration.
4. Everything is also available through MCP and the CLI.

More detail: [architecture.md](architecture.md). Sample output: [docs/sample-incident-email.html](docs/sample-incident-email.html), [docs/sample-incident-email.txt](docs/sample-incident-email.txt), [docs/sample-recovery-email.html](docs/sample-recovery-email.html).

## What is in the email

For a workload in another account or Region, the email names the model together with its account and Region. The workload name and owner are stored on the incident and shown by `list_incidents` and `tal-advisor incidents`, not in the email body.

* A headline with the diagnosis and confidence, plus any caveat (for example, "quotas could not be matched").
* **Evidence**: requests per minute, error rate, throttles, server errors, latency, tokens per request, and guardrail block rate, each against the baseline.
* **Ruled out** and **why the obvious fix may not work**.
* **Suggested actions** (advisory): ranked options with effort, risk, steps, copy-paste examples using placeholders, and how to verify.
* Links to the dashboards and the Bedrock quotas page.

## Available MCP tools

| Tool | What it does | Changes anything? |
|---|---|---|
| `get_status` | Monitored models, fleet summary (workloads by state, stale spokes), alarm states, open incidents, dashboard links | No |
| `list_workloads` | Every workload in every account and Region with owner, tier and state; filter by owner, account, Region, state, name | No |
| `list_incidents` | Recent incidents, optionally filtered by status | No |
| `get_incident_report` | Stored report as text, HTML, or JSON | No |
| `get_remediation_plan` | Advisory options for an incident or a diagnosis class | No |
| `diagnose_now` | Fresh diagnosis from live metrics, for a workload (by name) or a model, in this or another account and Region | No |
| `ask_tal` | Plain-language questions, answered by a model that uses the read-only tools above | No (it can call Bedrock; see [Cost](#cost)) |
| `send_report_email` | Re-send a stored report to the already registered recipients | Sends email |

Registering or removing a recipient is **not** an MCP tool. It is an operator action in the CLI, so a tool caller cannot redirect reports to a new address.

## Two ways to run the MCP server

| | Local (IDE, stdio) | Hosted (Amazon Bedrock AgentCore Runtime) |
|---|---|---|
| **How** | Your IDE starts the server as a subprocess | A managed runtime serves it over streamable HTTP at `/mcp` |
| **Credentials** | Your own AWS credentials | An execution role attached to the runtime |
| **Who can use it** | You, on that machine | Any caller allowed to invoke the runtime (IAM SigV4) |
| **Setup** | [Quickstart](#quickstart) | [DEPLOYMENT.md](DEPLOYMENT.md#hosted-mcp-server-optional) |

## Prerequisites

* An AWS account and credentials that can deploy CloudFormation stacks (see [Security](#security-considerations) for what gets created).
* Python 3.10+ and [`uv`](https://docs.astral.sh/uv/getting-started/installation/).
* Node.js (to run the AWS CDK CLI through `npx`) and a [bootstrapped](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping.html) CDK environment in the target Region.
* Model access in Amazon Bedrock for the models you monitor (and for `ask_tal`, the model in `llm_model_id`).
* An email address you can verify in Amazon SES. New SES accounts are in the **sandbox**, which only delivers to verified addresses; see [DEPLOYMENT.md](DEPLOYMENT.md#email-and-the-ses-sandbox).

## IAM permissions

* **To deploy:** a principal that can run the AWS CDK deployment in the target account and Region. In practice that means permission to assume the CDK bootstrap roles (or equivalent rights to create CloudFormation stacks together with the IAM roles, Lambda functions, a DynamoDB table, an S3 bucket, SQS queues, EventBridge rules, CloudWatch alarms and dashboards, SSM parameters and Amazon SES identities the stacks define; [DEPLOYMENT.md](DEPLOYMENT.md#prerequisites) lists them). Use a non-production account first.
* **What the solution runs with:** the spoke reconciler, the incident handler, the reader role and the optional hosted MCP runtime each get their own least-privilege role. [Security considerations](#security-considerations) lists what each role can do, and the policies themselves are in `tal_advisor_cdk/stacks/` (`spoke_stack.py`, `core_stack.py`, `mcp_stack.py`).
* **To use the CLI and the local MCP server:** your own credentials need read access to the stack's DynamoDB table and S3 bucket, `ssm:GetParameter` on `/<PREFIX>/*`, CloudWatch read, `servicequotas:ListServiceQuotas`, and `bedrock:InvokeModel` on the one model you configure for `ask_tal`. See [DEPLOYMENT.md](DEPLOYMENT.md#local-mcp-server) for the exact list.

## Quickstart

```bash
git clone https://github.com/awslabs/support-solutions-aws.git && cd support-solutions-aws/AI-ML/troubleshooting-advisor-for-llm-inference

# 1. Deploy (hub and spoke: handler, storage, dashboards, email, discovery and alarms). Every model with traffic is watched.
make deploy EMAILS=<YOUR_EMAIL>

# 2. Click the SES verification link that arrives at <YOUR_EMAIL>, then send yourself a sample report
TAL_PREFIX=tal-advisor .venv/bin/tal-advisor test-email

# 3. See what is watched, then ask for a diagnosis from the command line
TAL_PREFIX=tal-advisor .venv/bin/tal-advisor workloads
TAL_PREFIX=tal-advisor .venv/bin/tal-advisor diagnose --workload <NAME>
```

Add the MCP server to your IDE (Kiro shown; other clients use the same command and arguments). Replace the placeholders:

```json
{
  "mcpServers": {
    "tal-advisor": {
      "command": "uv",
      "args": ["run", "--directory", "<PATH_TO_THIS_FOLDER>", "tal-advisor-mcp"],
      "env": { "TAL_PREFIX": "tal-advisor", "AWS_REGION": "<REGION>", "FASTMCP_LOG_LEVEL": "ERROR" },
      "autoApprove": ["get_status", "list_workloads", "list_incidents", "get_incident_report", "get_remediation_plan", "diagnose_now"]
    }
  }
}
```

Verify with `/tools` in Kiro CLI, or run `TAL_PREFIX=tal-advisor python scripts/mcp_smoke.py`.

Full options (tags, several accounts and Regions, guardrails, thresholds, the hosted server, custom metric namespaces) are in [DEPLOYMENT.md](DEPLOYMENT.md).

## Dashboards

Two CloudWatch dashboards are created in the hub, named `<prefix>-overview` and `<prefix>-investigation`. They use search expressions, so every model with traffic in the hub's account and Region appears without redeploying. Other accounts and Regions: use `list_workloads` or `tal-advisor workloads`, or the small `<prefix>-spoke-overview` dashboard a spoke-only deployment creates.

* **Overview**: invocations, throttles, 5xx/4xx, latency, time to first token, tokens, estimated token-quota usage, guardrail block rate, and the incidents and emails the advisor handled.
* **Investigation**: failure fingerprints (throttles vs tokens per request, throttles vs request rate, 5xx vs volume, latency, guardrail), five predefined Logs Insights tables (incident timeline, alarm events, email delivery, diagnosis mix, handler errors), and pipeline health including the dead-letter queue.

## Security considerations

**What gets deployed and who can do what**

* **Spoke (per account and Region):** a reconciler Lambda that may create, update and delete only CloudWatch alarms whose names start with your prefix (composite alarms cannot be limited by name in IAM, the code writes only prefixed names), read alarms, metric lists and Bedrock inference profile tags, and send events to the hub bus. A role `<prefix>-reader-<Region>` gives the hub read-only access to CloudWatch metrics and Service Quotas in that Region; only the hub's handler and hosted MCP roles can assume it. Spoke accounts can send events to the hub only if you name them (`spoke_accounts`) or their organization (`org_id`).
* **Incident handler (Lambda):** read CloudWatch metrics and Service Quotas (those APIs do not support resource-level scoping, so `Resource: "*"`), assume the spokes' reader roles, read and write its own DynamoDB table and S3 bucket, read its SSM parameters under `/<prefix>/`, and `ses:SendEmail` restricted by condition to the configured sender address.
* **Hosted MCP runtime (optional):** read-only access to the same table and bucket, `ssm:GetParameter` under `/<prefix>/`, CloudWatch read, Service Quotas list, `ses:SendEmail` (sender-restricted), and `bedrock:InvokeModel` on the one model you configure for `ask_tal`. It does not attach managed policies such as `ReadOnlyAccess`.
* **Storage:** the S3 bucket blocks public access, enforces TLS, uses SSE-S3, and expires reports after the retention period (default 90 days). DynamoDB has point-in-time recovery and a TTL.
* **Hosted endpoint authentication:** IAM (SigV4) by default. Every caller who may invoke the runtime shares its execution role, so deploy a separate stack per team if they need different access.

**What data is handled.** Reports contain model ids, metric values, error counts, and quota names. They do not contain prompts or model responses. `ask_tal` sends report content and metric summaries (not your application's prompts) to the Bedrock model you configure.

**Email.** Reports are sent in plain SES email. Treat the recipient list as sensitive. Console links in the report open in the reader's own AWS console session, so readers need console access to see them.

**Do not** pass secrets through MCP tool arguments or the `ask_tal` question.

**Sharing the hosted endpoint.** Everyone who can call the hosted runtime shares its execution role, so they can read incidents and run diagnoses for **every** connected account and Region. Grant `bedrock-agentcore:InvokeAgentRuntime` only to people who may see the whole fleet, and deploy a separate stack (with its own prefix and spokes) for a team that must see less.

**Logs.** The incident handler logs structured events (incidents, alarms, inventories, email delivery) to its own log group, kept for one month. Recipient addresses are masked in logs and in MCP tool output (for example `j***@example.com`). Prompts and model responses are never logged.

**Try it outside production first.** Deploy to a non-production account, or use a separate `PREFIX` (every resource name carries it), before you watch production workloads.

### Data residency and AI opt-out

* **Where data stays.** Incidents, reports, recipients and logs stay in the hub's account and Region. Each spoke works only in its own Region: its alarms and reconciler run there, and its reader role is limited to that Region. Only operational metadata (alarm state changes, workload inventories, metric values) crosses Regions, from a spoke to the hub. To keep everything in one Region, deploy the hub and spokes in that Region only.
* **`ask_tal` and the model Region.** The default `llm_model_id` is a **global** cross-Region inference profile (`global.anthropic.claude-sonnet-4-6`), so Amazon Bedrock may process `ask_tal` requests in any supported commercial Region. If you have data-residency requirements, deploy with `-c llm_model_id=<MODEL_ID>` set to a geographic profile (`us.`, `eu.` or `apac.`) or an in-Region model ID that is available to you. Check [inference profile support](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-support.html) first.
* **What the model sees.** `ask_tal` sends metric summaries and report text from this solution (model IDs, metric values, quota names, account IDs and Regions) to the model you configure, in your own account. It never sends your application's prompts or responses, because the solution never reads them.
* **Training and opt-out.** Amazon Bedrock does not use prompts or responses to train models and does not share them with model providers; see [Amazon Bedrock data protection](https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html). If your organization manages content use by AWS AI services centrally, apply [AI services opt-out policies](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_ai-opt-out.html) in AWS Organizations according to your own policy.
* **No model at all.** `ask_tal` is the only model call. Set `TAL_DISABLE_LLM=1` in the MCP server's environment to turn it off. Every other tool, the emails and the dashboards keep working.

## Security checks you can run

```bash
python scripts/cdk_nag_check.py            # cdk-nag AWS Solutions rules over the hub, spoke and hosted MCP stacks (pip install "cdk-nag==3.1.0" "aws-cdk-lib==2.279.0"; `make security` does this for you); every accepted exception has a written reason
make audit                                 # known vulnerabilities in every dependency pinned in uv.lock (pip-audit); `make security` runs it too
```

The handler role grants exact DynamoDB actions on the table and its one index, `s3:GetObject`/`PutObject` on the `incidents/` prefix only, and logging to its own log group. The only `Resource: "*"` statements are for APIs that cannot be scoped (CloudWatch metric reads, Service Quotas), and sending email is restricted by condition to the configured sender address.

## Turning it off

The advisor never changes your workloads, so the worst a fault can do is send a misleading email or answer. Use these steps from the least to the most drastic. Run them in the hub (or spoke) account and Region, with the same `PREFIX` you deployed with.

| To stop | Do this | Undo |
|---|---|---|
| `ask_tal` (the only model call) | Local server: add `"TAL_DISABLE_LLM": "1"` to the server's `env` in your IDE config. Hosted server: remove the hosted endpoint (next row) | Remove the variable, or redeploy |
| The hosted MCP endpoint | `npx --yes aws-cdk@2 destroy <PREFIX>-mcp -c prefix=<PREFIX> -c deploy_hosted_mcp=true -c destroying=true`, or remove `bedrock-agentcore:InvokeAgentRuntime` from callers' IAM policies | `make deploy-with-hosted-mcp ...` |
| Emails only (incidents are still recorded) | `tal-advisor recipients remove <EMAIL>` for each recipient | `tal-advisor recipients add <EMAIL>` |
| All incident processing and email | `aws events disable-rule --name <PREFIX>-hub-alarm-events --event-bus-name <PREFIX>-hub` (hub-only deployments: also `aws events disable-rule --name <PREFIX>-alarm-events`) | `aws events enable-rule` with the same arguments |
| Alarm forwarding from one spoke | In that account and Region: `aws events disable-rule --name <PREFIX>-forward-alarms` | `aws events enable-rule --name <PREFIX>-forward-alarms` |
| Alarm creation and deletion in one spoke | In that account and Region: `aws events disable-rule --name <PREFIX>-reconcile` | `aws events enable-rule --name <PREFIX>-reconcile` |
| The hub's read access to one spoke | Delete that spoke's stack (`cdk destroy <PREFIX>-spoke`, or `install.sh --uninstall`). This also deletes the alarms it created | Deploy the spoke again |
| Everything | `make destroy EMAILS=<YOUR_EMAIL>` | `make deploy ...` |

Alarm events that arrive while a rule is disabled are not processed later. The next `cdk deploy` enables disabled rules again, because the templates define them as enabled.

## Recommended detections

The solution creates no CloudTrail trail of its own; it relies on your account's or organization's trail. Its activity is easy to attribute: every role and rule name starts with `<PREFIX>-`, and the hub's session in a spoke account is named `tal-advisor-hub`. We recommend alerting on these CloudTrail events, for example with Amazon EventBridge rules on `AWS API Call via CloudTrail` events, or CloudWatch Logs Insights over a trail delivered to CloudWatch Logs:

| What to watch | CloudTrail events (event source) | Why |
|---|---|---|
| Someone other than the hub uses a reader role | `AssumeRole` (`sts.amazonaws.com`) where `requestParameters.roleArn` contains `:role/<PREFIX>-reader-` and `userIdentity.arn` is not the hub's `<PREFIX>-handler-role` or `<PREFIX>-mcp-role`. Includes denied attempts (`errorCode` = `AccessDenied`) | The reader role trusts only those two roles; anything else is a probe or a misconfiguration |
| Changes to who can send events to the hub | `PutPermission`, `RemovePermission` (`events.amazonaws.com`) on `<PREFIX>-hub` | Could admit an account outside your fleet |
| The advisor's rules disabled or changed | `DisableRule`, `DeleteRule`, `PutRule`, `RemoveTargets`, `PutTargets` (`events.amazonaws.com`) on rules named `<PREFIX>-*` | Silences incident processing or redirects events |
| The advisor's roles or their trust changed | `UpdateAssumeRolePolicy`, `PutRolePolicy`, `AttachRolePolicy`, `DeleteRolePolicy` (`iam.amazonaws.com`) on roles named `<PREFIX>-*` | Could widen read access or add write access. IAM events are delivered to EventBridge in US East (N. Virginia) |
| Recipients changed outside the CLI | `PutParameter`, `DeleteParameter` (`ssm.amazonaws.com`) on `/<PREFIX>/notifications/recipients` | Could redirect incident reports |
| Unexpected callers of the hosted endpoint | `InvokeAgentRuntime` (`bedrock-agentcore.amazonaws.com`) on the runtime in `/<PREFIX>/mcp/runtime_arn` from principals you did not expect. This is a data event: enable data events for the runtime resource type (`AWS::BedrockAgentCore::Runtime`) | Every caller shares the runtime's role |

Example EventBridge rule pattern for the hub account (the hub bus permission and rule changes):

```json
{
  "source": ["aws.events"],
  "detail-type": ["AWS API Call via CloudTrail"],
  "detail": {
    "eventSource": ["events.amazonaws.com"],
    "eventName": ["PutPermission", "RemovePermission", "DisableRule", "DeleteRule", "PutRule", "RemoveTargets", "PutTargets"],
    "requestParameters": {
      "$or": [
        {"eventBusName": [{"prefix": "<PREFIX>-hub"}]},
        {"name": [{"prefix": "<PREFIX>-"}]}
      ]
    }
  }
}
```

Example CloudWatch Logs Insights query for a spoke account (reader-role use by anyone but the hub):

```
fields eventTime, userIdentity.arn, sourceIPAddress, errorCode
| filter eventSource = "sts.amazonaws.com" and eventName = "AssumeRole" and requestParameters.roleArn like /:role\/<PREFIX>-reader-/
| filter userIdentity.arn not like /:assumed-role\/<PREFIX>-(handler|mcp)-role\//
| sort eventTime desc
```

## Third-party software

The solution's own code is MIT-0. At deploy time it installs `boto3` and the `mcp` Python SDK and their dependencies from PyPI (Apache-2.0, MIT, BSD and PSF licences). One dependency, `certifi`, is MPL-2.0; it is used unmodified and is not redistributed in this repository. Nothing third-party is copied into this repository.

## Cost

Everything is pay-per-use; nothing runs when there is nothing to do. Figures are illustrative, not quotes. See the pricing pages for [CloudWatch](https://aws.amazon.com/cloudwatch/pricing/), [AWS Lambda](https://aws.amazon.com/lambda/pricing/), [Amazon SES](https://aws.amazon.com/ses/pricing/), [Amazon Bedrock AgentCore](https://aws.amazon.com/bedrock/agentcore/pricing/), and [Amazon Bedrock](https://aws.amazon.com/bedrock/pricing/).

| Component | Cost driver |
|---|---|
| CloudWatch alarms | Per alarm per month, and each watched model gets three alarms plus one composite (four with a guardrail), so the count grows with the number of models and workloads. The latency alarm uses anomaly detection, which is billed higher than a standard alarm. Turn it off with `-c latency_alarm=false`, or tag a workload `tal:tier=dev` to skip it for that workload |
| CloudWatch dashboards | Two dashboards in the hub (and a small one per spoke-only deployment); the first few per account are in the free tier, then a per-dashboard monthly charge |
| Lambda, DynamoDB, S3, EventBridge, SQS | Small: the handler runs on alarm state changes and inventories; each spoke runs its reconciler every 15 minutes (a few seconds each); on-demand billing |
| Amazon SES | Per email; a handful per incident |
| Hosted MCP on AgentCore Runtime (optional) | Billed on actual compute time per tool call; no idle charge from this solution |
| `ask_tal` | Bedrock input and output tokens of the model you choose, billed to your account |

## Limitations

* **Advisory only.** Diagnoses are heuristics over CloudWatch metrics. They are not a certification and must be verified.
* **Read-only by design.** It never applies a fix and never changes your own resources. Its only changes are sending email and, in each monitored account and Region, creating and managing its own prefixed CloudWatch alarms and the EventBridge rules that forward their events to the hub. Recovery emails state that the advisor cannot tell whether recovery came from your change or from demand easing.
* **Amazon Bedrock model invocation metrics.** Other inference platforms need an adapter (a generic custom-namespace adapter is included; see [DEPLOYMENT.md](DEPLOYMENT.md#watching-your-own-metrics)).
* **Quota matching is best effort.** It matches Service Quotas names to the model id. When it cannot, the report says so and lowers its confidence.
* **Cold-start detection** needs a signal you provide (for example your own metric); Bedrock itself does not publish one.
* **Point in time and thresholds.** Each diagnosis looks at the last 5 minutes against the preceding 3 hours. Very low traffic yields low-confidence results. Alarm thresholds are defaults you should tune.
* **SES sandbox.** Until your account has SES production access, only verified addresses receive reports.
* **Per caller attribution needs separate inference profiles.** CloudWatch reports per model or profile; the solution does not read invocation logs to split a shared model by caller.
* **A silent model leaves the list.** CloudWatch stops listing a model with no datapoints for about two weeks, and discovery then removes its alarms. A model in `model_ids` or a tagged profile is kept.

## Clean up

One step removes everything this solution deployed, including the storage and the SES identities it created:

```bash
make destroy EMAILS=<YOUR_EMAIL>      # or: npx aws-cdk@2 destroy --all <same -c options>
```

Deleting a spoke stack also deletes the alarms its reconciler created. Spokes you installed elsewhere are removed there (`cdk destroy`, or `install.sh --uninstall`). The CDK bootstrap stack and any identities you created yourself are not removed.

## Troubleshooting

* **No email arrived.** Check the sender and recipient are verified in SES (sandbox), then the "Email delivery" table on the investigation dashboard, and the dead-letter queue graph.
* **Nothing is watched in an account or Region.** Run `tal-advisor workloads`: a spoke that is missing there has not reported (see [DEPLOYMENT.md](DEPLOYMENT.md#troubleshooting)). Bedrock publishes metrics only after the first call, so a model with no traffic yet is not listed.
* **Alarms stay in `INSUFFICIENT_DATA`.** Bedrock publishes metrics only for models that received traffic. The latency alarm needs time to learn a normal band.
* **"Quotas could not be matched".** Your model id may be a profile whose quota is named differently. The classifier falls back to traffic shape and says so.
* **MCP tools missing in the IDE.** Run `scripts/mcp_smoke.py` to see the server's own errors, and confirm `TAL_PREFIX` and `AWS_REGION`.

## Development

```bash
make test        # unit tests (no AWS calls)
```

## Version

0.1.0
