// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  ALL_ACCOUNTS,
  SELECT_ALL,
  accountIndex,
  accountLabelById,
  buildOrganizationBody,
  classifyTarget,
  departuresHeld,
  dryRunSummary,
  EMPTY_ORGANIZATION_FORM,
  filterRunByAccounts,
  importCount,
  isOrgId,
  isOuPath,
  isSelector,
  isSyncActive,
  loadSelection,
  normalizeAccount,
  normalizeAccountSummary,
  normalizeAccounts,
  normalizeAccountsPage,
  normalizeOrganization,
  normalizeOrganizations,
  normalizeSelectionNote,
  organizationToForm,
  quotaAccountId,
  quotaAccountLabel,
  requestSelectors,
  rowsToRules,
  rulesToRows,
  saveSelection,
  selectionFromSelectors,
  selectionNoteOf,
  selectorLabel,
  spansSeveralAccounts,
  summarizeByAccount,
  syncState,
  validateOrganization,
  validateRules,
} from '../accounts';
import { ORG, OU_DEV, OU_PROD, SUMMARY_RAW, accountId, rawAccounts, rawOrganization } from '../../testing/accountFixtures';

const memory = () => {
  const data = new Map();
  return { getItem: (k) => (data.has(k) ? data.get(k) : null), setItem: (k, v) => data.set(k, v), removeItem: (k) => data.delete(k) };
};

describe('the selection grammar', () => {
  test('accepts the hub, everything, an account, an organization and an OU path', () => {
    [SELECT_ALL, 'self', accountId(1), ORG, `${ORG}/${OU_PROD}`].forEach((value) => expect(isSelector(value)).toBe(true));
  });

  test('rejects a root id, a bare OU id, upper case, spaces, a short id and anything over 80 characters', () => {
    ['', 'r-ab12', OU_PROD, 'O-ABCDE12345', `${ORG} `, 'o-short', '1234', `${ORG}/${OU_PROD.toUpperCase()}`, `o-${'a'.repeat(79)}`, null, 12].forEach((value) =>
      expect(isSelector(value)).toBe(false)
    );
    expect(isOrgId(ORG)).toBe(true);
    expect(isOuPath(`${ORG}/${OU_PROD}`)).toBe(true);
    expect(isOuPath(OU_PROD)).toBe(false);
  });

  test('classifyTarget sends 12 digits to the account wizard, o- ids to the organization wizard and refuses the rest', () => {
    expect(classifyTarget(` ${accountId(7)} `)).toEqual({ kind: 'account', id: accountId(7), error: '' });
    expect(classifyTarget(ORG)).toEqual({ kind: 'organization', id: ORG, error: '' });
    expect(classifyTarget('ou-ab12-11111111').error).toBe('Enter a 12-digit account ID or an organization ID that starts with o-.');
    expect(classifyTarget('').kind).toBe('');
  });
});

