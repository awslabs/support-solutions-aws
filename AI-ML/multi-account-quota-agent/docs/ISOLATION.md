# Isolation: who can see what

Multi-Account Quota Agent serves several signed-in people from one deployment. This page states what separates them, what does
not, and how to test it.

## Boundaries that exist

| Boundary | How it is enforced | How to test it |
|---|---|---|
| Between users' conversations | Server-side session items are keyed `USER#<cognito sub>` / `SESSION#<session id>`. A user can only load or delete the items under their own sub, whatever session id they send. Every chat request builds a new agent from the stored messages; no conversation lives in the Lambda process. | `verify_deployment.py --only sessions` |
| Clear chat | `DELETE /session/{session_id}` removes the caller's item for that id and nothing else. The UI then rotates its session id. | same check (item is gone, other users' items remain, the agent forgets) |
| Between users' runs and events | `GET /pipeline/runs`, `GET /pipeline/status` and `GET /audit/events` return only the caller's own records. Members of the Cognito group `quota-approvers` can read any record. | `--only audit` |
| Daily usage | Requests and tokens are counted per user per day; a user over the cap gets HTTP 429 and nobody else is affected. | `--only limits` |
| Who may change anything | Registering or removing accounts, starting a fleet scan, and quota increase requests require `quota-approvers`. Attempts by others return 403 and are audited as `auth.denied` or `quota.increase_refused`. The exception is `auto_increase` on `POST /pipeline`: from a caller who is not an approver, or while increase requests are off, the run goes ahead as recommend-only and says so in `config.auto_increase_note`. | `--only increase`, `--only auth_denied` |
| Between accounts | A user sees and uses a registered account only if their groups intersect the account's `allowed_groups`; approvers see all registered accounts; everyone can use the hub's own account. An account id that is not registered is refused even if the role exists. The check is made in the tools, not in the prompt. | `--only multi_account` |
| Between the agent and its own records | The agent role can append audit rows but is explicitly denied update and delete. | `--only agent_role_cannot_edit_audit` |
| Imported organization accounts | An account imported from a registered organization is an ordinary registered account: the same `allowed_groups` rule, the same refusal of unregistered ids, the same audit. Only approvers see the organization objects themselves (alias, structure, sync state); everyone else meets an organization only through counts of the accounts they may use, and an organization they cannot use answers the same 404 as one that does not exist. | `--only organizations` |
| Workloads | A workload is a view, not a boundary. It grants no access: a person sees the rows of the accounts they may use and nothing else, and the counts are recomputed from those accounts. A workload they may not see answers the same 404 as one that does not exist. | `--only workloads` |
| What the model is told | The system prompt lists the accounts you may use as `alias (...last4)` up to 20 accounts (a member of an organization as `organization alias / unit id (...last4)`, or `Root`), and summarizes larger sets by organization, naming the largest units by id. Names of imported accounts and of organizational units are untrusted text and never reach the prompt; they stay available to the model as data in the result of `list_accounts`. Tools authorize every call against the registry; the model cannot reach an account by naming it. | `--only compare_accounts_chat` |

Groups come from the Cognito `cognito:groups` claim of the ID token. The API Gateway authorizer validates the
token; the Lambda reads the claims. Token validity is 60 minutes, refresh tokens last 30 days, and revoking a
refresh token ends a session. Create people with `admin-create-user` or your identity provider and add them to
`quota-viewers` or `quota-approvers`.

## Boundaries that do not exist

- **One deployment is one trust domain.** All signed-in users share one user pool, one agent role in the hub
  account and one model quota. Isolation here protects people from each other's sessions and records; it does
  not make the deployment safe to share between unrelated customers or organizations. For that, deploy one
  stack per tenant.
- **Approvers see everything.** An approver can read every user's runs and audit events and every registered
  account. Keep the group small.
- **Registered spoke roles are read-only but broad.** The spoke role can read Service Quotas, CloudWatch
  metrics, a few EC2 and load balancer describes, and CloudTrail lookups in that account. A user allowed to use
  an account can ask the agent about anything those permissions reveal.
- **Organization-wide trust is broader than a list of ids.** With `AllowedOrganizationIds` set, the hub roles may assume
  the role name `MultiAccountQuotaAgentSpokeRole` in any account, because an organization id cannot be written into an IAM
  resource ARN. Multi-Account Quota Agent enforces `AllowedOrganizationIds` and `AllowedSpokeAccountIds` itself, at read time, and fails closed,
  but IAM does not. The trust policy of each spoke role is the boundary.
- **A delegated administrator is broad.** The account whose reader role you register can list every account, name and
  OU of the organization, and a delegated administrator for CloudFormation StackSets can deploy to every account of the
  organization. Whoever controls OU placement controls which accounts Multi-Account Quota Agent may import; a sync never widens the groups
  of an existing account by itself.
- **Changes take a moment to show.** An authorization read (a tool call, a verify, a chat turn) sees a change of
  `allowed_groups` or status within 10 seconds. Listings and workload dashboards read a cached list that can be up to 60
  seconds old per warm container, so a group removed from an account can stay visible in a dashboard for up to a minute.
- **Cached results.** A fleet overview is cached for 5 minutes under a key that includes the set of accounts the
  caller can access, so users with different access never share a cached result.
- **Account ids are not secrets here.** Replies can contain account ids. If your policy treats them as
  sensitive, restrict who is in `allowed_groups`.
- **The model is not a security boundary.** Prompt-attack filtering is on at high strength for input, but
  authorization never depends on what the model says.

## Test it

```bash
python scripts/verify_deployment.py --stack <stack> --region <region> --only isolation --only audit --only limits
```

The suite creates throw-away users, tries to read one user's session as another, reads audit events across
users, pushes one user over the daily cap and deletes the users afterwards. See `scripts/README.md`.
