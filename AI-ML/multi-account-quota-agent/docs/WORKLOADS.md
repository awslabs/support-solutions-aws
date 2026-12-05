# Workloads: one dashboard for each part of your estate

A workload is a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan. You can define up to 50 of your own, for example one for production and one for test, and each gets a dashboard that survives a reload. This is not a Well-Architected workload review, and it is not the CloudWatch dashboard `MultiAccountQuotaAgent-<stack>`.

## 1. What a workload is and is not

A workload has:

| Field | API field | Meaning | Limits |
|---|---|---|---|
| Name | `name` | Unique, case-insensitive. Letters, digits, spaces and `_ . @ : / ( ) + -`. Not `All accounts`. | 1 to 64 characters |
| Description | `description` | Optional text. | up to 300 characters |
| Services | `services` | Service Quotas service codes, picked from the catalog or typed. | 1 to 60 |
| Accounts | `accounts` | Selectors: account ids, `self`, `*`, an organization id, or an organization id with an OU (`o-abcde12345/ou-ab12-cd34ef56`). Stored as you type them and resolved at scan and read time. | 1 to 200 entries |
| Regions | `regions` | Regions to read. Empty means each account's own Regions. | 0 to 30 |
| Groups | `allowed_groups` | Cognito groups that may see the workload. Empty means anyone who can use at least one account of its scope. | 0 to 20 |
| Watch level | `watch_threshold_pct` | The utilization in percent from which a quota appears as a row. | 50 to 79, default 60 |
| Scan enabled | `scan_enabled` | Include the workload in the scheduled scan. | default true |

A workload is a view. It grants no access: a person sees data of an account only if they may use that account ([ISOLATION.md](ISOLATION.md)). The workload `All accounts` always exists: the default services, the accounts `*` and each account's own Regions. Approvers may change only its scan switch and watch level. It keeps today's scan scope and gives the Dashboard page server data.

Selectors are resolved when the scan runs and when a dashboard is read. A workload that names an organization therefore picks up accounts that were imported after you saved it.

## 2. Why you define workloads yourself

Multi-Account Quota Agent ships no pre-built dashboards for kinds of systems. You decide which services, accounts and Regions belong together, because only you know that. There is no type to choose and no template to start from; the body of a request that contains any key outside the API fields of the table in section 1 is rejected with HTTP 400.

## 3. Create a workload

In the console, open **Workloads** and choose **Create workload** (approvers only). The wizard has four steps: "Name and alert level", "Services", "Accounts and Regions" and "Review and create". Choose services from the catalog or type another service code and choose **Add**; typed codes that are not in the catalog are tagged "Not in the list". For accounts choose "All accounts I can scan" or "Selected accounts and organizations". The review step says how many accounts the scope matches for you.

