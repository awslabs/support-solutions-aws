# Demo: Multi-Account Quota Agent in eight minutes

A script for a live demonstration of a deployed Multi-Account Quota Agent stack. It runs eight minutes and leaves two for
questions. It ends with a table that answers the three questions people usually ask first: does it fit many
accounts and organizations, what does it cost to host, and how is use audited and where does the data live.
Every item in that table names the exact evidence to put on screen.

Labels follow the UI in `frontend/src` (Dashboard, Workloads, Pipeline, Chat, Runs, Accounts, About). If a label differs
in your build, the page is the same one.

Some screens and answers show full 12-digit account ids: the Accounts page has an Account ID column and an answer that
compares accounts can print an id. Demonstrate with a test account, or keep those screens off a shared display.

## Prepare (do this before the day)

| When | Do | Why |
|---|---|---|
| 2 hours before | Pick an external id (`EXT=$(openssl rand -hex 16)`), deploy with `npm run deploy -- --all -c stackName=<stack> -c deploySpokeDemo=true -c spokeExternalId=$EXT --parameters <stack>:AlertEmail=<address>` (the app then has two stacks, so the command names both with `--all`; see [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md); the demo spoke creates the role `ServiceQuotaAgentSpokeRole`, and an account holds one role of that name, so the deployment fails in an account where another stack has already created it), then run `python scripts/verify_deployment.py --stack <stack> --region <region> --spoke-external-id $EXT`. | Runs the checks against the deployment and creates the evidence in the report. CloudTrail needs up to 15 minutes, so a `pending` check is normal: rerun it with `--only cloudtrail_actor` an hour later. |
| 90 minutes before | Create two Cognito users: an approver (group `quota-approvers`) and a viewer (group `quota-viewers`). Set passwords with `aws cognito-idp admin-set-user-password --permanent`. | The demo shows what each can do. Keep the passwords out of chat and slides. |
| 60 minutes before | Register the demo spoke as the approver: **Accounts**, **Add account or organization**, enter the account id, alias `demo-spoke`, Regions = the stack Region, allowed groups `quota-approvers`, **Register account**. The hub generates the external id at registration (shown once). Copy it, update the `<stack>-spoke-demo` stack's `ExternalId` parameter with it, wait for the update, then choose **Verify** until the status reads Active. | The registered account is what Part 4 shows. The external id of the demo stack is the one you chose when you deployed it; registering through the UI creates a different one, so the demo spoke must be updated after it (`verify_deployment.py` does the same steps for you). If you ran the full suite, it removed its own registration at the end; register again. |
| 45 minutes before | Measure a clean window: ask four of the prompts below and run `python scripts/measure_cost.py --stack <stack> --region <region> --start <start ISO 8601> --end <end ISO 8601> --questions 4 --guardrail --json cost.json`. | Gives you a measurement from this deployment to show, instead of the one in the documents. |
| 30 minutes before | Open two browser windows, one signed in as the approver and one (private window) as the viewer. In a terminal, set the Region and keep the prepared commands from Part 6 ready. | The UI refreshes tokens silently; signing in early still surfaces any problem. |
| 10 minutes before | Send the first chat prompt once in the approver window, then **Clear chat**. Run `python scripts/verify_deployment.py --stack <stack> --region <region> --only api`. | Warms the function and confirms the API is up. |

Keep the AWS console and any terminal that prints account ids off the shared screen. The commands in Part 6
project only the fields you want to show.

## Run of show

| Time | Part | Screen |
|---|---|---|
| 0:00 | 1. What it is | About |
| 0:30 | 2. Ask a question | Chat |
| 2:00 | 3. Pipeline over the default services | Pipeline, then Runs |
| 3:15 | 4. Many accounts | Accounts, then Chat |
| 5:00 | 5. The increase gate | Chat, viewer window |
| 5:45 | 6. Audit evidence | terminal |
| 6:45 | 7. It watches for you | Dashboard (fleet view), plug-in status |
| 7:30 | 8. Cost and close | terminal, then slide |

### 1. What it is (0:00 to 0:30), About page

Say:

> Multi-Account Quota Agent watches your AWS service quotas, forecasts when you will run out, and answers
> questions about them in plain language. It reads quota and usage data in your accounts; it changes nothing by
> itself. It runs in your account, and every action is recorded.

### 2. Ask a question (0:30 to 2:00), Chat