describe('selection as selectors', () => {
  test('all is the default and is requested as the wildcard', () => {
    expect(requestSelectors(ALL_ACCOUNTS)).toEqual(['*']);
    expect(requestSelectors({ mode: 'some', selectors: [ORG, accountId(1)] })).toEqual([ORG, accountId(1)]);
    expect(requestSelectors({ mode: 'some', selectors: [] })).toEqual(['*']);
  });

  test('choosing the wildcard, or nothing, is stored as all; invalid and repeated selectors drop out; the cap is 25', () => {
    expect(selectionFromSelectors(['*', ORG])).toBe(ALL_ACCOUNTS);
    expect(selectionFromSelectors([])).toBe(ALL_ACCOUNTS);
    expect(selectionFromSelectors(['bad', ORG, ORG])).toEqual({ mode: 'some', selectors: [ORG] });
    const many = Array.from({ length: 30 }, (_, i) => accountId(i + 1));
    expect(selectionFromSelectors(many).selectors).toHaveLength(25);
  });

  test('a stored selection survives a reload, and the earlier form with ids is mapped to selectors', () => {
    const store = memory();
    saveSelection('u-1', { mode: 'some', selectors: [ORG, `${ORG}/${OU_DEV}`] }, store);
    expect(loadSelection('u-1', store)).toEqual({ mode: 'some', selectors: [ORG, `${ORG}/${OU_DEV}`] });
    store.setItem('qs_accounts_u-2', JSON.stringify({ mode: 'some', ids: ['self', accountId(2), 'not-an-id'] }));
    expect(loadSelection('u-2', store)).toEqual({ mode: 'some', selectors: ['self', accountId(2)] });
  });

  test('labels: the wildcard, the hub, an account, an organization alias and "alias / OU name"', () => {
    const summary = normalizeAccountSummary(SUMMARY_RAW);
    const lookup = (id) => (id === accountId(1) ? normalizeAccount(rawAccounts(1)[0]) : null);
    expect(selectorLabel('*', { summary })).toBe('All accessible accounts');
    expect(selectorLabel('self', { summary })).toBe('This account');
    expect(selectorLabel(accountId(1), { summary, lookup })).toBe('Account 0001 (…0001)');
    expect(selectorLabel(accountId(9), { summary, lookup })).toBe('Account …0009');
    expect(selectorLabel(ORG, { summary })).toBe('Acme');
    expect(selectorLabel(`${ORG}/${OU_PROD}`, { summary })).toBe('Acme / Production');
    expect(selectorLabel('o-zzzzzzzzzz', { summary })).toBe('o-zzzzzzzzzz');
  });
});

describe('accounts of an organization', () => {
  test('keep the organization, OU path and state; pending_role is a status of its own; a page keeps the server order and the total', () => {
    const [member] = normalizeAccounts({ accounts: [{ account_id: accountId(1), alias: 'Member', status: 'pending_role', source: 'org', org_id: ORG, ou_id: OU_PROD, ou_path: [OU_PROD], org_state: 'ACTIVE', last_error: 'x' }] });
    expect(member).toMatchObject({ status: 'pending_role', source: 'org', orgId: ORG, ouId: OU_PROD, ouPath: [OU_PROD], orgState: 'ACTIVE', lastError: 'x' });
    expect(normalizeAccount({ account_id: accountId(2) })).toMatchObject({ source: '', orgId: '', ouPath: [] });

    const page = normalizeAccountsPage({ accounts: [{ account_id: accountId(2), alias: 'b' }, { account_id: 'self', is_hub: true }, { account_id: accountId(1), alias: 'a' }], total: 900, next_token: 'tok' });
    expect(page.accounts.map((a) => a.id)).toEqual([accountId(2), 'self', accountId(1)]);
    expect(page).toMatchObject({ total: 900, nextToken: 'tok' });
    expect(normalizeAccountsPage({ accounts: [{ account_id: accountId(1) }] })).toMatchObject({ total: 1, nextToken: '' });
  });

  test('the summary lists organizations with their status counts and top OUs, and drops entries without an id', () => {
    const summary = normalizeAccountSummary({ ...SUMMARY_RAW, organizations: [...SUMMARY_RAW.organizations, { alias: 'no id' }] });
    expect(summary).toEqual({
      total: 3,
      standalone: 1,
      organizations: [
        {
          orgId: ORG,
          alias: 'Acme',
          accounts: 2,
          byStatus: { active: 1, pendingRole: 1, disabled: 0, error: 0 },
          ous: [
            { ouId: OU_PROD, name: 'Production', accounts: 1 },
            { ouId: OU_DEV, name: 'Development', accounts: 1 },
          ],
        },
      ],
    });
  });
});

