# Audit: what is recorded, where it lives, how to verify it

Multi-Account Quota Agent records who asked what kind of question, which actions ran and with what outcome. The records stay
in your account and Region. This page states exactly what is and is not recorded, so you can decide whether it
meets your own requirements. It is a record built for operations and review; it is not a compliance
certification, and you should map it to your own audit requirements before relying on it.

## What is recorded

One **event** per action, written before the response is returned. Every event carries the caller's identity
and the correlation id of the request.

| Action | Written when | Outcomes |
|---|---|---|
| `chat.query` | a question is answered | success, error |
| `chat.session_cleared` | Clear chat deletes the server-side session | success |
| `pipeline.started`, `pipeline.completed`, `pipeline.failed` | a pipeline run starts and ends | success, error |
| `quota.increase_requested`, `quota.increase_refused` | the increase tool is called, in the chat or by the Act step of a pipeline run with `auto_increase`; written before any AWS call | success, refused |
| `proactive.analysis`, `proactive.skipped_dedupe` | an analysis of an event that you send to the agent runs or is skipped by the cooldown (see [OPERATIONS.md](OPERATIONS.md), Event analyses) | success, refused |
| `limits.rate_limited` | a caller is over the daily cap | rate_limited |
| `audit.read` | someone reads audit events | success |
| `auth.denied` | a caller reaches a route they may not use | denied |
| `account.assume_role` | the hub assumes a spoke role for an actor. Not written for the two system actors `system:fleet-scan` and `system:org-sync`, which would write one per account; their summary events below carry the counts instead | success, error |
| `accounts.registered`, `accounts.removed`, `accounts.verified` | account registry changes | success, error |
| `fleet.scan_requested`, `fleet.scan_completed`, `fleet.finding` | a fleet scan is requested, finishes (or is refused because another scan is running), and its top findings | success, error, refused |
| `organizations.registered`, `organizations.removed` | an organization is registered or updated, or removed (`details.created`, `discovery_kind`, `include_ou_ids`, `members`, `members_affected`; for a registration also the lists `include_ou_list`, `exclude_ou_list` and `default_groups`, the `rules`, the names of the attributes the call `changed`, and the digests `scope_hash` and `groups_hash`, so that a later widening of the scope or of the groups can be reconstructed; never an external id or a role ARN of another account) | success, error |
| `organizations.sync_requested`, `organizations.synced` | a sync is requested, and when it finishes (`details.status`, counts, `duration_ms`, at most 25 sample ids of departed and failed accounts) | success, error |
| `organizations.verified` | Verify on an organization (`POST /organizations/{org_id}/verify`), and the verify loop of a sync that promotes or fails `pending_role` accounts (one summary event per loop, not one per account) | success, error |
| `workloads.created`, `workloads.updated`, `workloads.deleted` | an approver creates, edits (`details.changed` lists the fields) or deletes a workload; `resource` holds the workload id and `details` the name, counts and limits, never group members or selectors | success, error |
| `model.probe` | `scripts/verify_deployment.py --only model` invokes the model probe (`resource.role` is `chat` or `scan`; the actor is `system:model-probe`) | success, error |

Fields of an event (table `AuditTable`, string keys `pk` and `sk`):

```text
pk = REQ#<correlation_id>        sk = EVT#<iso8601 utc microseconds>#<event_id>
schema_version, event_id, ts, action, outcome
actor_sub, actor_username, actor_email, actor_groups, source_ip, user_agent_hash
request_id, session_id, account_id (empty for the hub), region
resource (map), details (map), error
model (model_id, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)
tools (list of {name, args_sha256, duration_ms, status})
prompt_sha256, prompt_len, response_sha256, response_len, latency_ms, ttl
gsi1pk = ACTOR#<sub>   gsi1sk = <ts>#<event_id>      (index actor-time)
gsi2pk = CORR#<correlation_id>   gsi2sk = <ts>#<event_id>    (index corr)
```

`actor_sub` is the caller's Cognito `sub`. For system-initiated work it is `system:eventbridge`,
`system:fleet-scan`, `system:org-sync` or `system:model-probe`. The correlation id is returned to the caller in the `X-Correlation-Id` header and in the
response body, and the UI shows its first eight characters under each answer as `trace:`.

A **pipeline run** is stored as immutable items under `pk = PIPELINE#<pipeline_id>`: a `START#META` record with
the caller and configuration written first, one `START#<step>` and one completed `STEP#<step>` record per
step, and a `STEP#META` summary. Nothing is updated in place; completion is a separate write. The UI's Runs
page reads these records.

### Model failures

A classified Amazon Bedrock failure on `chat.query` or `proactive.analysis` stores `error="model_config:<reason>"` for the
configuration reasons (access, model not found, id, quota, tool use, output limit) and `error="model:<reason>"` for the other classified
reasons, at most 500 characters after redaction. `details` holds `reason`, `bedrock_error_code` and `degraded` (the optional
features that were switched off, such as prompt caching). `model` holds the configured model id and the token counts. A
successful `chat.query` adds `details.model_degraded` only when a feature was switched off, and, when the request had a
workload, `details.workload_id`. `fleet.scan_completed.details.model_error` holds `reason` and `bedrock_error_code` when the
summary call failed and the plain summary was sent. The reason table is in [MODELS.md](MODELS.md), Troubleshooting.

