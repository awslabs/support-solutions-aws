# Multi-account: one hub, many accounts, any organization

One Multi-Account Quota Agent deployment (the **hub**) can read the quotas of many AWS accounts (the **spokes**), in one
organization or several. The hub assumes a read-only role in each registered account. Nothing else is installed
in the spoke, and the hub keeps no standing credentials for it.

There are three ways to add accounts, and you can mix them:

| Way | Use it when | Where |
|---|---|---|
| An account id | You have a few accounts. Register each one and deploy the spoke template in it. | This page |
| An organization id | You have many accounts in an AWS organization. Register the organization once; the hub imports its member accounts and a StackSet rolls the spoke role out to the OUs you choose. | [ORGANIZATIONS.md](ORGANIZATIONS.md) |
| A delegated administrator | The organization already has a delegated administrator for CloudFormation StackSets and you do not want to use the management account. | [ORGANIZATIONS.md](ORGANIZATIONS.md) |

An imported account is an ordinary registered account, so everything below about trust, authorization and attribution applies to it unchanged.

```text
 signed-in user --> API --> agent Lambda (hub)                       spoke account (any organization)
                              |  sts:AssumeRole                      +---------------------------------+
                              |  RoleSessionName = qs-<actor sub>    | MultiAccountQuotaAgentSpokeRole |
                              |  ExternalId from SSM SecureString    |  trust: exact hub role ARN      |
                              +------------------------------------->|  + ExternalId condition         |
                                 temporary credentials, 1 hour       |  read-only permissions          |
                                                                     +---------------------------------+
```

## The trust model

The spoke role trusts two principals, each by its exact ARN: the hub's agent role (`HubAgentRoleArn`, used for chat,
pipeline runs and Verify) and, when you pass `HubScannerRoleArn` (hub stack output `ScannerRoleArn`), the hub's fleet
scanner role. The scheduled fleet scan runs as the scanner role, not the agent role, so a spoke deployed without
`HubScannerRoleArn` answers interactive questions but is skipped by the scheduled scan with `AccessDenied`. The trust policy has two statements. `sts:AssumeRole` requires
`sts:ExternalId` to equal the external id of that account's registration. `sts:TagSession` lets the
hub attach the two session tags `qs-actor` and `qs-correlation` and nothing else; it carries no ExternalId
condition because STS evaluates `sts:ExternalId` only for `AssumeRole` (a condition on it would make every
tagged AssumeRole fail with "not authorized to perform sts:TagSession"), and it grants nothing on its own.
Three things follow:

- **No other principal in the hub account can use the role**, because the principals are the two exact role ARNs
  and not the account.
- **The ExternalId prevents a confused-deputy request.** The hub generates a random value (a UUID in hex) when
  you register an account, shows it once, and stores it as an SSM SecureString at
  `/multi-account-quota-agent/<stack>/accounts/<account id>/external-id`. The spoke's trust policy must carry the same value.