describe('results over a Map of accounts', () => {
  const registry = normalizeAccounts({ accounts: [{ account_id: 'self', is_hub: true }, ...rawAccounts(3)] });
  const quotas = [
    { account_id: accountId(1), status: 'ERROR', utilization_pct: 90, quota_name: 'a', region: 'us-east-1' },
    { account_id: accountId(2), status: 'WARN', utilization_pct: 85, quota_name: 'b', region: 'us-east-1' },
    { account_id: accountId(500), account_alias: 'Outside the sample', status: 'WATCH', utilization_pct: 65, quota_name: 'c', region: 'eu-west-1' },
    { status: 'WATCH', utilization_pct: 61, quota_name: 'd' },
  ];

  test('give the same answers as an array', () => {
    const map = accountIndex(registry);
    expect(map).toBeInstanceOf(Map);
    expect(summarizeByAccount(quotas, map)).toEqual(summarizeByAccount(quotas, registry));
    expect(quotaAccountId({}, map)).toBe('self');
    expect(quotaAccountId({ account_id: accountId(1) }, map)).toBe(accountId(1));
    expect(spansSeveralAccounts(quotas, map)).toBe(true);
    expect(accountLabelById(map, accountId(1))).toBe('Account 0001 (…0001)');
    const run = { steps: { detect: { quotas, quotas_found: 4 } } };
    expect(filterRunByAccounts(run, [accountId(1)], map).steps.detect.quotas).toHaveLength(1);
  });

  test('a Map whose hub has a 12-digit id still finds the hub for quotas without an account', () => {
    const legacy = new Map([[accountId(9), { id: accountId(9), alias: 'Hub', isHub: true, status: 'active', regions: [] }]]);
    expect(quotaAccountId({}, legacy)).toBe(accountId(9));
  });

  test('an account outside the sample is named by the alias the run reported, else by its last four digits', () => {
    const map = accountIndex(registry);
    expect(quotaAccountLabel(quotas[2], map)).toBe('Outside the sample (…0500)'.replace('0500', accountId(500).slice(-4)));
    expect(quotaAccountLabel({ account_id: accountId(600) }, map)).toBe(`Account …${accountId(600).slice(-4)}`);
    expect(quotaAccountLabel(quotas[0], map)).toBe('Account 0001 (…0001)');
  });

  test('a thousand accounts are grouped without a quadratic scan', () => {
    const many = normalizeAccounts({ accounts: rawAccounts(1000) });
    const lots = many.map((account) => ({ account_id: account.id, status: 'WARN', utilization_pct: 80, quota_name: 'q' }));
    const find = jest.spyOn(Array.prototype, 'find');
    const rows = summarizeByAccount(lots, accountIndex(many));
    const calls = find.mock.calls.length;
    find.mockRestore();
    expect(rows).toHaveLength(1000);
    expect(calls).toBeLessThan(20);
  });
});

describe('a truncated selection note', () => {
  test('is read from the answer or from its config, and only when truncated', () => {
    const note = { matched: 40, used: 25, truncated: true };
    expect(normalizeSelectionNote(note)).toEqual(note);
    expect(selectionNoteOf({ selection: note })).toEqual(note);
    expect(selectionNoteOf({ config: { selection: note } })).toEqual(note);
    expect(selectionNoteOf({ config: { selection: { matched: 4, used: 4, truncated: false } } })).toBeNull();
    expect(selectionNoteOf({ selection: { truncated: true } })).toBeNull();
    expect(selectionNoteOf(null)).toBeNull();
  });
});