## What is not recorded

- **Prompt and answer text.** Only SHA-256 hashes and lengths are stored. The audit writer supports
  `AUDIT_STORE_PROMPT_PREFIX=N` (0 to 200 characters, default 0), which stores a redacted prefix of the prompt, but the
  stack fixes the variable at 0 and has no parameter for it. To store a prefix, change the `AUDIT_STORE_PROMPT_PREFIX`
  entry in the environment block of `source/resources/lib/quota-intelligence-agent.construct.ts` and redeploy;
  redaction removes AWS access keys, passwords, 12-digit account ids, e-mail addresses and bearer tokens.
- **Tool arguments and results.** Only the tool name, a hash of the arguments, duration and status.
- **Application logs.** CloudWatch logs hold operational lines with the correlation id, not prompt text or
  streamed answers by default.
- **Calls the model makes to Bedrock.** Bedrock model invocation logging is a separate account setting. It is
  off unless you turn it on, and it is not managed by this stack.
- **Reads the agent makes in AWS.** Those are in CloudTrail under the agent role (hub account) or under a role
  session named after the actor (spoke accounts, see below). Multi-Account Quota Agent does not create a trail.
- **Anything before the audit write succeeds.** A failed audit write does not stop a chat answer, but it emits
  the `AuditWriteFailed` metric and alarm. Quota increase requests are the exception: the record of a request is
  written before the Service Quotas call, and the request is refused when that record cannot be written. This
  does not depend on `AUDIT_FAIL_CLOSED`, which the stack sets to `false`.

## Retention

| Store | Retention | Notes |
|---|---|---|
| Audit table events | `AUDIT_TTL_DAYS`, default 400 days | point-in-time recovery on; the table is always retained when the stack is deleted (`RetainAuditData` only sets deletion protection) |
| Archive bucket objects | `AuditRetentionDays`, default 400 days, Object Lock | mode `AuditLockMode`: GOVERNANCE (default) or COMPLIANCE; a lifecycle rule expires the objects after the same number of days and removes noncurrent versions the same number of days after they become noncurrent |
| Pipeline step records | 30 days after the step ends | |
| Session items (state table) | `SESSION_TTL_SECONDS`, default 24 hours | conversation state, not audit |
| CloudWatch log groups | stack parameter, default 30 days | every log group has retention and a customer managed key |

Choose COMPLIANCE only when you need that guarantee: in that mode no one, including the account root user, can
shorten the retention or delete a locked object version before the date.