1. Open **Chat**. Paste exactly:

   ```text
   Use scan_live_quotas for the lambda service with threshold_pct 0 and show usage against limit as a table.
   ```

2. Expect a short table of Lambda quotas with usage, limit and utilization: a scan of the Lambda quotas of the test account
   found a usage metric with data for only one of them, Concurrent executions, on 2026-10-13 (an account with little Lambda
   activity shows few rows). Under the answer you see `trace:` and eight characters, and a small line such as "about
   $0.02 (list-price estimate)".
3. Point at both. Say: "That trace id finds every record of this request. The cost line is tokens times list
   price, not a bill."
4. Optional forecast, if time allows (type exactly):

   ```text
   Use predict_exhaustion for service_code lambda, quota_code L-B99A9384 with 14 days of history and explain the confidence.
   ```

   On a quiet account expect low confidence. Say so plainly; do not present the day count as a forecast then.

### 3. Pipeline over the default services (2:00 to 3:15), Pipeline then Runs

1. Open **Pipeline**. Leave **Services** empty so the default set (23 services) is used, set **Threshold** to
   `0`, and choose **Run pipeline**.
2. Expect the report as an alert headed **Severity: ...** with a **Services scanned** count of at least 20, then a
   detected table and, only when something is at 80 percent or more, actions. The run finishes inside the
   24-second working budget of the API, or says it is partial and what it skipped. If it takes longer, say that broad sweeps run
   as the scheduled scan (Part 7).
3. Open **Runs**, select the run, then **reload the page**. The run is still listed: runs are read from the
   audit record, not from the browser.

### 4. Many accounts (3:15 to 5:00), Accounts then Chat

1. Open **Accounts** in the approver window. Show the **Registered accounts** table: the hub row ("this
   account"), the `demo-spoke` row with its Regions and **Last verified**, and the status.
2. Choose **Verify** on `demo-spoke`. Expect **Last verified** to update. Say: "The hub assumed a read-only
   role in that account with an external id only the registration holds. This one is in the same account for the
   demo; for another account or another organization the only difference is where the role is deployed."
3. Choose **Add account or organization**, enter an account id, to show the wizard (**Account details**, then **Deploy the role**), and cancel. Say:
   "Registering shows the external id once and a deploy command. Three ways to roll the role out: one command, a
   StackSet, or the console."
4. Open **Chat**, choose the account in the account selector (**Choose accounts**), and paste exactly:

   ```text
   Use compare_accounts for service_code lambda and quota_code L-B99A9384 across the accounts I selected and show the result as a table sorted by utilization.
   ```

   Expect a table with the alias and the account id of each account (the hub row reads `self`), or a partial result that
   names an account it could not read. The model writes the table from the tool result, which carries the full 12-digit
   account id, and it printed that id in full on 2026-10-13, so check the screen before you share it.
5. Switch to the viewer window, open **Accounts**: the `demo-spoke` row is not there. Say: "Access is by
   Cognito group, enforced in the tools, not in the prompt."
6. Optional, if you have an AWS organization and its id is in the stack parameter `AllowedOrganizationIds`: in the
   approver window choose **Add account or organization**, enter the organization id (`o-...`) and show the wizard
   steps up to the external id, then cancel. Say: "Give an organization id instead of an account id. The hub imports
   the member accounts, a StackSet rolls the same read-only role out to the OUs you choose, and the first import waits
   until an approver chooses Import." See [ORGANIZATIONS.md](ORGANIZATIONS.md).

### 5. The increase gate (5:00 to 5:45), Chat, viewer window

Paste exactly:

```text
Request an increase for my Lambda concurrent executions quota (service_code lambda, quota_code L-B99A9384) to 2000.
```

Expect the agent to decline and no change request to be created. With the default deployment
(`AllowQuotaIncrease=false`) the agent tells the user that increase requests are disabled and does not call the tool.
If you deployed with `AllowQuotaIncrease=true` it calls the tool and the tool refuses (status `REFUSED`, because the
caller is not an approver). Say: "It declined and nothing was sent. The checks are in code, not in the prompt: a
deployment flag, an approver group, a 5x cap (not applied to a quota whose current value is 0) and a duplicate check, and when the flag is on the attempt is written to
the audit record before anything is sent. For an approver the first call only prepares the request and a later message
of the same approver submits it; the tool has no argument that confirms or lifts the cap." Do not enable the flag during
a demo in an account where approvers could file real requests.

### 6. Audit evidence (5:45 to 6:45), terminal

Copy the full correlation id of the refused request with the copy icon next to `trace:` under the answer (the console
prints only the first 8 characters), or from the response header `X-Correlation-Id`. Run the prepared commands (replace
the placeholders; they print only the fields shown):

```bash
# Every event of that request
aws dynamodb query --table-name <AuditTableName> --index-name corr \
  --key-condition-expression 'gsi2pk = :c' --expression-attribute-values '{":c":{"S":"CORR#<correlation-id>"}}' \
  --query 'Items[].{action:action.S,outcome:outcome.S,actor:actor_email.S,groups:actor_groups.L[].S,tokens:model.M.input_tokens.N}'

# The same record in the archive, with its lock. Archive objects are batches named
# audit/yyyy/mm/dd/hh/<stream label>-<first sequence>.jsonl (UTC hour of the first event in the batch), so list the
# hour of the request, find the object that holds the correlation id, then read its lock
aws s3api list-objects-v2 --bucket <AuditArchiveBucketName> --prefix audit/<yyyy>/<mm>/<dd>/<hh>/ \
  --query 'Contents[].Key' --output text
aws s3 cp s3://<AuditArchiveBucketName>/<archive key> - | grep -c '<correlation-id>'
aws s3api head-object --bucket <AuditArchiveBucketName> --key <archive key> \
  --query '{mode:ObjectLockMode,until:ObjectLockRetainUntilDate}'

# The agent cannot edit its own records
aws iam simulate-principal-policy --policy-source-arn <agent role arn> --resource-arns <audit table arn> \
  --action-names dynamodb:PutItem dynamodb:UpdateItem dynamodb:DeleteItem \
  --query 'EvaluationResults[].{action:EvalActionName,decision:EvalDecision}'
```

Expect a `chat.query` event with the viewer's e-mail, the model and token counts and no tool calls (with
`AllowQuotaIncrease=true`, also `quota.increase_refused` with outcome `refused`), a Governance (or Compliance)
retention date more than a year out, and `allowed` for `PutItem` with `explicitDeny` for the others. Say: "No
prompt text is stored, only a hash and a length, so the record can be shared safely."

