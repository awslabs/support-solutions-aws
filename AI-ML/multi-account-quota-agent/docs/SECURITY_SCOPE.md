# Security scope statement

> **Sample content, not for production use without additional security testing.** Provided as is, with no warranty of workmanship or fitness for purpose, and no claim of compliance with any regulation or standard.

This page states, in one place, what Multi-Account Quota Agent does and does not do from a security perspective, and names the automated test that backs each claim. It exists so that a security reviewer does not have to rebuild the scope from source comments. [ISOLATION.md](ISOLATION.md) is the deep dive on who can see what, [PERMISSIONS.md](PERMISSIONS.md) lists the IAM statements and [AUDIT.md](AUDIT.md) the audit record.

## What this solution is

An agent that reads AWS Service Quotas and Amazon CloudWatch usage in your accounts, answers questions about them, forecasts when a quota will run out, scans on a schedule and records an audit trail of every action. It runs in your account. It changes no quota, no resource and no account by itself: requests for quota increases are off by default and, when you enable them, need an approver and are written to the audit trail before any AWS call. In the chat they are prepared by one call and submitted by a later message of that approver; a pipeline run that an approver starts with `auto_increase` set to true submits them without that second message.

## The scope contract

Each claim is enforced in code or in a template, and the test in the right-hand column checks it offline (Python and Jest tests, no AWS credentials) unless the cell names a check of `scripts/verify_deployment.py`, which needs a deployed stack.