Personal data: each event holds the caller's Cognito `sub`, user name, e-mail address, groups and source IP address.
The archive is under Object Lock, so these values stay in it until the retention date of the object has passed; in
GOVERNANCE mode an administrator can bypass the retention (see [Tamper evidence](#tamper-evidence)). Choose the
retention and the lock mode with that in mind, and copy the records elsewhere if you must keep them longer.

API access log: the access log of API Gateway is a separate store from the audit events above. Each request to the API
stage writes one JSON line to the log group `/aws/apigw/quota-intelligence-agent-<stack>` (the stack name replaces
`<stack>`) with these fields: `requestId`, `correlationId`, `integrationRequestId`, `ip` (the caller's source IP
address), `sub` (the `sub` claim of the Cognito token), `email` (the `email` claim of the Cognito token), `method`,
`resourcePath`, `status`, `responseLatency`, `integrationStatus` and `errorMessage`. The fields are set in the
`accessLogFormat` of the API stage in `source/resources/lib/quota-intelligence-agent.construct.ts`. The log group has
the retention of the stack parameter `LogRetentionDays` (default 30 days) and is encrypted with the customer managed
key that encrypts the other log groups that the stack creates for its own functions and API. To keep a field out of
the log, delete its line from `accessLogFormat` and deploy the stack again; there is no stack parameter for it. The
test `source/resources/__tests__/quota-intelligence-agent.construct.test.ts` asserts that `ip`, `sub` and `email` are
in the format, so change it with the format.

## Tamper evidence

Three layers, each checkable, and an alarm on top:

1. **Append-only writes.** The agent role may `PutItem`, `GetItem` and `Query` the audit table and is explicitly
   denied `UpdateItem`, `DeleteItem` and `BatchWriteItem`. Writes use `attribute_not_exists` conditions, so a
   record cannot be overwritten by writing the same key again.
2. **Stream to an archive with Object Lock.** A DynamoDB stream (new and old images) drives an exporter Lambda that
   writes JSON Lines objects to a versioned S3 bucket with Object Lock, a dedicated key, SSL enforced and public
   access blocked: `audit/yyyy/mm/dd/hh/<stream label>-<first sequence>.jsonl`, where the stream label is the last part of the ARN of the
   stream of the audit table, a timestamp such as `2026-10-13T10:30:57.412`. A change that someone with other
   credentials makes to the table later also appears in the stream, so a deleted or edited record leaves a copy, provided the exporter archived it. The exporter retries until the
   stream expires its records after 24 hours; if it was down for longer, the archive has a gap until it is rebuilt from the
   table (the exporter alarms fire first; see `docs/OPERATIONS.md`, "Audit archive gap").
3. **Recovery.** Point-in-time recovery on the table and deletion protection.

On top of the three layers, the exporter publishes the metric `AuditTamperSuspected` when a stream record is anything but an insert or an expiry by the TTL service, and `AuditTamperSuspectedAlarm` notifies the alert topic ([OPERATIONS.md](OPERATIONS.md)).

What this does not give you: protection against someone with administrator rights over the account in GOVERNANCE
mode (they can bypass retention with the right permission), or a copy in a second account. If you need either,
use COMPLIANCE mode and replicate the bucket to a bucket in a separate account.

## Data location

- The agent's own data (audit table, archive bucket, session state, workload snapshots, logs, secrets) lives in the
  account and Region where you deploy the stack.
- The default `ModelId` is the global inference profile `global.anthropic.claude-sonnet-4-6`, and `ProactiveModelId` is empty,
  which means the scan uses `ModelId`. A global profile may process requests in any supported commercial Region.
  To keep processing inside one geography, set the parameters to a profile with a geography prefix (`us.`, `eu.`, `au.`
  or `jp.`) that fits your Region ([MODELS.md](MODELS.md)). With a single-Region model id the request stays in your Region.
  The Regions that process a request are those of the inference profile you set in `ModelId`; a global profile can route
  anywhere. Do not rely on the prefix alone: list the models behind a profile with `aws bedrock get-inference-profile`.
  For a profile with a geography prefix the list names the Regions; for a `global.` profile it holds an entry with an empty Region
  field and an entry for the Region that was queried, so it does not name the Regions that process requests.
  Check the Amazon Bedrock data protection documentation for your own review.
- Questions and tool results go to Amazon Bedrock for inference. The audit event stores the configured model id, token
  counts and hashes, not the text.
- Spoke accounts: Multi-Account Quota Agent reads quota and usage data from the spoke through the assumed role and keeps the
  results only as part of the hub's audit, session, cache and snapshot items. Nothing is installed in the spoke except
  the read-only role.
- Organizations: Multi-Account Quota Agent reads the account list, names and OU structure of a registered organization through the
  organization reader role, in the Region `us-east-1` where AWS Organizations is hosted, and stores it in the hub.

## How to verify

Run the acceptance suite; it checks all of the following against the deployed stack and writes a report:

```bash
python scripts/verify_deployment.py --stack <stack> --region <region> --only audit --only infra --only archive
```

By hand:

```bash
# Every event of one request (use the full id from the response header X-Correlation-Id)
aws dynamodb query --table-name <AuditTableName> --index-name corr \
  --key-condition-expression 'gsi2pk = :c' --expression-attribute-values '{":c":{"S":"CORR#<correlation-id>"}}'

# Everything one person did, newest first
aws dynamodb query --table-name <AuditTableName> --index-name actor-time \
  --key-condition-expression 'gsi1pk = :a' --expression-attribute-values '{":a":{"S":"ACTOR#<cognito-sub>"}}' \
  --no-scan-index-forward

# The archive objects of one hour (batches named audit/yyyy/mm/dd/hh/<stream label>-<first sequence>.jsonl, UTC)
aws s3api list-objects-v2 --bucket <AuditArchiveBucketName> --prefix audit/<yyyy>/<mm>/<dd>/<hh>/ --query 'Contents[].Key' --output text

# The archive object and its retention
aws s3api head-object --bucket <AuditArchiveBucketName> --key <key>        # ObjectLockMode, ObjectLockRetainUntilDate
aws s3api get-object-lock-configuration --bucket <AuditArchiveBucketName>

# The explicit deny on the agent role
aws iam simulate-principal-policy --policy-source-arn <agent-role-arn> \
  --action-names dynamodb:UpdateItem dynamodb:DeleteItem --resource-arns <audit-table-arn>
```

Approvers can read any request's events through `GET /audit/events?correlation_id=<id>`; everyone else sees
only their own. Reading is itself audited as `audit.read`.

## Joining the records

The correlation id joins an audit event, the application log lines of the same request and the response the user saw.
The access log of API Gateway does not carry it: its field `correlationId` holds the request id of the gateway, which the
console does not show, so a search for the `trace:` value in the access log finds nothing. Join the access log by time, path and
status. CloudTrail does not carry the correlation id either, so join CloudTrail by time and by
the role session name: in a spoke account the session name starts with `qs-` followed by the first 20 characters
of the actor's `sub`, and the session tags `qs-actor` and `qs-correlation` carry the full sub and correlation
id. In the hub account the agent's own reads appear under the agent role, not under the person.