### 7. It watches for you (6:45 to 7:30), fleet view and plug-ins

1. In the approver window open **Dashboard**, the fleet view, and run the scan (approvers only). Expect the scan
   to be listed as completed. If any quota is at 80 percent or more and not inside its cooldown, a summary
   arrives on the alert topic (e-mail, and Slack when configured); on a quiet account none arrives, and you
   should say so.
2. Open the plug-in status view (or show `GET /plugins`). Expect `bedrock_usage`, `trusted_advisor` and
   `sns_notifier` healthy. Say: "A plug-in that fails shows its error here and does not stop the others."
3. Say: "The scheduled scan makes one summarizing model call per scan and at most four a day, however many
   quotas are near their limit. That is what bounds the cost of watching."
4. Optional: open **Workloads**, choose **Create workload** (approvers only), name it, pick two services and the account
   `demo-spoke`, and create it. Choose **Scan now**. Expect "No scan yet" until the scan finishes, then the counts of the
   workload. Say: "A workload is a saved scope of services, accounts and Regions with its own dashboard. There are no
   pre-built types; you choose what belongs together." See [WORKLOADS.md](WORKLOADS.md).

### 8. Cost and close (7:30 to 8:00)

Show `cost.json` from the preparation (or the `scripts/measure_cost.py` output) and the first table of
[COST_ESTIMATE.md](COST_ESTIMATE.md) (section 2 is the fixed-cost table). Say: "About two cents for a simple
question, measured on the default build of version 1.1.0 with prompt caching on, on a stack deployed on 2026-10-14, at list price (0.0194 USD of Bedrock and Lambda; 0.0232 with the
measured Guardrail and the modelled requests; about 0.046, modelled, for an average first question after the cache expired, and 0.039 measured for one light question). About twenty-nine dollars a month fixed at
list price, twenty-two with free tiers: sixteen of it counted from the template, the rest modelled, mostly the scan's
CloudWatch reads, its summarizing model calls and the custom metrics. Caps per user, an hourly spend alarm and a budget are on by default." Then invite
questions.

## The three questions