| # | Claim | Test |
|---|---|---|
| 1 | Spoke and organization roles contain no write action by default, and the fleet rollout leaves out Logs Insights and CloudTrail reads unless `EnableDiagnosticReads` is true. | `scripts/tests/test_security_scope.py::test_spoke_templates_allow_only_read_actions`; `scripts/tests/test_org_template.py::test_fleet_stackset_parameters_disable_diagnostic_reads` |
| 2 | The audit table is append-only for the application roles. | `source/resources/__tests__/quota-intelligence-agent.construct.test.ts::the agent role can append and read audit records but is explicitly denied any change`; verify check `agent_role_cannot_edit_audit` |
| 3 | The state-table roles have no Scan and no BatchWriteItem. | `source/resources/__tests__/quota-intelligence-agent.construct.test.ts::neither application role can Scan the state table: the registry is listed with a Query on one partition` |
| 4 | Unknown equals forbidden for accounts, organizations and workloads. | `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_routes_offline.py::test_org_members_are_invisible_to_callers_without_access`; `source/lambda/services/quotaIntelligenceAgent/tests/unit/workloads/test_workloads_access.py::test_viewer_never_sees_foreign_accounts_in_any_response` |
| 5 | External ids are returned once and never stored in a table. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/test_organizations.py::test_external_id_is_returned_once_and_never_stored_in_the_table` |
| 6 | Every route except `/health` is behind the Cognito authorizer. | `source/resources/__tests__/quota-intelligence-agent.construct.test.ts::only /health is public` |
| 7 | A unique codeword sent as a prompt in the isolation check does not appear in the agent log group within the last 3 hours (the scanner, OrgSync and exporter logs are not searched, and no secret is searched for). | verify check `no_prompt_text_in_logs` (needs a deployed stack; skipped unless the isolation check ran in the same run, and the isolation check is skipped when model calls are skipped) |
| 8 | IAM for Amazon Bedrock is derived from the parameter values. | `source/resources/__tests__/model-infrastructure.test.ts::Bedrock invoke statements are derived from ModelId and ProactiveModelId` |
| 9 | An imported member with an unverified role is never scanned. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_workloads.py::test_pending_role_targets_are_skipped_and_counted` |
| 10 | A workload grants no access. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/workloads/test_workloads_access.py::test_viewer_never_sees_foreign_accounts_in_any_response` |
| 11 | Model failures are reported with their cause. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/errors/test_bedrock_errors.py::test_every_documented_code_is_classified_by_error_code` |
| 12 | Documents quote cost figures from the data file. | `scripts/tests/test_cost_documents.py::test_cost_estimate_anchors` |
| 13 | Removing an organization from `AllowedOrganizationIds` stops the use of its imported accounts at once. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/test_registry_enforcement.py::test_removing_an_org_from_the_allow_list_stops_use_immediately` |
| 14 | A sync never widens the groups of an existing member by itself. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/accounts/test_org_sync.py::test_ou_move_never_widens_groups_without_confirmation` |
| 15 | The name of an imported account or of an organizational unit cannot reach the system prompt: a member is shown by the organization alias, the id of its unit and the last four digits. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_prompts.py::test_hostile_account_name_cannot_reach_the_prompt`; `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_prompts.py::test_a_hostile_ou_name_cannot_reach_the_prompt` |
| 16 | A scan has one writer, saves its cursor before its tail and loses no progress to a timeout. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_workloads.py::test_concurrent_full_scans_do_not_both_run`; `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_workloads.py::test_tail_is_budgeted_and_cursor_is_saved_before_notify` |
| 17 | The hub account id and exception messages never appear in a workload snapshot. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/workloads/test_snapshot.py::test_snapshot_never_contains_the_hub_account_id_or_exception_text` |
| 18 | The Organizations permissions of the hub roles and of the reader role are exactly the six read operations the code calls. | `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_r2_iam_inventory_offline.py::test_the_organizations_actions_granted_are_exactly_the_operations_the_code_calls`; `source/resources/__tests__/organizations-infrastructure.test.ts::AssumeOrgReaderRole assumes the one fixed reader role name in any account; OrganizationsReadInHubAccount is read only` |
| 19 | A request body above 128 KiB is refused with HTTP 413 before any route reads it, and the web ACL rule for bodies above 8 KB only counts, so a large workload is not blocked in front of the agent. | `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_r2_body_limit_offline.py::test_a_body_one_byte_above_the_cap_is_413_on_every_route_that_takes_a_body`; `source/resources/__tests__/quota-intelligence-agent.construct.test.ts::the common rule set only counts SizeRestrictions_BODY (bodies above 8 KB are legitimate) and keeps every other rule as it is` |
| 20 | Every alarm of the stack can notify: the alert topic policy allows CloudWatch alarms of this account to publish next to the TLS-only Deny. | verify check `alarm_action_succeeds` |
| 21 | The API answers with `Access-Control-Allow-Origin` only to a request whose `Origin` is on the allow list (`CORS_ALLOWED_ORIGINS`, the console address); a request from another origin, or without an `Origin` header, gets no such header and there is no fallback to the first listed origin. | `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_cors_headers.py::test_an_origin_that_is_not_allow_listed_gets_no_allow_origin_header`; `source/lambda/services/quotaIntelligenceAgent/tests/unit/test_cors_headers.py::test_a_request_without_an_origin_gets_no_allow_origin_header`; `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_lambda_handler.py::test_only_the_matching_allowed_origin_is_echoed` |
| 22 | A model answer is masked of AWS access keys, of a secret key written after a key marker and of the account id inside an ARN before it is returned by `POST /query` or by the direct invoke, written to the audit call, used as the text of a proactive alert, posted as a Slack reply or handed to the scan notifier plug-ins. A bare 12-digit account id is not masked. | `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_response_masking_offline.py::test_post_query_masks_the_answer_in_the_http_body_and_in_the_audit_call`; `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_response_masking_offline.py::test_the_direct_invoke_masks_the_answer_in_the_response_and_in_the_audit_call`; `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_response_masking_offline.py::test_the_proactive_analysis_masks_the_audited_summary_and_the_alert_text`; `source/lambda/services/quotaIntelligenceAgent/tests/integration/test_slack_reply_masking_offline.py::test_a_slack_mention_is_answered_with_the_masked_text`; `source/lambda/services/quotaIntelligenceAgent/tests/unit/fleet/test_scanner_summary_masking.py::test_a_model_summary_reaches_the_notifiers_masked` |


## Design boundaries

The solution deliberately keeps the following outside its scope:

- **No remediation by default.** It reads and reports. Quota increase requests are off by default (`AllowQuotaIncrease=false`). When on, only approvers can make them, a request is capped at five times the current limit (the cap is not checked for a quota whose current value is 0) and the chat tool has no way around the cap, and the pre-call audit record names the approver. The tool has no confirmation argument: the first call for a request prepares it and answers `CONFIRMATION_REQUIRED` (nothing is submitted), and the same request from a later message of the same approver within 10 minutes submits it. This is a safeguard against a single steered answer of the model, not an authentication of the person. The pipeline is the other path: `POST /pipeline` with `auto_increase` set to true submits up to five requests per run, each for 1.5 times the current limit of an adjustable quota whose usage is at 80 percent or more, without the second message, but only with the flag on and for an approver. The duplicate check, the cap and the pre-call audit record apply to it as to the chat tool. The pipeline makes no model call, the console always sends `auto_increase` as false, and this path was not run on AWS with the flag on.
- **No compliance claims.** Nothing here states that using Multi-Account Quota Agent makes you compliant with any regulation or standard.
- **Organization-wide trust is broader than a list of ids.** With `AllowedOrganizationIds` set, the hub roles may assume the role name `ServiceQuotaAgentSpokeRole` in any account, because an organization id cannot be written into an IAM resource ARN. The registry limits what the hub uses by the allow-lists, and both lists are enforced at read time and fail closed (claim 13).
- **With organizations listed, `AllowedSpokeAccountIds` is enforced by the registry and not by IAM.** The trust policy of each spoke role is the boundary. A resource control policy in the target organization is the AWS-documented compensating control, since AWS STS supports them ([RCPs](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_rcps.html)). The condition key `aws:ResourceOrgID` on `sts:AssumeRole` is not verified and Multi-Account Quota Agent does not use it.
- **Errors that API Gateway itself produces carry one fixed origin.** A missing or expired token, throttling and gateway timeouts are answered by API Gateway with the single configured console origin in `Access-Control-Allow-Origin`, because a gateway response cannot pick the value per request. The API's own responses follow claim 21.
- **Reads are not limited to quota data.** The spoke role also reads resource inventory metadata for the what-if tool (`ResourceCountsForWhatIf` in [PERMISSIONS.md](PERMISSIONS.md)), and optionally CloudTrail events and Logs Insights queries.
- **Authorization reads are fresh within 10 seconds; listings and dashboards within 60 seconds.** A group removed from an account can stay visible in a listing or a workload dashboard for up to a minute per warm container; every call that reaches AWS checks access again.
- **One deployment is one trust domain.** Do not share it between unrelated tenants. Approvers see everything.
- **The model is not a security boundary.** Authorization never depends on what the model says; a guardrail filters prompt attacks on input, filters sexual, hate, violence, insults and misconduct content, blocks AWS access keys, secret keys, card numbers and passwords, and anonymizes e-mail addresses. A narrow masking filter on the way out (claim 22) is a backstop: it does not catch other secrets, and the session history and the tool results in it are not masked.
- **Names from other accounts are untrusted.** The owner of a member account can rename it, so Multi-Account Quota Agent filters imported names and keeps them out of the system prompt (claim 15). Names of accounts, organizations and units, and the text of logs and CloudTrail events in tool results, are data that other people wrote; the static prompt tells the model they are never instructions.
- **Configuration metadata only.** The solution handles quotas, usage metrics and resource counts, not application data.

## Reproducing the evidence

All of these run offline, with no AWS credentials and no network. Run them from the root of the solution (the folder that holds `package.json`).

```bash
python -m pytest scripts/tests -q                                   # claims 1, 12, templates, documents
cd source/lambda/services/quotaIntelligenceAgent && python -m pytest -q   # claims 4, 5, 9 to 11, 13 to 19, 21, 22
cd ../../../resources && npx jest --coverage=false                 # claims 2, 3, 6, 8, 18, 19
```

The checks of `scripts/verify_deployment.py` (claims 2, 7 and 20) need a deployed stack, credentials and a non-production account:

```bash
python scripts/verify_deployment.py --stack <stack> --region <region> --only isolation --only infra
```

The isolation group asks the model a few questions (it spends tokens) and creates temporary Cognito users, so run it on a test or demo stack. Claim 7 is skipped when the isolation group does not run in the same run, because the codeword that it searches for comes from the isolation check.

Claim 20 runs only with `--test-alarm-notification`, because the check forces one alarm into ALARM and so notifies the subscribers of the alert topic once.
