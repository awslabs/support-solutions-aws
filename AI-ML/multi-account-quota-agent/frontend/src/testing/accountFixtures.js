// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Fixtures for the accounts and organizations tests: API-shaped accounts, a large registry, an OrgView and the account summary.
export const ORG = 'o-abcde12345';
export const OU_PROD = 'ou-ab12-11111111';
export const OU_DEV = 'ou-ab12-22222222';

export const HUB_RAW = { account_id: 'self', alias: 'This account', is_hub: true, status: 'active', regions: ['us-east-1'] };

// 12-digit id number n.
export const accountId = (n) => String(100000000000 + n);

// n accounts of the API shape, alphabetical by alias, optionally members of an organization.
export function rawAccounts(n, { start = 1, org = '', status = 'active', ou = OU_PROD } = {}) {
  return Array.from({ length: n }, (_, i) => {
    const number = start + i;
    const raw = {
      account_id: accountId(number),
      alias: `Account ${String(number).padStart(4, '0')}`,
      status,
      regions: ['us-east-1'],
      last_verified_at: '2026-10-09T08:00:00Z',
    };
    return org ? { ...raw, source: 'org', org_id: org, ou_id: ou, ou_path: [ou], org_state: 'ACTIVE' } : raw;
  });
}

export const SUMMARY_RAW = {
  total: 3,
  standalone: 1,
  organizations: [
    {
      org_id: ORG,
      alias: 'Acme',
      accounts: 2,
      by_status: { active: 1, pending_role: 1, disabled: 0, error: 0 },
      ous: [
        { ou_id: OU_PROD, name: 'Production', accounts: 1 },
        { ou_id: OU_DEV, name: 'Development', accounts: 1 },
      ],
    },
  ],
};

// An OrgView as the API answers it; overrides replace whole top-level keys, `sync` and `counts` are merged.
export function rawOrganization({ sync = {}, counts = {}, ...overrides } = {}) {
  return {
    org_id: ORG,
    alias: 'Acme',
    discovery: { account_id: '111122223333', role_arn: 'arn:aws:iam::111122223333:role/MultiAccountQuotaAgentOrgReaderRole', kind: 'role', is_management_account: true, management_account_id: '111122223333' },
    scope: { include_ou_ids: [OU_PROD], exclude_ou_ids: [], exclude_account_ids: [], include_management_account: false },
    defaults: { regions: ['us-east-1'], allowed_groups: ['platform-team'] },
    rules: [{ ou_id: OU_PROD, allowed_groups: ['payments'], regions: ['eu-west-1'] }],
    sync: { enabled: true, import_confirmed: true, status: 'ok', sync_id: 'sync-1', phase: 'done', started_at: '2026-10-13T08:00:00Z', finished_at: '2026-10-13T08:05:00Z', last_ok_at: '2026-10-13T08:05:00Z', dry_run: false, error: '', ...sync },
    counts: { listed: 12, in_scope: 10, imported: 10, active: 7, pending_role: 3, disabled: 0, error: 0, departed: 0, departures_held: 0, excluded: 2, ous: 4, groups_widening_held: 0, estimated_queries_per_full_scan: 12000, ...counts },
    created_at: '2026-10-12T08:00:00Z',
    updated_at: '2026-10-13T08:05:00Z',
    ...overrides,
  };
}
