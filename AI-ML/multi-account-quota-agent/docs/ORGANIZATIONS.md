# Organizations: onboard accounts by organization id

You can give Multi-Account Quota Agent an AWS Organizations id (`o-abcde12345`) next to individual account ids. The hub reads the list of member accounts from AWS Organizations, stores each member as a registered account, and a service-managed CloudFormation StackSet rolls the read-only spoke role out to the organizational units (OUs) you choose. This page is for the person who owns the organization or works with its owner.

## Overview

- **What you give Multi-Account Quota Agent.** An organization id, the account that can list the organization (the management account or a delegated administrator), and the OUs to include. Account ids keep working exactly as before; you can use both.
- **How you give it.** Put the organization id in the stack parameter `AllowedOrganizationIds` (it enables organization onboarding and is its allow-list), then register the organization in the console (**Accounts**, tab **Organizations**) or with `PUT /organizations/{org_id}`. Registering an organization in the console or the API after `AllowedOrganizationIds` allow-lists it is how you give an organization id when you configure the solution.
- **What still needs a role in every account.** No AWS API reads Service Quotas across an organization, so every member account still needs the read-only spoke role. The onboarding template (`spoke/multi-account-quota-agent-org-onboarding.template.yaml`) creates that role in all accounts of the OUs you choose with one service-managed StackSet.
- **What you do not get.** Multi-Account Quota Agent does not change your organization, does not create accounts and does not deploy anything by itself. You deploy the onboarding stack once, in the management account or in a delegated administrator for CloudFormation StackSets.

The steps in order:

1. Update the hub stack with `AllowedOrganizationIds=<o-id>` (at deploy time, or later with the command in [Onboard an organization](#onboard-an-organization)).
2. Register the organization. The response shows the external id **once**.
3. Deploy the onboarding stack with that external id.
4. Choose **Verify**. Multi-Account Quota Agent assumes the organization reader role and reads the organization.
5. Choose **Check accounts**. This is a dry run: it counts what an import would create and writes no account.
6. Wait until the StackSet instances are `CURRENT`.
7. Choose **Import**. Each in-scope account becomes a registered account with the status `pending_role`.
8. Multi-Account Quota Agent verifies the role of each account; the status becomes `active`. Check the accounts that stay `pending_role`.

## Which pattern to use

| Pattern | The organization reader role lives in | Use it when |
|---|---|---|
| Individual account ids | no organization involved | You have a handful of accounts ([MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)). |
| Management account | the management account (`DeployedIn=ManagementAccount`) | You own the management account, or its owner deploys one stack for you. |
| Delegated administrator for CloudFormation StackSets | that delegated administrator account (`DeployedIn=DelegatedAdmin`) | The organization already has a delegated administrator for StackSets and you do not want to use the management account. |
| Resource-based delegation policy | a member account that the management account lets read the organization | You have no delegated administrator. Listed as a supported pattern only once that path has been checked on AWS, and it has not been (see [Known limitation](#known-limitation)). |
| The hub itself | the hub account ("In this account" in the console, `discovery_account_id` set to `self`) | The hub account is the management account or a delegated administrator. |

You can register up to 10 organizations in one hub.

## Delegated administrators explained

AWS Organizations lists accounts, OUs and roots only for the management account and for a member account that is a delegated administrator; `DescribeOrganization` works from any account of the organization ([ListAccounts](https://docs.aws.amazon.com/organizations/latest/APIReference/API_ListAccounts.html)).

- A delegated administrator is a member account that the management account registers for one AWS service. Registering a member as a delegated administrator for any service also gives it the read-only Organizations actions (`ListAccounts`, `ListAccountsForParent`, `ListChildren`, `ListParents`, `ListRoots`, `DescribeOrganization`, `DescribeOrganizationalUnit`, `DescribeAccount` and others) ([delegated administrator](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_integrate_delegated_admin.html)).
- Service Quotas does not support a delegated administrator. It supports trusted access only, so there is no "Service Quotas administrator" to register ([services that work with Organizations](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_integrate_services_list.html)).
- CloudFormation StackSets does support one. An account registered as a delegated administrator for StackSets can create service-managed StackSets for the organization, which is what the onboarding template does ([StackSets delegated administrator](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-delegated-admin.html)). A delegated administrator for StackSets has full deploy rights across the organization, and the management account cannot restrict them. Choose that account with care.
- Only the management account registers delegated administrators, and the member must exist already. You cannot register the management account itself ([register](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_integrate_delegated_admin.html)).
- A resource-based delegation policy, set by the management account with `organizations:PutResourcePolicy`, is a second way to give a member account the read actions. AWS advises delegating only the minimum actions ([delegation policies](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_delegate_policies.html)).

## Prerequisites

| Need | Where |
|---|---|
| All features enabled in the organization. With consolidated billing only, you cannot create a StackSet with service-managed permissions. | [StackSets prerequisites](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-activate-trusted-access.html) |
| Trusted access for CloudFormation StackSets, activated by an administrator of the management account (`aws cloudformation describe-organizations-access` must print `ENABLED`). | [commands below](#trusted-access-for-stacksets-check-it-activate-it), and the same page |
| For a delegated administrator: the account registered as a delegated administrator for CloudFormation StackSets, with the service principal `member.org.stacksets.cloudformation.amazonaws.com`. | [StackSets delegated administrator](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-delegated-admin.html) |
| The hub deployed with `AllowedOrganizationIds` set to your organization id. | [Onboard an organization](#onboard-an-organization) |
| The account that deploys the onboarding stack can create IAM roles and StackSets. | [PERMISSIONS.md](PERMISSIONS.md) |

### Trusted access for StackSets: check it, activate it

The StackSet of the onboarding template is service-managed, so CloudFormation must be allowed to work with your organization. Run these in the management account (a delegated administrator cannot activate it):

```bash
aws cloudformation describe-organizations-access     # expect: Status ENABLED
aws cloudformation activate-organizations-access     # only if it printed DISABLED
```

Activation creates a service-linked role in the management account. `aws cloudformation deactivate-organizations-access` switches trusted access off, but AWS refuses it while an account is registered as a delegated administrator for CloudFormation StackSets ([trusted access for StackSets](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-activate-trusted-access.html)). De-register that account first, which affects whatever else uses it. A deactivation does not delete the service-linked role; AWS lets you modify or delete it only while trusted access is deactivated. In an organization with such an account the command answered "You have delegated administrator/s for this service. De-register them in order to disable service access." and the access stayed `ENABLED`.

Trust the answer of CloudFormation, not the list of AWS Organizations. In one organization, `aws organizations list-aws-service-access-for-organization` already listed the service principal `member.org.stacksets.cloudformation.amazonaws.com` while `describe-organizations-access` said `DISABLED`, and the onboarding stack failed with:

```text
You must enable organizations access to operate a service managed stack set
```

That message means: run `activate-organizations-access`, delete the onboarding stack that rolled back (it is left in the state `ROLLBACK_COMPLETE`), then deploy the onboarding stack again. To register a delegated administrator for StackSets (also in the management account):

```bash
aws organizations register-delegated-administrator --account-id <member account id> \
  --service-principal member.org.stacksets.cloudformation.amazonaws.com
```

CloudFormation does not deploy stacks to the management account, even when it belongs to a target OU ([StackSets and Organizations](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-associate-stackset-with-org.html)). The onboarding template therefore creates no spoke role there. If the management account should be scanned, deploy the plain spoke template in it with `TrustMode=PrincipalArnCondition` ([MULTI_ACCOUNT.md](MULTI_ACCOUNT.md)) and register it as an account id, or set `include_management_account` and deploy the spoke template yourself.

## Onboard an organization

### 1. Allow the organization

Organization onboarding is off while `AllowedOrganizationIds` is empty: every organization write answers HTTP 409 `organizations_disabled`. Set it to the organization id (up to 10 ids, comma separated). If the hub is not deployed yet, pass it at deploy time; otherwise update the stack and keep every other value:

```bash
npm run deploy -- -c stackName=<stack> --parameters AllowedOrganizationIds=o-abcde12345
```

Run it from the root of the solution (the folder that holds `package.json`). If you deployed the spoke demo, add the demo context as shown in the [implementation guide](IMPLEMENTATION_GUIDE.md), section 5.

The hub then reads the organization with a read-only policy of six Organizations actions in the hub account (for hub-direct discovery) and may assume the role name `MultiAccountQuotaAgentOrgReaderRole` in any account; the agent itself enforces the lists. See [Security notes](#security-notes).

### 2. Register the organization

In the console, open **Accounts**, choose **Add account or organization**, enter the organization id and follow the wizard. When the organization is read from another account, the wizard also asks for the type of that account (the management account or a delegated administrator for StackSets); the answer is optional; the deploy commands carry it as the `DeployedIn` value until a Verify has read the organization, and without it they can contain a placeholder that you replace. Or call the API as an approver. `$API` is the stack output `ApiEndpoint` without its trailing slash, and `$ID_TOKEN` is the ID token of a user in the group `quota-approvers`, sent as the `Authorization` header without a prefix. One way to set both:

```bash
STACK=<stack>
output() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(output ApiEndpoint); API=${API%/}
ID_TOKEN=$(aws cognito-idp admin-initiate-auth --user-pool-id "$(output UserPoolId)" --client-id "$(output UserPoolClientId)" \
  --auth-flow ADMIN_USER_PASSWORD_AUTH --auth-parameters '{"USERNAME":"<user name>","PASSWORD":"<your password>"}' \
  --query AuthenticationResult.IdToken --output text)
```

The token is valid for 60 minutes. When the user pool requires multi-factor authentication, the sign-in call returns a challenge and no token: use the console then. The call:

```bash
curl -X PUT "$API/organizations/o-abcde12345" -H "Authorization: $ID_TOKEN" -H "Content-Type: application/json" -d '{
  "alias": "Acme",
  "discovery_account_id": "111122223333",
  "include_ou_ids": ["ou-ab12-11111111"],
  "exclude_ou_ids": [],
  "exclude_account_ids": [],
  "include_management_account": false,
  "default_regions": ["us-east-1"],
  "default_allowed_groups": ["platform-team"]
}'
```

Every scope field is required on every `PUT`: an omitted field is an error and never a default, so a script that forgets one cannot widen the import. `include_ou_ids` holds 1 to 100 entries: OU ids, exactly one root id (`r-...`), or exactly `["*"]` for the whole organization. An empty list is rejected.

The response carries:

- `external_id`, once. It is one value for the whole organization. Copy it now.
- `onboarding`: the template file, the deploy command with your values, a reader-only command and the command for the management account. The commands name where the stack runs (`DeployedIn`) only when that is known: from a Verify, from the optional field `discovery_account_kind` of the request (`management` or `delegated_admin`; the console sends it when you give the type of the other account), or because the hub reads the organization itself. Otherwise they print `DeployedIn=<ManagementAccount or DelegatedAdmin>` and you replace it. For the whole organization they read the root id where they run, with `$(aws organizations list-roots --query 'Roots[0].Id' --output text)`, instead of printing a placeholder.
- `verify`: the result of the first check (see [Verify](#4-verify)).
- `sync_recommended`.

A newly registered organization has `import_confirmed=false`. Until an approver starts the import, every sync only counts what it would import.

### 3. Deploy the onboarding stack

Deploy `spoke/multi-account-quota-agent-org-onboarding.template.yaml` once, in the management account (`DeployedIn=ManagementAccount`) or in the delegated administrator (`DeployedIn=DelegatedAdmin`). It is a plain CloudFormation template, so `aws cloudformation deploy` is right here:

```bash
aws cloudformation deploy --stack-name multi-account-quota-agent-org-onboarding \
  --template-file spoke/multi-account-quota-agent-org-onboarding.template.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides DeployedIn=ManagementAccount \
    HubAccountId=111122223333 \
    HubAgentRoleArn=<hub agent role ARN, stack output AgentRoleArn> \
    HubScannerRoleArn=<hub scanner role ARN, stack output ScannerRoleArn> \
    ExternalId=<external id from the registration> \
    TargetOrganizationalUnitIds=ou-ab12-11111111
```

Use the same OUs here that you include in Multi-Account Quota Agent. Excluding an OU in Multi-Account Quota Agent only skips the import; a StackSet that targets the root still creates the role in every account below it. The stack creates the organization reader role `MultiAccountQuotaAgentOrgReaderRole` and a StackSet named `MultiAccountQuotaAgent-Spoke` (service-managed, auto-deployment on, one Region) that creates `MultiAccountQuotaAgentSpokeRole` in the accounts of the target OUs. If you roll the spoke role out with your own pipeline, pass `CreateSpokeStackSet=false`.

Deploy the stack in the Region where you want the StackSet to live: a StackSet is a regional resource, and you can see or change it only in the Region where you created it ([StackSets concepts](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-concepts.html)). Run every StackSet command below in that Region.

In a delegated administrator, pass `DeployedIn=DelegatedAdmin` and add `--call-as DELEGATED_ADMIN` to every StackSet command below. Only the reader role was checked in a delegated administrator (the stack was deployed with `CreateSpokeStackSet=false`); creating the StackSet from a delegated administrator and the `--call-as DELEGATED_ADMIN` commands were not run.

### 3a. If you lost the external id

The external id is not a secret and Multi-Account Quota Agent keeps it in the hub account. Read it back with the command below (the prefix is the stack output `ExternalIdParameterPrefix`):

```bash
aws ssm get-parameter --with-decryption --name "<ExternalIdParameterPrefix output>o-abcde12345/external-id" \
  --query Parameter.Value --output text
```

AWS does not treat an external id as a secret: anyone who can view the role can see it ([external IDs](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_common-scenarios_third-party.html)). AWS does not document that CloudFormation hides a StackSet parameter in the output of `aws cloudformation describe-stack-set`, so assume that anyone who can describe the stack set or its member stacks can read the `ExternalId` and treat the value as non-secret. Multi-Account Quota Agent never stores it in a table, an audit record or a log.

### 4. Verify

Choose **Verify** on the organization row, or call `POST /organizations/{org_id}/verify`. Multi-Account Quota Agent assumes the reader role, calls `DescribeOrganization` and a one-account `ListAccounts`, and stores the management account id, the root id and the feature set. A failure is data, not an HTTP error. The messages are:

| Message | Cause |
|---|---|
| The organization reader role could not be assumed. Check that the onboarding stack is deployed and that the external id matches. | The stack is missing, still running, or its external id differs. |
| The discovery account is neither the management account nor a delegated administrator. See docs/ORGANIZATIONS.md, section Delegated administrators. | `ListAccounts` was denied. |
| The role belongs to a different organization. | The discovery account is in another organization than `o-...`. |
| The discovery account is not in an organization. | The account is standalone. |
| The check took longer than expected. Choose Verify to run it again. | The interactive check stops after 12 seconds. The organization is registered either way. |

### 5. Check accounts (the dry run)

Choose **Check accounts** (API: `POST /organizations/{org_id}/sync` with the default body). The sync runs in the background, lists the organization in the Region `us-east-1` with paged `ListAccounts` calls, writes the OU tree and writes **no** account. The OU path of each account comes from the `Paths` field of the `ListAccounts` response when every account has one; otherwise the sync walks the OU tree with `ListOrganizationalUnitsForParent` and `ListAccountsForParent` for every OU, at least two calls per OU, paced at 0.2 seconds a call (2,000 OUs would take about 13 minutes of the 15-minute lease: Modelled from the pacing and not tried on a large tree; a very large tree takes longer, a throttled call backs off and is retried up to five times, and the discovery has a deadline inside the lease). `ListAccounts` returned a `Paths` value for each of the two accounts of the organization that was checked, both directly under the root (checked from its management account with the SDK version that the functions of the stack bundle). The tree walk and a `Paths` value for an account inside an organizational unit were not checked on AWS, and that check did not repeat the call through a delegated administrator. A walk that cannot place every listed account writes nothing. The console then shows "Found {n} accounts in {m} organizational units" and the cost sentence of [Cost at scale](#cost-at-scale). Use the OU list to refine the scope (Back), then check again.

### 6. Wait for the StackSet instances

Wait until the number of `CURRENT` instances equals the number of accounts:

```bash
aws cloudformation list-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke \
  --query "length(Summaries[?Status=='CURRENT'])"
```

(add `--call-as DELEGATED_ADMIN` in a delegated administrator). Accounts that join an included OU later receive the role automatically (auto-deployment), and suspended accounts are skipped ([StackSets concepts](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-concepts.html)).

### 7. Import

Choose **Import {n} accounts** (API: `POST /organizations/{org_id}/sync` with `{"import": true}`). The first import is a decision, not a side effect: it is the only call that sets `import_confirmed`. A manual sync ignores the back-off of accounts that failed before.

### 8. Check pending accounts

Each imported account has the status `pending_role` until its role verifies. Multi-Account Quota Agent verifies them after every sync on a time-bounded loop, and the first successful use by anyone flips an account to `active`. Accounts that stay `pending_role` have no role yet or a wrong external id. The console shows "{n} accounts in {alias} are waiting for the Multi-Account Quota Agent role. Deploy the onboarding stack, then choose Sync."

### Parameters of the template

`spoke/multi-account-quota-agent-org-onboarding.template.yaml` has these parameters. The role names are literals on purpose: the hub allows only these two names, and a free name would fail every assumption in a way that looks like a trust problem.

| Parameter | Default | Meaning |
|---|---|---|
| `DeployedIn` | `ManagementAccount` | `ManagementAccount` or `DelegatedAdmin`; selects `CallAs` of the StackSet. Pass `DelegatedAdmin` when the stack runs in a delegated administrator. |
| `HubAccountId` | none | 12-digit account id of the hub. |
| `HubAgentRoleArn` | none | Stack output `AgentRoleArn` of the hub. |
| `HubScannerRoleArn` | none | Stack output `ScannerRoleArn` of the hub. |
| `ExternalId` | none | The external id of the organization (`NoEcho`, 16 to 1224 characters). |
| `CreateOrgReaderRole` | `true` | Create `MultiAccountQuotaAgentOrgReaderRole` in this account. |
| `CreateSpokeStackSet` | `true` | Create the StackSet that rolls out the spoke role. `false` is the way out when you use your own pipeline. |
| `EnableDiagnosticReads` | `false` | Let the hub run CloudWatch Logs Insights queries and CloudTrail event lookups in every member account. Leave it `false` unless you want the throttle and event-correlation tools in all of them. |
| `TargetOrganizationalUnitIds` | empty | Comma-separated OU ids or the root id. The root id means the whole organization; a parent OU includes its children. The StackSet is created only when this is not empty. |
| `SpokeRegion` | `us-east-1` | One Region, because IAM roles are global. |
| `StackSetName` | `MultiAccountQuotaAgent-Spoke` | Name of the StackSet. |
| `EnableTrustedAdvisor` | `true` | Allow the spoke role to read Trusted Advisor service limit checks. |

Outputs of the template, which the verification script and the hub need:

| Output | Meaning |
|---|---|
| `OrgReaderRoleArn` | The ARN of the organization reader role; exists when `CreateOrgReaderRole` is `true`. It is the value of `--org-reader-role-arn` of `scripts/verify_deployment.py`. |
| `StackSetName` | The name of the StackSet; exists when the StackSet is created. |

The StackSet always passes `AllowIncreaseRequests=false`, and the member role is the plain spoke template with the trust mode `PrincipalArnCondition`. The template body is inlined (after you change `spoke/multi-account-quota-agent-spoke.template.yaml`, run `python scripts/sync_org_template.py` to refresh the copy), so no S3 bucket is needed ([limits](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cloudformation-limits.html)); the spoke template stays well below the 51,200-byte limit of an inline body.

## Scope, defaults and per-OU rules

- **Scope.** `include_ou_ids` (required), `exclude_ou_ids` (descendants are excluded too), `exclude_account_ids` and `include_management_account` (default false). A target parent OU includes its children.
- **Defaults for new accounts.** `default_regions` (omitted means the Region of the hub stack) and `default_allowed_groups` (empty means approvers only).
- **Rules.** Up to 50 rules of `{ou_id, allowed_groups?, regions?}`. The deepest matching OU along the path of an account wins.
- **The StackSet must target the same OUs you include.** Excluding an OU in Multi-Account Quota Agent only skips the import.
- **A sync never widens access by itself.** For an account that already exists, a sync applies a change of groups when it narrows access. A change that adds a group (the account moved to another OU, or the rules changed) is held back and counted, and an approver applies it with **Sync and apply group changes**. New accounts get the computed groups.
- **Whoever controls OU placement controls which accounts Multi-Account Quota Agent may import.** Moving an account into an included OU brings it into scope: after the first Import, the next sync (the scheduled one runs daily by default, and a manual **Sync** does the same) imports it as a registered account with the status `pending_role`, without a further decision. Keep OU changes with the people who own the organization.
- **The account whose reader role you register can list every account, name and OU of the organization.** Register only an account you trust with that view.

## Members and statuses

An imported account is an ordinary registered account with extra attributes (`source=org`, `org_id`, `ou_id`, `ou_path`, `org_name`, `org_state`), so every rule of [ISOLATION.md](ISOLATION.md) applies to it unchanged. The status moves like this:

| From | Event | To |
|---|---|---|
| none | listed, `ACTIVE` in AWS Organizations and in scope | `pending_role` |
| `pending_role` | verify or the first assumption succeeds (by anyone) | `active` |
| `pending_role` | verify fails | stays; `last_error`, a failure count and a back-off (30 minutes doubling up to 24 hours) are recorded |
| `active`, `error` | the account is not `ACTIVE` in AWS Organizations (suspended, pending closure, closed) | `disabled` (`org_state`) |
| live | missing from a complete listing | `disabled` (`org_left`) |
| live | leaves the scope | `disabled` (`org_excluded`) |
| `disabled` by a sync | the condition clears | `active` if it was verified before, else `pending_role` |
| `active` | the assumption is denied for the agent | `error` |
| any, at read time | the organization is not in `AllowedOrganizationIds` | reads as `disabled` (`org_not_allowed`) |

The scheduled scan and the expansions of `*`, an organization and an OU skip `pending_role` and `disabled` accounts. A member of a registered organization cannot be edited or removed one by one: exclude it in the organization configuration (`DELETE /accounts/{id}` answers 409 `org_managed`). Registering an existing member as an account id converts it to a manual account; it keeps the organization's external id.

## Departures and what is never deleted

- A sync never deletes an account item. A member that is missing from a complete listing becomes `disabled`.
- If at least 20 live members exist and fewer than 50 percent appear in the listing, the departures are held back with the message "Departures held back: the listing is much smaller than the known members." Check the organization, then choose **Sync and confirm departures**.
- A failed or incomplete listing writes nothing.
- `DELETE /organizations/{org_id}` with `members=disable` (the default) disables the imported accounts; `members=remove` deletes them, then the organization items. The shared external id parameter is deleted only when no remaining account names it.

## Selecting accounts

Wherever the console or the API takes accounts (chat, the pipeline, workloads), you can use selectors:

| Selector | Matches |
|---|---|
| `self` | the hub account |
| `111122223333` | one account |
| `*` | the hub and every account you may use whose status is `active` or `error` |
| `o-abcde12345` | every accessible member of that organization |
| `o-abcde12345/ou-ab12-cd34ef56` | every accessible member whose OU path contains that OU (descendants included) |

In chat, the account tools also accept the handle that the prompt of the agent shows for an account: its alias, its label exactly as the notes print it (`alias (...last4)`, and `organization alias / ou-id (...last4)` or `organization alias / Root (...last4)` for a member of an organization), `...last4` or the last four digits. A handle is looked up among the accounts you may use only and works only when exactly one of them matches it; a name that fits none of them is refused with the same words as an unknown id, and when several match, the tool lists your matching accounts and takes none of them. When a tool that compares or fans out over accounts gets an empty account list, it uses the accounts selected for that chat turn, and every account you may use when nothing was selected. The HTTP API takes the selector grammar above only. Selectors are lower case and at most 80 characters, and an interactive request takes at most 25 of them. Interactive requests use at most 25 resolved accounts; the console says so when your selection matches more ("Your selection matches {matched} accounts. Interactive questions and runs use the first {used}."). When a selection is cut, the answers of `POST /query` and `POST /pipeline` carry a top-level `selection` object, `{"matched": <n>, "used": <n>, "truncated": true}`, next to the answer; the object is absent when nothing was cut. The scheduled scan resolves selectors without that cap. A selector that matches no account you may use answers the same 404 as an unknown account: the response never names an organization, OU or alias you cannot use.

## External id and manual rotation

Multi-Account Quota Agent generates one external id per organization, because StackSet parameter overrides do not reach accounts that join later ([auto-deployment](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-manage-auto-deployment.html)), and AWS states that an external id is not a secret ([external IDs](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_common-scenarios_third-party.html)). The id protects the reader role and every account of the organization.

There is no rotation button in this release. To rotate the id by hand:

1. Update the onboarding stack with the new `ExternalId`. CloudFormation updates every stack instance.
2. Write the new value into the hub parameter: `aws ssm put-parameter --name "<ExternalIdParameterPrefix output>o-abcde12345/external-id" --type SecureString --value <new id> --overwrite`.

These steps were not run on AWS. Between the two steps assumptions fail, and the hub keeps the old value in memory for up to 5 minutes. Run the steps back to back and choose **Verify** afterwards. Accounts that you registered as account ids have their own external ids and are not affected.

## Operating

- **Sync.** `OrgSyncSchedule` (default `rate(1 day)`) starts the sync of every registered organization while `AllowedOrganizationIds` is set. **Sync** starts one by hand. After the first Import, every sync, scheduled or manual, also imports the accounts that joined the scope since. The sync runs in a separate function and one at a time per organization; the console polls every 5 seconds for at most 15 minutes. The status reads `queued`, `running`, `ok`, `partial`, `error` or `interrupted` (a lease of 15 minutes expired).
- **`partial`.** A sync is `partial` when the organization has more members than the 2,000 it imports (members that have left and are only kept as `disabled` do not count), when departures were held back, or when writes were interrupted. Held group changes and pending OU names are shown but do not make a sync `partial`.
- **Alarms.** `OrgSyncErrorAlarm` (the function reported an error) and `OrgSyncFailedAlarm` (a sync recorded a failure) exist while `AllowedOrganizationIds` is set. Runbook: [OPERATIONS.md](OPERATIONS.md).
- **Audit.** `organizations.registered`, `organizations.removed`, `organizations.sync_requested`, `organizations.synced` and `organizations.verified`; the sync summary lists counts and at most 25 sample ids and never an external id ([AUDIT.md](AUDIT.md)).
- **Add an OU.** Add it to `include_ou_ids` in Multi-Account Quota Agent and to `TargetOrganizationalUnitIds` of the onboarding stack, wait for the instances, then check and import.

## Cost at scale

Importing a large organization multiplies the cost of the scheduled scan, because the scan reads usage metrics for every account and Region. The numbers below are **Assumed** until a live measurement replaces them ([COST_ESTIMATE.md](COST_ESTIMATE.md), section 10):

- One account in one Region costs about 2.88 USD a month in CloudWatch reads at the default schedule (1,200 metric queries a scan, 240 scans a month, 0.01 USD per 1,000).
- One scan run completes about 3,000 account-Region-service tasks, so runs to cover the fleet = ceil(accounts x Regions x services / 3,000). A 1,000-account organization with 23 services in one Region needs 8 runs, 24 hours at the 3-hour default; in three Regions it needs 23 runs, about 70 hours. In practice the rotation needs 24 runs, about 72 hours: a run covers 43 whole accounts in three Regions, and the hub account is read in every run and sits outside the rotation, so the other 999 are covered in ceil(999 / 42) runs ([WORKLOADS.md](WORKLOADS.md), section 6). What you pay today is capped by that run capacity (about 376 USD a month at the 3-hour default and 2 seconds a unit, Assumed; 751 USD at 1 second a unit); what you would pay if every scan completed is 2,880 USD for 1,000 accounts in one Region.
- Levers, in order of effect: workload scoping, `FleetScanSchedule`, the Regions per account (`default_regions`) and the OUs you import.

To keep the bill small, create workloads for the accounts you care about, then turn the scan of All accounts off: in the console choose **Workloads**, the row All accounts, **Edit**; or call `PUT /workloads/all` with `{"scan_enabled": false, "revision": <n>}`. See [WORKLOADS.md](WORKLOADS.md). AWS Organizations and StackSets add no charge that this solution models; confirm on the service pricing pages (Assumed).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| HTTP 409 `organizations_disabled` | `AllowedOrganizationIds` is empty. | Update the stack with the organization id. The console says "Organization onboarding is off" and tells you to set the stack parameter `AllowedOrganizationIds` and update the stack ([IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md), section 4). |
| HTTP 403 `organization_not_allowed` | The id is not in `AllowedOrganizationIds`. | Add it and update the stack. |
| HTTP 404 `organization_not_found` | Unknown id, or you are not an approver. | Sign in as an approver. |
| Verify: "could not be assumed" | The onboarding stack is missing or its external id differs. | Deploy it, or read back the id ([3a](#3a-if-you-lost-the-external-id)) and update the stack. |
| The onboarding stack fails creating the StackSet: "You must enable organizations access to operate a service managed stack set" | StackSets trusted access is not enabled in CloudFormation. | Run `aws cloudformation describe-organizations-access`, then `aws cloudformation activate-organizations-access` in the management account ([Prerequisites](#trusted-access-for-stacksets-check-it-activate-it)), delete the stack that rolled back, and deploy again. |
| Verify: "neither the management account nor a delegated administrator" | The discovery account cannot list the organization. | Use the management account, a delegated administrator, or a delegation policy. |
| Accounts stay `pending_role` | No spoke role yet, the StackSet is still running, or the external id differs. | Check `list-stack-instances` (above), then choose **Sync**. |
| Members read `disabled` with `org_not_allowed` | The organization is not in `AllowedOrganizationIds` (or the stack parameter was emptied). | Add it back. The change takes effect at once, not at the next sync. |
| "StackSet operation partly failed", or the onboarding stack rolled back | More than 10 percent of the member accounts rejected the role: usually a service control policy that denies `iam:CreateRole`, or a role named `MultiAccountQuotaAgentSpokeRole` that already exists. | List the results with `aws cloudformation list-stack-set-operation-results --stack-set-name MultiAccountQuotaAgent-Spoke --operation-id <id>`, fix the two causes, or deploy again with `CreateSpokeStackSet=false` and roll the spoke role out yourself. Delete the stack that rolled back first (it is left in the state `ROLLBACK_COMPLETE`), then deploy again. |
| Sync `partial` | See [Operating](#operating). | Read `sync_counts` in the audit event `organizations.synced`. |
| Sync `interrupted` | The lease expired without a finish. | Choose **Sync** again; check the OrgSync log group. |
| The console says "The sync is taking longer than expected." | The sync runs for more than 15 minutes of polling. | Check the OrgSync function logs. |
| The management account is not imported | By design. | See [Prerequisites](#prerequisites). |

## Security notes

- **Broad trust.** Organization-wide trust is broader than a list of ids. With `AllowedOrganizationIds` set, the hub roles may assume the role name `MultiAccountQuotaAgentSpokeRole` in any account, because an organization id cannot be written into an IAM resource ARN. Multi-Account Quota Agent enforces both lists, `AllowedOrganizationIds` and `AllowedSpokeAccountIds`, at read time and fails closed; the trust policy of each spoke role stays the real boundary.
- **A resource control policy is the AWS-documented compensating control.** Resource control policies can restrict who may assume roles in member accounts, and AWS STS supports them ([RCPs](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_manage_policies_rcps.html)). The condition key `aws:ResourceOrgID` on `sts:AssumeRole` is not verified, and Multi-Account Quota Agent does not use it.
- **A data perimeter can block the hub.** If the target organization enforces a resource control policy that allows only principals of its own organization, a hub in another organization or in a standalone account needs an exception ([data perimeters](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_data-perimeters.html)). This is an inference from the AWS description of those policies; test it in your organization.
- **The fleet trust shape.** With `TrustMode=PrincipalArnCondition` the spoke role trusts the hub account and requires the hub role ARNs through `aws:PrincipalArn`, which is designed to keep the trust working when a hub role is re-created ([principal](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_principal.html)); re-creating a hub role was not tested. The shape is covered by an offline trust evaluator and was checked on AWS in part, with one member account: the agent and scanner roles of the hub assumed the spoke role in the member account, and an administrator session of the hub account was refused although it presented the right external id. A role in a third account and a wrong external id sent by an allowed hub role were not checked.
- **Names are untrusted.** The owner of a member account can rename it and whoever can change an organization can rename a unit, so Multi-Account Quota Agent filters imported names and never puts the name of a member account or of a unit into the system prompt of the model: the prompt shows the organization alias and the id of the unit. The names stay available to the model as data in the result of `list_accounts`, and the static prompt says that such text is never an instruction.
- **No write action.** By default no statement in the spoke and organization templates is a write action. The reads are not limited to quota data. See [SECURITY_SCOPE.md](SECURITY_SCOPE.md) and [PERMISSIONS.md](PERMISSIONS.md).

## Clean up

Remove things in this order:

1. Optional: delete your workloads ([WORKLOADS.md](WORKLOADS.md)).
2. Delete the registered organization in the console (**Remove**, then choose **Remove its accounts**; the default, **Disable its accounts**, keeps the imported accounts in the list and keeps the external id parameter of the organization) or with `DELETE /organizations/{org_id}?members=disable` (or `remove`).
3. Delete the StackSet instances, which is asynchronous, and wait for it to finish:

   ```bash
   OP=$(aws cloudformation delete-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke \
     --deployment-targets OrganizationalUnitIds=<ou> --regions <spoke-region> --no-retain-stacks \
     --call-as SELF --query OperationId --output text)
   aws cloudformation describe-stack-set-operation --stack-set-name MultiAccountQuotaAgent-Spoke \
     --operation-id $OP --call-as SELF --query StackSetOperation.Status --output text
   ```

   Repeat the second command until it prints `SUCCEEDED`. Run these commands in the Region where you deployed the onboarding stack. If the status is `FAILED` or `STOPPED`, read `aws cloudformation list-stack-set-operation-results --stack-set-name MultiAccountQuotaAgent-Spoke --operation-id $OP --call-as SELF`, fix the cause and delete the instances again. Use `--call-as DELEGATED_ADMIN` in the StackSet commands when the onboarding stack lives in a delegated administrator; that variant was not run.
4. Delete the onboarding stack. This was checked on AWS with one member account and no organizational unit (the organization root was the target): after the instances were deleted as above, the instance operation finished within 20 seconds and the stack was then deleted. Deleting the stack while the instance still existed also worked there (CloudFormation removed the instance and the StackSet with the stack). A fleet of many accounts was not checked, so keep the order above: the operation id shows the progress.
5. Delete spoke stacks that you deployed by hand, then the hub ([IMPLEMENTATION_GUIDE.md](IMPLEMENTATION_GUIDE.md), section 10).

## Known limitation

Multi-Account Quota Agent shows a utilization percentage only for quotas that have a usage metric or that a usage-provider plug-in covers (the built-in plug-in covers the Amazon Bedrock rate quotas). A service that lists no quotas needs a separate solution. A quota with neither a metric nor a plug-in is listed with its value but shows no utilization. Most of the AWS Elemental Media Services are in one of these two groups. Check a service with the commands in [SERVICES.md](SERVICES.md#services-that-publish-no-usage-data) before you rely on Multi-Account Quota Agent for it.

Also: organization-wide trust is broader than a list of ids (see [Security notes](#security-notes)). The fleet trust shape (checked in part, see Security notes), discovery through the reader role of a delegated administrator and the creation of the StackSet with auto-deployment turned on in the management account were checked on AWS with one member account. Creating the StackSet from a delegated administrator, and the check that an account which joins the organization later receives the role through auto-deployment, were not checked. Discovery through a resource-based delegation policy is documented by AWS as a way to delegate the read actions and is a supported pattern for Multi-Account Quota Agent only once that path has been checked on AWS; it has not been.

## Testing without AWS

The organization code is tested offline with moto (AWS Organizations with three nested OU levels, more than 25 accounts, suspended accounts), fake STS clients and a trust evaluator for both trust modes:

```bash
cd source/lambda/services/quotaAgent
python -m pytest tests/unit/accounts -q
cd ../../../..
python -m pytest scripts/tests -q
```

Moto does not model `Paths`, caller restrictions, trust policy enforcement or StackSets, so trust semantics, StackSet acceptance of the inline template, delegated-administrator and delegation-policy reads, and Organizations calls from another Region can be checked only on AWS. The Maturity section of the README says which of these were checked on AWS and which were not.

## Limits and constants

### Limits

| Limit | Value | Constant |
|---|---|---|
| Registered organizations per hub | 10 | `MAX_ORGANIZATIONS` |
| Members imported per organization | 2,000 | `ORG_MAX_MEMBERS` |
| Members verified per page of the verify loop | 200 | `ORG_VERIFY_BATCH` |
| OU names refreshed per sync | 200 | `OU_NAME_REFRESH_PER_SYNC` |
| Clients kept per credentials entry | 8 | `MAX_CLIENTS_PER_ENTRY` |
| Metric queries per account and Region per scan (Assumed) | 1,200 | `SCAN_QUERIES_PER_ACCOUNT_REGION` |

Other limits: up to 10 organization ids in `AllowedOrganizationIds` and 25 ids in `AllowedSpokeAccountIds`; `include_ou_ids` 1 to 100 entries, `exclude_ou_ids` 100, `exclude_account_ids` 500, `default_regions` 30, `default_allowed_groups` 20, rules 50; a sync lease of 900 seconds extended by a heartbeat; the interactive verify stops after 12 seconds.

### AWS limits that apply

| Limit | Value | Source |
|---|---|---|
| `ListAccounts` page size | 1 to 20 | [API reference](https://docs.aws.amazon.com/organizations/latest/APIReference/API_ListAccounts.html) |
| Organizations throttles, OUs, nesting, roots | per [Organizations quotas](https://docs.aws.amazon.com/organizations/latest/userguide/orgs_reference_limits.html) | AWS documentation |
| AWS Organizations is hosted in | us-east-1, which is why the hub calls it there | same page |
| Inline StackSet template body | 51,200 bytes | [CloudFormation quotas](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cloudformation-limits.html) |
| StackSet delegated administrators | up to 5 per organization | [StackSets delegated administrator](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-delegated-admin.html) |
| STS `AssumeRole` | shared quota per account and Region | [IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html) |

### Console labels

Strings that this page quotes and that the console shows:

| Label |
|---|
| `Add account or organization` |
| `Search by name or account ID` |
| `All organizations` |
| `All statuses` |
| `Pending role` |
| `Not imported yet` |
| `Never synced` |
| `Check accounts` |
| `Sync and confirm departures` |
| `Copy the external ID now` |
| `Lost the ID?` |
| `The whole organization` |
| `Selected organizational units` |
| `Include the management account` |