With the API (`$API` and `$ID_TOKEN` are set as shown in [ORGANIZATIONS.md](ORGANIZATIONS.md#2-register-the-organization)):

```bash
curl -X POST "$API/workloads" -H "Authorization: $ID_TOKEN" -H "Content-Type: application/json" -d '{
  "name": "Production",
  "description": "Customer-facing systems",
  "services": ["ec2", "lambda", "dynamodb"],
  "accounts": ["o-abcde12345/ou-ab12-11111111"],
  "regions": ["us-east-1", "eu-west-1"],
  "watch_threshold_pct": 60
}'
```

The answer is HTTP 201 with the workload and a `warnings` list. A well-formed service code that Service Quotas does not list is saved with a warning (`unknown_service_code`); a selector that matches no account is saved with a warning too (`selector_matches_nothing`). `PUT /workloads/{workload_id}` needs the `revision` you read; a stale revision answers 409 `revision_conflict`. A name that exists answers 409 `workload_name_taken`, the 51st workload 409 `workload_limit_reached`. Every error answer is JSON with `error`, `message` and `correlation_id`, plus the extras that the code names at the top level: `fields` (one message for each rejected field) for `invalid_workload`, `current_revision` for `revision_conflict` and `limit` for `workload_limit_reached`. There is no `details` object. Deleting a workload removes its dashboard and history and changes no account, quota or alert.

The first dashboard shows "No scan yet". The scheduled scan fills it. To fill it now, choose **Scan now** on the workload (approvers only; API: `POST /fleet/scan` with `{"workload_id": "<id>"}`). The scan runs in the background; the console asks every 10 seconds for the first 2 minutes and every 30 seconds after that, for up to 16 minutes. The request lock belongs to the asynchronous start, which is how a deployed stack starts a scan: a second request for the same target (the same workload, or the full scan when you send no `workload_id`) within 120 seconds is refused with 409 `scan_already_requested`, and an unknown id is 404 `workload_not_found` before anything starts. A scan that runs inline, which happens only when no scanner function is configured, runs inside the request and takes no lock.

## 4. Model production and other environments

Quotas belong to an account and a Region, so two workloads that share an account, a Region and a service show the same quota in both dashboards and cannot separate two environments. Workloads with different services in the same account and Region are fine, and a unit that two workloads share is scanned once. Separate your environments by accounts, by OU selectors or by Regions:

| Workload | Services | Accounts | Regions |
|---|---|---|---|
| Production | `ec2`, `lambda`, `dynamodb` | `o-abcde12345/ou-ab12-11111111` | each account's own |
| Test | `ec2`, `lambda`, `dynamodb` | `o-abcde12345/ou-ab12-22222222` | each account's own |
| Disaster recovery | `ec2`, `rds` | `111122223333` | `eu-west-1` only |

Two environments that share an account, a Region and a service cannot be separated by Multi-Account Quota Agent.

## 5. Add services beyond the main set

The catalog lists the services that Multi-Account Quota Agent presents ([SERVICES.md](SERVICES.md)). To watch another service, type its Service Quotas code in the service picker. List the codes your account knows with `aws service-quotas list-services --query 'Services[].ServiceCode'`.

Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [SERVICES.md](SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it. When none of the quotas of a workload publishes usage data, the dashboard says so: "No usage data. None of the {inspected} quotas in this workload publish usage data, so Multi-Account Quota Agent cannot tell how close they are to their limits. Some services expose no quota or usage data at all and need a separate solution."

## 6. Read the dashboard

Open **Workloads**, then a row. The page shows, from the last scan of that workload:

- **Cards.** Critical (utilization 90 percent or more), Warning (80 percent or more), Watch (from the watch level of the workload), Health, "Measured {m} of {n} quotas" and Last scan with its age.
- **Health.** Critical when any quota is critical, else Warning when any is a warning, else Healthy. A workload that has no snapshot, or whose scan measured no quota at all, shows No data, never Healthy: services without usage data become visible instead of green.
- **Tables.** Accounts (25 a page, with a filter), the closest quotas (top 10), services (hidden when you cannot see every account) and errors. A quota with no usage source is counted as inspected and not as measured.
- **Trend.** The status over time, from history items kept for 30 days (`trend_days` 1 to 30, default 7).
- **Banners**, in this order: No scan yet; No usage data; stale; partial; scope changed; restricted view; accounts waiting for their spoke role; selectors that match no account. Examples: "The last scan is {age} old. Scans normally run every {interval}." A scan is stale when it is older than twice the schedule interval plus 10 minutes. "The workload changed after the last scan. The numbers describe the earlier scope. Choose Scan now or wait for the next scheduled scan."
- **Partial scans.** "This scan was partial: {k} accounts were not scanned." The accounts it skipped show data from an earlier scan, flagged stale, or none. The next scan continues with them. Data from an earlier scan is carried forward for at most 48 hours after the scan that produced it, each account and Region on its own clock. The hub account is read first in every run and sits outside the rotation, so a run that has time for k accounts covers k - 1 others, and a fleet of N accounts (the hub included) is covered once in ceil((N - 1) / (k - 1)) runs.
- **Shared services.** A service used by several workloads is counted in each, so figures do not add up across workloads. The overview never sums quota counts across workloads.

The overview on the **Dashboard** page lists all workloads with their health and counts. Snapshots live 7 days after the scan that wrote them; the history items live 30 days.

## 7. Who sees what

| Who | Can do |
|---|---|
| Approvers | Create, edit and delete workloads, use **Scan now**, see every workload and every number. |
| Everyone else | Read the workloads that include at least one account they may use, and that are not limited to other groups. |

Hidden equals unknown: a workload you may not see answers the same 404 as one that does not exist. For a person who may use only some of the accounts of a workload, Multi-Account Quota Agent recomputes the counts, the health and the closest quotas from those accounts only, shows no cost, no by-service table and no trend, and says so: "You see {n} of the accounts in this workload. Numbers cover the accounts you can use." No response contains a total or a number that includes an account the person may not use. The account list behind a dashboard is cached for up to 60 seconds, so a group removed from an account can stay visible in a dashboard for that long; calls that reach AWS check access again within 10 seconds ([ISOLATION.md](ISOLATION.md)).

In chat, choose a workload next to the account selector, or choose **Ask about this workload** on its dashboard. The agent then limits its analysis to the services, accounts and Regions of the workload and can read the last scan with the tools `list_workloads` and `workload_overview`. Creating, editing and reading workloads makes no model call.

## 8. How workloads scope the cost of the scan

The scheduled scan runs the union of the scopes of all enabled workloads once and slices the result per workload. A service-account-Region unit that two workloads share is read once. With no custom workload the scan covers only the `All accounts` workload.

The cost driver is the number of units the scan reads, because every unit means CloudWatch reads ([COST_ESTIMATE.md](COST_ESTIMATE.md), section 10):

- One scan run completes about 3,000 units (Assumed). The unit is one account, one Region and one service: runs to cover the fleet = ceil(accounts x Regions x services / 3,000), hours = runs x the schedule interval. A 1,000-account fleet with 23 default services in one Region is 23,000 units and needs 8 runs, 24 hours at the 3-hour default; in three Regions it is 69,000 units, 23 runs, about 70 hours. In practice the rotation needs 24 runs, about 72 hours: a run covers 43 whole accounts in three Regions, and the hub account is read in every run and sits outside the rotation, so the other 999 are covered in ceil(999 / 42) runs (the rotation formula is in section 6). Every account is read in rotation and the dashboards show partial coverage in between. Three services over 1,000 accounts in one Region are 3,000 units and fit one run.
- Narrow workloads are the lever: fewer services, fewer accounts, fewer Regions.
- After you create workloads for the accounts you care about, turn the scan of All accounts off: choose **Workloads**, the row All accounts, **Edit**, switch the scan off; or call `PUT /workloads/all` with `{"scan_enabled": false, "revision": <n>}`.

Approvers see an estimate on each dashboard: metric queries per scan, scans per month and USD per month (Modelled, 0.01 USD per 1,000 metric queries; shared units are counted in every workload, so the figures do not add up).

Model calls stay per quota, not per workload: the scan makes at most `FleetScanModelMaxPerDay` calls a day, whatever the number of workloads.

## 9. Known limitations

- Services without quota or usage data are not covered (section 5).
- A workload is a view, not a boundary of access or cost allocation. There are no per-workload schedules, budgets or model calls, no export or import of workloads, and no workload on the pipeline page.
- One scan run covers about 3,000 units; larger scopes are covered in rotation (Assumed). A scan with a short remaining time skips the trend and model steps and sends a plain summary.
- The state table has point-in-time recovery. Deleting the stack deletes the workloads, because the state table is removed with it.
- Creating a workload first reads the ids and names of the existing custom workloads (a Query on the workload items that leaves out the stored override of `All accounts`, with the filter `workload_id <> :all`) to check the limit of 50 and the unique name. The check and the write are not one transaction, so two approvers who create a workload at the same moment can exceed either by one.

## 10. Operate

- **A dashboard says the last scan is old.** Check that `FleetScanEnabled` is true and the schedule is as expected (`FleetScanSchedule`), read the scanner log group and the audit events `fleet.scan_completed`, then choose **Scan now**. A scan request that arrives while another scan runs is skipped; the running scan refreshes the dashboards when it ends.
- **A dashboard says the scan was partial.** The fleet is larger than one run covers. Read `targets_skipped`, `targets_unreachable` and `next_cursor` in the `fleet.scan_completed` event. Narrow the workloads, lengthen the schedule less, or accept rotation. Targets whose role was removed (`targets_unreachable`) do not hold up the rotation.
- **An alarm for truncated scans.** The stack has none. Add one on the metric `FleetScanTruncated` (namespace `QuotaMonitor/Agent`): Sum greater than or equal to 3 over 1 day.
- **Restore.** Point-in-time recovery restores the state table to a new table within the last 35 days. Workload definitions are authored data; take an export of `GET /workloads` before a risky change.
- **Stack deletion.** Deleting the stack deletes the workloads. Keep a copy of the definitions if you plan to redeploy.

## Claims and tests

| # | Claim | Test |
|---|---|---|
| 1 | A viewer never sees an account, alias or number of an account they may not use. | `tests/unit/workloads/test_workloads_access.py::test_viewer_never_sees_foreign_accounts_in_any_response` |
| 2 | A viewer with few accounts sees their own critical rows even when the fleet has thousands. | `tests/unit/workloads/test_workloads_access.py::test_viewer_with_few_accounts_sees_their_own_critical_rows_when_the_fleet_has_thousands` |
| 3 | A snapshot never contains the hub account id or exception text. | `tests/unit/workloads/test_snapshot.py::test_snapshot_never_contains_the_hub_account_id_or_exception_text` |
| 4 | A workload that names an organization picks up accounts imported later. | `tests/unit/workloads/test_workloads_scope.py::test_org_selector_picks_up_members_added_after_save` |
| 5 | A unit shared by workloads is scanned once. | `tests/unit/fleet/test_scanner_workloads.py::test_union_scans_a_shared_unit_once` |
| 6 | Without custom workloads the scan behaves as before. | `tests/unit/fleet/test_scanner_workloads.py::test_no_custom_workloads_behaves_like_before` |
| 7 | An ad hoc scan event writes no snapshot. | `tests/unit/fleet/test_scanner_workloads.py::test_ad_hoc_event_keys_skip_workloads_and_snapshots` |
| 8 | A scan with no measured quota is No data, not Healthy. | `tests/unit/fleet/test_scanner_workloads.py::test_zero_measured_quotas_is_no_data_not_healthy` |
| 9 | A failed snapshot write never fails the scan or its notification. | `tests/unit/fleet/test_scanner_workloads.py::test_snapshot_failure_does_not_fail_the_scan_or_notification` |
| 10 | Truncated scans rotate and cover every target. | `tests/unit/fleet/test_scanner_workloads.py::test_truncated_scans_rotate_and_cover_every_target` |
| 11 | An unreachable target does not pin the rotation or make a scan truncated. | `tests/unit/fleet/test_scanner_workloads.py::test_unreachable_target_does_not_pin_the_cursor` |
| 12 | The cursor is saved before the tail of the scan. | `tests/unit/fleet/test_scanner_workloads.py::test_tail_is_budgeted_and_cursor_is_saved_before_notify` |
| 13 | Two full scans never run at once. | `tests/unit/fleet/test_scanner_workloads.py::test_concurrent_full_scans_do_not_both_run` |
| 14 | A second scan request within two minutes is refused. | `tests/integration/test_routes_workloads_offline.py::test_second_scan_request_within_two_minutes_is_rejected` |
| 15 | Members that are waiting for their role are skipped. | `tests/unit/fleet/test_scanner_workloads.py::test_pending_role_targets_are_skipped_and_counted` |

## Limits and labels

### Limits

| Limit | Value | Constant |
|---|---|---|
| Custom workloads per hub | 50 | `MAX_WORKLOADS` |
| Services per workload | 60 | `MAX_SERVICES` |
| Account entries per workload | 200 | `MAX_ACCOUNT_ENTRIES` |
| Regions per workload | 30 | `MAX_REGIONS` |
| Groups per workload | 20 | `MAX_GROUPS` |
| Lowest watch level in percent | 50 | `WATCH_MIN` |
| Highest watch level in percent | 79 | `WATCH_MAX` |
| Rows stored per snapshot | 1,500 | `MAX_ROWS_STORED` |
| Rows stored per account | 5 | `MAX_ROWS_PER_ACCOUNT` |
| Rows in one dashboard response | 200 | `MAX_ROWS_RESPONSE` |

Other limits: a latest snapshot holds at most 350,000 compressed bytes and a summary 100,000 bytes; 1,500 by-account entries are stored per snapshot; a scan request lock lasts 120 seconds and a scan run lock 900 seconds.

### Console labels

| Label |
|---|
| `Workloads` |
| `Create workload` |
| `Scan now` |
| `Ask about this workload` |
| `All workloads` |
| `No workloads yet` |
| `No scan yet` |
| `Name and alert level` |
| `Accounts and Regions` |
| `Review and create` |
| `Add another service code` |
| `Not in the list` |
| `All accounts I can scan` |
| `Selected accounts and organizations` |
| `Choose from the catalog or type a service code.` |
| `Account ids, an organization, or all accessible accounts.` |
| `Delete workload?` |