- **Every assumption is attributable.** The hub sets the session name to `qs-` followed by the first 20
  characters of the actor's Cognito `sub` (characters outside `A-Za-z0-9+=,.@-` become `-`), and tags the
  session `qs-actor` (full sub) and `qs-correlation` (the request's correlation id). The spoke's CloudTrail
  therefore names the Multi-Account Quota Agent user for every call.

Permissions of the spoke role (read-only with respect to your resources): `servicequotas:Get*` and `List*`,
`cloudwatch:GetMetricData`, `GetMetricStatistics`, `ListMetrics`, the CloudWatch Logs query actions
`logs:DescribeLogGroups`, `StartQuery`, `GetQueryResults` and `StopQuery` (throttle-event queries; they start and stop
queries but create or change no resource), the ten named `ec2` Describe actions the what-if tool needs
(`DescribeInstances`, `DescribeInstanceTypes`, `DescribeVolumes`, `DescribeVpcs`, `DescribeSubnets`,
`DescribeSecurityGroups`, `DescribeNetworkInterfaces`, `DescribeAddresses`, `DescribeNatGateways` and
`DescribeInternetGateways`; see `ResourceCountsForWhatIf` in [PERMISSIONS.md](PERMISSIONS.md)),
`elasticloadbalancing:Describe*`, `cloudtrail:LookupEvents`, and, when `EnableTrustedAdvisor` is true (default),
`support:DescribeTrustedAdvisorChecks` and `DescribeTrustedAdvisorCheckResult`. The permission to request quota
increases is present only if you set `AllowIncreaseRequests=true` (default false). With it, the role may request
increases only for quotas of its own account and only in the Regions of `IncreaseRegions` (the Region of the stack when
it is empty), so list every Region that you registered for the account. The template is
`spoke/multi-account-quota-agent-spoke.template.yaml`; read it before you deploy it.

**Trust modes.** The spoke template has a parameter `TrustMode`. `RoleArn` (the default) trusts the two hub roles by exact ARN, as described above. `PrincipalArnCondition` trusts the hub account and requires the hub role ARNs through `aws:PrincipalArn`, which does not turn the ARN into a role id the way an exact `Principal` does; use it for fleets. AWS saves an exact role ARN in a `Principal` as an immutable role id, so when the hub role is deleted and created again every spoke that named it must be edited, while a condition on `aws:PrincipalArn` is not converted ([principal](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_elements_principal.html)). The organization template always uses `PrincipalArnCondition`. This shape is covered by an offline trust evaluator and was checked on AWS in part, with one hub account and one member account whose spoke role the organization template created ([ORGANIZATIONS.md](ORGANIZATIONS.md), Security notes, says what ran). That the trust keeps working after a hub role is re-created follows from the AWS documentation linked above and was not tested.

The hub's agent role may call `sts:AssumeRole` and `sts:TagSession` on `arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole`
(set the stack parameter `AllowedSpokeAccountIds`, at most 25 ids, to narrow this to a list of accounts; when `AllowedOrganizationIds` is set the role-name wildcard applies and Multi-Account Quota Agent enforces both lists itself), read the
SSM parameters under `/multi-account-quota-agent/<stack>/` and write or delete only the ones under `/multi-account-quota-agent/<stack>/accounts/`.

## Register an account

1. **Register in the hub.** In the UI choose **Accounts**, then **Add account or organization**, enter the 12-digit
   account id, then an alias, the Regions to read and the Cognito groups that may use the account, and choose **Register
   account**. (Approvers only. API: `PUT /accounts/{account_id}` with `alias`, `regions`, `allowed_groups`.)
   The response shows the **external id once** and a ready-made deploy command. Copy it now: it is not shown
   again.
2. **Deploy the role in the spoke** with one of the three paths below, using that external id.
3. **Verify.** Choose **Verify** on the account's row (API: `POST /accounts/{account_id}/verify`). The hub
   assumes the role, calls `sts:GetCallerIdentity` and lists one Service Quotas service. The status becomes
   `active`, or `error` with the reason.

Removing the account (**Remove**, or `DELETE /accounts/{account_id}`) deletes the SSM parameter, so the hub can
no longer assume the role even if the role still exists. Delete the spoke stack as well.

## Three ways to deploy the spoke

Parameters of the template: `HubAccountId`, `HubAgentRoleArn` (the stack output `AgentRoleArn` of the hub's agent role),
`HubScannerRoleArn` (the stack output `ScannerRoleArn`; required for the scheduled fleet scan, and the scan skips the
account when it is left empty), `ExternalId`, `SpokeRoleName` (default `MultiAccountQuotaAgentSpokeRole`; keep it, the hub policy names it),
`AllowIncreaseRequests` (default `false`), `IncreaseRegions` (comma-separated Regions in which the increase permission applies when `AllowIncreaseRequests` is `true`; the stack Region when empty), `EnableTrustedAdvisor` (default `true`), `TrustMode` (`RoleArn` by default, or `PrincipalArnCondition` for fleets), `EnableLogsInsights` and `EnableCloudTrailLookup` (both `true` by default; they switch the `ThrottleEventQueries` and `CloudTrailLookup` statements, and the organization template passes `false` unless you ask for diagnostic reads).

### 1. One account: `aws cloudformation deploy`

Run in the spoke account:

```bash
aws cloudformation deploy \
  --stack-name multi-account-quota-agent-spoke \
  --template-file spoke/multi-account-quota-agent-spoke.template.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
      HubAccountId=<hub account id> \
      HubAgentRoleArn=<hub agent role ARN> \
      HubScannerRoleArn=<hub scanner role ARN, stack output ScannerRoleArn> \
      ExternalId=<external id shown at registration>
```

The registration response contains this command with your values filled in, including `HubScannerRoleArn`. Run it from the root of the solution (the folder that holds `package.json`), where the command finds `spoke/multi-account-quota-agent-spoke.template.yaml`. When the hub parameter `SpokeTemplateUrl` is set, the command first downloads the template into the current folder, and it runs from any folder that you can write to.

### 2. Many accounts: a StackSet

Use a StackSet when you have more than a handful of accounts. Create it in the account that administers your
StackSets.

**An organization (service-managed permissions).** Activate trusted access for CloudFormation StackSets once, in the
management account: `aws cloudformation describe-organizations-access` must print `ENABLED`, and
`aws cloudformation activate-organizations-access` switches it on and creates a service-linked role. Trust the answer of
CloudFormation, not the list of AWS Organizations. `aws cloudformation deactivate-organizations-access` is refused while an
account is registered as a delegated administrator for StackSets; the details are in
[ORGANIZATIONS.md](ORGANIZATIONS.md#trusted-access-for-stacksets-check-it-activate-it). Then deploy to organizational units:

```bash
aws cloudformation create-stack-set --stack-set-name multi-account-quota-agent-spoke \
  --template-body file://spoke/multi-account-quota-agent-spoke.template.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --permission-model SERVICE_MANAGED --auto-deployment Enabled=true,RetainStacksOnAccountRemoval=false \
  --parameters ParameterKey=HubAccountId,ParameterValue=<hub account id> \
               ParameterKey=HubAgentRoleArn,ParameterValue=<hub agent role ARN> \
               ParameterKey=HubScannerRoleArn,ParameterValue=<hub scanner role ARN> \
               ParameterKey=ExternalId,ParameterValue=<external id>

aws cloudformation create-stack-instances --stack-set-name multi-account-quota-agent-spoke \
  --deployment-targets OrganizationalUnitIds=<ou-id> --regions <one Region>
```

The role is global, so deploy to one Region per account. New accounts that join the OU receive the role
automatically (auto-deployment).

**Accounts that are not in your organization, or several organizations (self-managed permissions).** Create
the administration role in the StackSet administrator account and an execution role in each target account (the
CloudFormation documentation lists the templates), then target account ids:

```bash
aws cloudformation create-stack-set --stack-set-name multi-account-quota-agent-spoke \
  --template-body file://spoke/multi-account-quota-agent-spoke.template.yaml --capabilities CAPABILITY_NAMED_IAM \
  --permission-model SELF_MANAGED --parameters <same parameters as above>

aws cloudformation create-stack-instances --stack-set-name multi-account-quota-agent-spoke \
  --accounts <account id> <another account id> --regions <one Region>
```

For several organizations, run one StackSet per organization (or one self-managed StackSet that lists the
accounts of all of them). The trust between hub and spoke is a direct role trust, so the organizations need no
relationship with each other.

**The external id per account.** The hub generates one external id per registered account. A StackSet takes one
value for `ExternalId`, so give each account its own value with a parameter override on its stack instance
(`create-stack-instances --accounts <id> --parameter-overrides ParameterKey=ExternalId,ParameterValue=<id's value>`),
or accept one shared external id per StackSet if one team operates the hub and all the spokes. Overridden parameter values apply only to accounts that are in the target OUs at that
moment; accounts that join later receive the default values ([auto-deployment](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/stacksets-orgs-manage-auto-deployment.html)).
For an organization, use the onboarding template instead: it uses one external id for the whole organization, which AWS does not treat as a secret ([ORGANIZATIONS.md](ORGANIZATIONS.md)).

### 3. The console

In the spoke account open CloudFormation, **Create stack**, **With new resources**, upload
`spoke/multi-account-quota-agent-spoke.template.yaml` (or paste the `SPOKE_TEMPLATE_URL` the hub shows), enter the parameters,
acknowledge that the stack creates an IAM role, and create it. The output `SpokeRoleArn` is the role the hub will
assume.

### Try it in one account

Deploying the hub with CDK context `deploySpokeDemo=true` also creates `<stack>-spoke-demo`, the same template in the
hub account, so you can register the hub's own account and prove the assume-role path without a second account.
The stack needs an external id when it is deployed. Choose one and give the same value to the verification script,
which registers the account with it:

```bash
EXT=$(openssl rand -hex 16)
cd source/resources
npx cdk deploy --all --context stackName=<stack> --context deploySpokeDemo=true --context spokeExternalId=$EXT
python ../../scripts/verify_deployment.py --stack <stack> --region <region> --spoke-external-id $EXT
```

`ExternalId` is a `NoEcho` parameter of the demo stack whose default is `$EXT` (the default is visible in the
synthesized template, unlike a spoke you deploy yourself). If the hub cannot register the id you chose, the script
reads the id the hub generated and updates the parameter with a stack update instead (`--no-update-spoke` forbids
that). This is for demonstrations; the real use is other accounts. The script checks only this same-account demo spoke (`--spoke-role-arn` must name a role in the hub account); check a spoke in another account with **Verify**, as described above.

The role the spoke template creates is always named `MultiAccountQuotaAgentSpokeRole`, and an IAM role name is unique in the account. The demo stack therefore cannot be deployed next to another Multi-Account Quota Agent stack, or another stack that creates `MultiAccountQuotaAgentSpokeRole`, in the same account: the second deployment fails with an "already exists" error. Use a second account for that, or remove the other stack first. Destroy the demo with the hub: `npm run destroy -- --all -c stackName=<stack> -c deploySpokeDemo=true -c spokeExternalId=$EXT` from the root of the solution (the folder that holds `package.json`).

Once the demo stack exists, repeat `--all`, `--context deploySpokeDemo=true` and `--context spokeExternalId=...` on every later deploy of the hub, and qualify each `--parameters` with the stack it belongs to (`<stack>:Name=Value`). The demo stack imports two outputs of the hub stack, and CloudFormation does not allow a change to an output that another stack imports ([exported outputs](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-cfn-stack-exports.html)). The [implementation guide](IMPLEMENTATION_GUIDE.md), section 5, has the full command.

## Authorization

| Who | Sees and uses |
|---|---|
| Member of `quota-approvers` | every registered account; may register, verify and remove accounts, and start fleet scans |
| Anyone else | the hub's own account, plus registered accounts whose `allowed_groups` intersect their Cognito groups |
| Nobody | an account id that is not registered, even if a role with the right name exists there |

The Regions a user may read in an account are those registered for it; the tools refuse others. Authorization
happens in the tools through the client factory on every call; the model is told which accounts the caller can
use (as `alias (...last4)`) only so it can route questions; a tool accepts that label, the alias, `...last4` or the last four digits as the name of an account, if exactly one account the caller may use matches (a name that fits none of them is refused like an unknown id, and several matches are refused with the labels of the candidates). Every registry change and every first assumption
of a role per cache fill is audited (`accounts.*`, `account.assume_role`). See `docs/ISOLATION.md`.

## Where the actor shows up in CloudTrail

In the spoke account, a role session looks like
`arn:aws:sts::<spoke account>:assumed-role/MultiAccountQuotaAgentSpokeRole/qs-<first 20 characters of the actor's sub>`.
Find the assumption and the calls made in it:

```bash
aws cloudtrail lookup-events --lookup-attributes AttributeKey=EventName,AttributeValue=AssumeRole \
  --query "Events[?contains(CloudTrailEvent, 'qs-<sub prefix>')].CloudTrailEvent"
aws cloudtrail lookup-events --lookup-attributes AttributeKey=Username,AttributeValue=qs-<sub prefix>
```

The `AssumeRole` record's `requestParameters.tags` carry `qs-actor` and `qs-correlation`. Map the sub to a
person with the hub's audit table (`actor_email`) or `aws cognito-idp list-users --filter 'sub = "<sub>"'`. Event
history can lag by up to 15 minutes. `scripts/verify_deployment.py --only cloudtrail_actor` checks this path.

## Limits

- An interactive request (chat, `compare_accounts`, `fleet_overview`, the pipeline) uses at most 25 resolved accounts. The chat tools fan out with 8 workers; the pipeline reads up to 4 account-Region targets at once and 6 services within a target. Each call has a timeout. You can name explicit account ids (at most 25) or selectors: `*`, an organization id, or an organization id with an OU, which the hub expands to the accounts you may use and the console reports when the match is larger than 25. The scheduled scan has no such cap.
  Slow or failing accounts are reported as partial results with their error, not as a failure of the whole call.
- Temporary credentials last one hour and are cached in the Lambda process per account and actor until five
  minutes before expiry (128 entries). A role you change takes effect for new sessions only.
- An API call must finish within 29 seconds. A broad scan across many accounts and Regions belongs to the
  scheduled fleet scan, not to an interactive question.
- Service Quotas, CloudWatch and the Support API throttle per account; the clients retry with backoff. The
  Trusted Advisor checks need a support plan that allows the AWS Support API and are served from `us-east-1`, which does not need to be one of the account's registered Regions.
- Read-only by design: the hub cannot create or change resources in a spoke. The increase permission is present
  only if you deploy the spoke with `AllowIncreaseRequests=true`, and the hub still requires approver rights,
  confirmation and an audit event first. With it, the role may request increases only for quotas of its own account and
  only in the Regions of `IncreaseRegions` (the Region of the stack when it is empty), so list every Region that you
  registered for the account.
- Cost: the spoke role is free. Each scanned account adds CloudWatch read charges (see [COST_ESTIMATE.md](COST_ESTIMATE.md), section 10, for fleets).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Verify returns `AccessDenied` on assume role | trust policy does not name the hub's current agent role ARN, or the ExternalId differs | redeploy the spoke with the hub's `HubAgentRoleArn` and the external id from the registration; if the hub stack was replaced, its role ARN changed |
| Chat and Verify work, but the scheduled fleet scan reports `AccessDenied` for the account | the spoke was deployed without `HubScannerRoleArn`, so only the agent role is trusted | redeploy the spoke with `HubScannerRoleArn` set to the hub's `ScannerRoleArn` output |
| Works for approvers, not for a user | the user's groups do not intersect `allowed_groups` | add the group to the account (register again, or update the entry) |
| `NoSuchEntity` | the role does not exist or has another name | deploy the template with `SpokeRoleName` left at its default |
| The spoke demo, or a second spoke stack, fails with "already exists" for `MultiAccountQuotaAgentSpokeRole` | the role name is global to the account, so one account holds one spoke role | deploy the demo in an account that has no other Multi-Account Quota Agent stack, or delete the other stack first |
| Fails only in some Regions | the Region is not in the account's `regions`, or not enabled in the account | add the Region to the registration; enable it in the account |
| An organization blocks assumption | a service control policy denies `sts:AssumeRole` or the hub principal | allow it for `MultiAccountQuotaAgentSpokeRole` and the hub role ARN |
| Registration returned no external id | the account was already registered | remove it and register again; the id is generated only at registration |
| Status `error` after working | the role or trust policy changed in the spoke | Verify again; the reason is in the response and in `accounts.verified` events |
| An imported account shows `pending_role` | the spoke role is not there yet (the StackSet is still running, or the account is outside the target OUs) or the external id differs | wait for the StackSet instances to be `CURRENT`, then choose **Sync**; see [ORGANIZATIONS.md](ORGANIZATIONS.md) |
| Registering an account answers 403 `account_not_allowed` | organizations are enabled, `AllowedSpokeAccountIds` is set, and the id is neither listed nor a member of an allowed organization | add the id to the parameter or register the organization |
| An imported account reads `disabled` | the account left the organization or its OU, is suspended, or its organization is no longer in `AllowedOrganizationIds` | see the status table in [ORGANIZATIONS.md](ORGANIZATIONS.md) |
| CloudTrail shows no `qs-` session | CloudTrail lag, or the tools used the hub's own credentials because the account is the hub | wait up to 15 minutes; use a real second account for attribution tests |