| Question | Short answer | Evidence to show | Do not claim |
|---|---|---|---|
| **Multi-account and multi-organization fit** | One deployment (the hub) reads many accounts in any organization. Each account gets one read-only role that trusts only the hub's agent role and requires a per-account external id. Access is by Cognito group. Every assumption names the Multi-Account Quota Agent user in the spoke's CloudTrail. | 1. **Accounts** page: the registered row, status and last verified (Part 4). 2. `compare_accounts` table (Part 4). 3. The viewer window not seeing the account. 4. `verify-report-<stack>.json`, group `multi_account`, including `cloudtrail_actor`. 5. In the spoke, the `AssumeRole` record whose `roleSessionName` starts with `qs-` and the actor's sub. 6. `spoke/service-quota-agent-spoke.template.yaml`: trust policy and read-only permissions. 7. [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md) for the three deploy paths. | That a second account or a second organization was exercised, unless you ran it: the demo exercises the path in one account. That a StackSet rollout was run, unless it was. That Organizations is required: it is not. |
| **Hosting cost** | About two cents per simple question (measured on the default build of version 1.1.0, prompt caching on and warm, 5 questions on 2026-10-15, on a stack deployed on 2026-10-14, at list price: 0.0194 USD of Bedrock and Lambda; 0.0232 with the measured Guardrail and the modelled requests; about 0.046, modelled, for an average first question after the cache expired, and 0.039 measured for one light question); about 29 USD a month fixed at list price, 22 with free tiers (15.90 USD counted from the template, the rest modelled); the model is 80 percent of the total at 1,000 questions a day. Per-user caps, prompt caching, a bounded history, an hourly spend alarm and a monthly budget limit the downside. | 1. The cost line under a chat answer. 2. `cost.json` from `scripts/measure_cost.py` for a window you ran. 3. [COST_ESTIMATE.md](COST_ESTIMATE.md) sections 1 to 4 with their measured, modelled and assumed labels. 4. `verify-report`, check `daily_cap_429`. 5. The stack parameters `UserDailyMaxRequests`, `UserDailyMaxTokens`, `BedrockHourlyUsdThreshold`, `MonthlyBudgetUsd`, `AgentReservedConcurrency`. 6. [COST.md](COST.md) for the method. | A bill. The two cents as a forecast: it is a floor for simple questions. Cost for features not measured (scheduled analyses, a cold cache, Haiku) except as "modelled". |
| **Audit tracking and data location** | Every action writes an event with the caller's identity and a correlation id; events are append-only for the agent, streamed to an S3 archive under Object Lock, and the table has point-in-time recovery. The agent's data stays in your account and Region; questions go to Bedrock under the inference profile's Regions. | 1. `trace:` under an answer, then the `corr` query (Part 6). 2. `head-object` showing the lock. 3. The IAM simulation showing the explicit deny. 4. `verify-report`, groups `audit`, `infra`, `archive`. 5. [AUDIT.md](AUDIT.md), "What is not recorded" and "Data location". 6. The log groups' retention and key (check `log_groups`). | "Tamper-proof" or "immutable" without the mode: in Governance mode an administrator with the bypass permission can shorten retention. That prompts or answers are stored: only hashes and lengths are, unless you changed the stack to store a redacted prefix. That the Bedrock inference stays in one Region when you use a multi-Region profile. A compliance certification. |

## If something goes wrong

| Symptom | Do |
|---|---|
| A call returns a gateway error after 29 seconds | Say broad sweeps run as the scheduled scan; retry with one service. |
| The account row shows `error` | Choose **Verify**; if it fails, the external id on the spoke is out of date (preparation step at 60 minutes). Show the message instead of hiding it. |
| The `compare_accounts` answer misses the account | Check the account selector shows it selected; ask again with the alias in the prompt. |
| HTTP 429 `daily_limit` | The user hit the daily cap, which is the control working. Sign in as the other user, or raise `UserDailyMaxTokens` next time (at about 15,656 tokens a question, cached tokens included, the default allows about 96 questions a day per user). |
| A plug-in shows unhealthy | Read the error aloud; it is the isolation working. |
| Nothing at all arrives from the fleet scan | Expected on a quiet account (no quota at 80 percent). Show the `fleet.scan_completed` event instead. |

## After the demo

Run the suite again to leave a clean record, and remove the demo registration if you do not need it:
`python scripts/verify_deployment.py --stack <stack> --region <region>`. Delete the demo users in Cognito.