describe('organizations', () => {
  test('an OrgView is normalized to camel case with the sync, the counts and the rules', () => {
    const org = normalizeOrganization(rawOrganization());
    expect(org).toMatchObject({
      orgId: ORG,
      alias: 'Acme',
      discovery: { accountId: '111122223333', kind: 'role', isManagementAccount: true },
      scope: { includeOuIds: [OU_PROD], includeManagementAccount: false },
      defaults: { regions: ['us-east-1'], allowedGroups: ['platform-team'] },
      rules: [{ ouId: OU_PROD, allowedGroups: ['payments'], regions: ['eu-west-1'] }],
      sync: { enabled: true, importConfirmed: true, status: 'ok', phase: 'done', dryRun: false },
      counts: { inScope: 10, imported: 10, active: 7, pendingRole: 3, groupsWideningHeld: 0, estimatedQueriesPerFullScan: 12000, ous: 4 },
    });
    expect(org.raw.org_id).toBe(ORG);
    expect(normalizeOrganization({ alias: 'no id' })).toBeNull();
    expect(normalizeOrganization(null)).toBeNull();
  });

  test('a rule that leaves a field out keeps null, which is not the same as an empty list', () => {
    const org = normalizeOrganization(rawOrganization({ rules: [{ ou_id: OU_PROD, allowed_groups: [] }, { ou_id: OU_DEV, regions: ['eu-west-1'] }] }));
    expect(org.rules).toEqual([
      { ouId: OU_PROD, allowedGroups: [], regions: null },
      { ouId: OU_DEV, allowedGroups: null, regions: ['eu-west-1'] },
    ]);
    expect(rulesToRows(org.rules)).toEqual([
      { ouId: OU_PROD, groups: 'none', regions: '' },
      { ouId: OU_DEV, groups: '', regions: 'eu-west-1' },
    ]);
    expect(rowsToRules(rulesToRows(org.rules))).toEqual([{ ou_id: OU_PROD, allowed_groups: [] }, { ou_id: OU_DEV, regions: ['eu-west-1'] }]);
  });

  test('the list answer carries enabled and the limit', () => {
    expect(normalizeOrganizations({ organizations: [rawOrganization(), null], enabled: true, limit: 10 })).toMatchObject({ enabled: true, limit: 10 });
    expect(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true }).organizations).toHaveLength(1);
  });

  const stateOf = (sync) => syncState(normalizeOrganization(rawOrganization({ sync })));

  test('the sync chip has a state for never synced, not imported yet, queued, running, ok, partial, error and interrupted', () => {
    expect(stateOf({ status: '' })).toBe('never');
    expect(stateOf({ status: 'ok', import_confirmed: false, dry_run: true })).toBe('not_imported');
    expect(stateOf({ status: 'partial', import_confirmed: false })).toBe('not_imported');
    expect(stateOf({ status: 'queued' })).toBe('queued');
    expect(stateOf({ status: 'running' })).toBe('running');
    expect(stateOf({ status: 'ok' })).toBe('ok');
    expect(stateOf({ status: 'partial' })).toBe('partial');
    expect(stateOf({ status: 'error' })).toBe('error');
    expect(stateOf({ status: 'interrupted' })).toBe('interrupted');
  });

  test('a sync is active while queued or running', () => {
    expect(isSyncActive(normalizeOrganization(rawOrganization({ sync: { status: 'running' } })))).toBe(true);
    expect(isSyncActive(normalizeOrganization(rawOrganization()))).toBe(false);
  });

  describe('held departures', () => {
    const TEXT = 'Departures held back: the listing is much smaller than the known members. Run Sync again with confirmation if this is expected.';

    test('counts.departures_held decides: a count above 0 holds, 0 does not, whatever the text says', () => {
      expect(normalizeOrganization(rawOrganization({ counts: { departures_held: 20 } })).counts.departuresHeld).toBe(20);
      expect(departuresHeld(normalizeOrganization(rawOrganization({ counts: { departures_held: 20 } })))).toBe(true);
      expect(departuresHeld(normalizeOrganization(rawOrganization({ counts: { departures_held: 20 }, sync: { status: 'partial', error: 'The message was reworded.' } })))).toBe(true);
      expect(departuresHeld(normalizeOrganization(rawOrganization()))).toBe(false);
      // A stale message with a zero count (a later sync confirmed the departures) does not raise the alert.
      expect(departuresHeld(normalizeOrganization(rawOrganization({ counts: { departures_held: 0 }, sync: { status: 'partial', error: TEXT } })))).toBe(false);
    });

    test('the text of the sync error is only a fallback for an API that sends no count', () => {
      const raw = rawOrganization({ sync: { status: 'partial', error: TEXT } });
      delete raw.counts.departures_held;
      const held = normalizeOrganization(raw);
      expect(held.counts.departuresHeld).toBeNull();
      expect(departuresHeld(held)).toBe(true);
      const quiet = rawOrganization();
      delete quiet.counts.departures_held;
      expect(departuresHeld(normalizeOrganization(quiet))).toBe(false);
      expect(departuresHeld(null)).toBe(false);
    });
  });

  test('the dry run text carries the counts, the Regions and the assumed series count; the import count is what is still missing', () => {
    const org = normalizeOrganization(rawOrganization({ sync: { import_confirmed: false, dry_run: true }, counts: { in_scope: 1000, imported: 0, ous: 31, estimated_queries_per_full_scan: 3600000 }, defaults: { regions: ['us-east-1', 'eu-west-1', 'ap-south-1'], allowed_groups: [] } }));
    expect(dryRunSummary(org)).toBe(
      'Found 1,000 accounts in 31 organizational units. At 1,000 accounts and 3 Regions, a full scan of the default services would read about 3,600,000 metric series (Assumed; docs/COST_ESTIMATE.md, section 10). To limit the cost, create workloads for the accounts you care about, then turn the scan of All accounts off.'
    );
    expect(importCount(org)).toBe(1000);
    expect(importCount(normalizeOrganization(rawOrganization({ counts: { in_scope: 10, imported: 4 } })))).toBe(6);
  });
});

describe('the organization form', () => {
  const valid = { ...EMPTY_ORGANIZATION_FORM, alias: 'Acme', scope: 'all' };

  test('a valid form has no errors and the body carries every scope field', () => {
    expect(validateOrganization(ORG, valid)).toEqual({});
    expect(buildOrganizationBody(valid)).toEqual({
      alias: 'Acme',
      discovery_account_id: 'self',
      include_ou_ids: ['*'],
      exclude_ou_ids: [],
      exclude_account_ids: [],
      include_management_account: false,
      default_allowed_groups: [],
      rules: [],
      sync_enabled: true,
    });
  });

  test('each field is checked: id, name, discovery account, included units, excluded units and accounts, Regions, groups, rules', () => {
    expect(validateOrganization('o-x', valid).orgId).toMatch(/starts with o-/);
    expect(validateOrganization(ORG, { ...valid, alias: ' ' }).alias).toBeTruthy();
    expect(validateOrganization(ORG, { ...valid, alias: 'x'.repeat(65) }).alias).toMatch(/64/);
    expect(validateOrganization(ORG, { ...valid, discovery: 'other', discoveryAccountId: '123' }).discoveryAccountId).toMatch(/12-digit/);
    expect(validateOrganization(ORG, { ...valid, scope: 'ous', includeOus: '' }).includeOus).toMatch(/at least one/);
    expect(validateOrganization(ORG, { ...valid, scope: 'ous', includeOus: 'ou-bad' }).includeOus).toMatch(/ou-ab12/);
    expect(validateOrganization(ORG, { ...valid, scope: 'ous', includeOus: `${OU_PROD}, r-ab12` })).toEqual({});
    expect(validateOrganization(ORG, { ...valid, excludeOus: 'nope' }).excludeOus).toBeTruthy();
    expect(validateOrganization(ORG, { ...valid, excludeAccounts: '12' }).excludeAccounts).toMatch(/12-digit/);
    expect(validateOrganization(ORG, { ...valid, regions: 'mars' }).regions).toMatch(/mars/);
    expect(validateOrganization(ORG, { ...valid, groups: Array.from({ length: 21 }, (_, i) => `g${i}`).join(',') }).groups).toMatch(/20/);
    expect(validateOrganization(ORG, { ...valid, rules: [{ ouId: 'bad', groups: '', regions: '' }] }).rules).toBeTruthy();
  });

  test('rules need a valid unit, no repeated unit and groups, Regions or both', () => {
    expect(validateRules([{ ouId: OU_PROD, groups: 'a', regions: '' }, { ouId: OU_PROD, groups: '', regions: 'eu-west-1' }, { ouId: OU_DEV, groups: '', regions: '' }, { ouId: OU_DEV, groups: 'a', regions: 'x' }])).toEqual([
      {},
      { ouId: 'This organizational unit already has a rule.' },
      { rule: 'Set groups, Regions or both.' },
      { ouId: 'This organizational unit already has a rule.', regions: 'Not a Region name: x.' },
    ]);
  });

  test('an existing organization becomes a form and back into the same body, keeping the reader role of another account', () => {
    const org = normalizeOrganization(rawOrganization({ scope: { include_ou_ids: ['*'], exclude_ou_ids: [OU_DEV], exclude_account_ids: [accountId(3)], include_management_account: true } }));
    const form = organizationToForm(org);
    expect(form).toMatchObject({ alias: 'Acme', discovery: 'other', discoveryAccountId: '111122223333', scope: 'all', excludeOus: OU_DEV, excludeAccounts: accountId(3), includeManagement: true, regions: 'us-east-1', groups: 'platform-team' });
    expect(buildOrganizationBody(form, { discoveryRoleArn: org.discovery.roleArn })).toMatchObject({
      alias: 'Acme',
      discovery_account_id: '111122223333',
      discovery_role_arn: 'arn:aws:iam::111122223333:role/MultiAccountQuotaAgentOrgReaderRole',
      include_ou_ids: ['*'],
      exclude_ou_ids: [OU_DEV],
      include_management_account: true,
      default_regions: ['us-east-1'],
      default_allowed_groups: ['platform-team'],
      rules: [{ ou_id: OU_PROD, allowed_groups: ['payments'], regions: ['eu-west-1'] }],
    });
    const hub = normalizeOrganization(rawOrganization({ discovery: { account_id: 'self', role_arn: '', kind: 'hub' } }));
    expect(buildOrganizationBody(organizationToForm(hub), { discoveryRoleArn: '' })).toMatchObject({ discovery_account_id: 'self' });
    expect(buildOrganizationBody(organizationToForm(hub))).not.toHaveProperty('discovery_role_arn');
  });

  test('the type of the discovery account is sent only for another account, and an edit repeats what a verify found', () => {
    const other = { ...valid, discovery: 'other', discoveryAccountId: '111122223333' };
    expect(buildOrganizationBody(other)).not.toHaveProperty('discovery_account_kind');
    expect(buildOrganizationBody({ ...other, discoveryKind: 'delegated_admin' })).toMatchObject({ discovery_account_id: '111122223333', discovery_account_kind: 'delegated_admin' });
    expect(buildOrganizationBody({ ...valid, discoveryKind: 'management' })).not.toHaveProperty('discovery_account_kind');
    const kindOf = (isManagementAccount) =>
      organizationToForm(
        normalizeOrganization(
          rawOrganization({
            discovery: { account_id: '111122223333', role_arn: 'arn:aws:iam::111122223333:role/MultiAccountQuotaAgentOrgReaderRole', kind: 'role', is_management_account: isManagementAccount, management_account_id: '' },
          })
        )
      ).discoveryKind;
    expect([kindOf(true), kindOf(false), kindOf(null)]).toEqual(['management', 'delegated_admin', '']);
    const hub = normalizeOrganization(rawOrganization({ discovery: { account_id: 'self', role_arn: '', kind: 'hub' } }));
    expect(organizationToForm(hub).discoveryKind).toBe('');
  });
});
