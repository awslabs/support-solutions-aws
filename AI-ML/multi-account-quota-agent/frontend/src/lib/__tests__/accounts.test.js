// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  ALL_ACCOUNTS,
  HUB_ID,
  accountLabel,
  accountLabelById,
  isHubAddress,
  quotaAccountId,
  filterRunByAccounts,
  loadSelection,
  normalizeAccounts,
  parseList,
  resolveSelection,
  selectionFromSelectors,
  saveSelection,
  spansSeveralAccounts,
  summarizeByAccount,
  validateRegistration,
} from '../accounts';

const HUB = '111111111111';
const PROD = '222222222222';
const DEV = '333333333333';

const registry = normalizeAccounts({
  accounts: [
    { account_id: DEV, alias: 'Dev', regions: ['us-east-1'], status: 'active' },
    { account_id: HUB, alias: 'This account', is_hub: true },
    { account_id: PROD, alias: 'Production', regions: ['us-east-1', 'eu-west-1'], status: 'error', last_error: 'AccessDenied' },
  ],
});

describe('normalizeAccounts', () => {
  test('puts the hub first, then sorts by alias, and keeps status details', () => {
    expect(registry.map((account) => account.id)).toEqual([HUB, DEV, PROD]);
    expect(registry[0].isHub).toBe(true);
    expect(registry[2]).toMatchObject({ status: 'error', lastError: 'AccessDenied', regions: ['us-east-1', 'eu-west-1'] });
  });

  test('drops entries without a 12-digit id and duplicates, and accepts a bare array', () => {
    const accounts = normalizeAccounts([{ account_id: '123' }, null, 'x', { account_id: HUB, alias: 'A' }, { account_id: HUB, alias: 'B' }]);
    expect(accounts).toHaveLength(1);
    expect(accounts[0].alias).toBe('A');
    expect(normalizeAccounts(undefined)).toEqual([]);
  });

  test('treats an unknown status as active and labels an account with the last four digits', () => {
    const [account] = normalizeAccounts([{ account_id: PROD, alias: 'Production', status: 'weird' }]);
    expect(account.status).toBe('active');
    expect(accountLabel(account)).toBe('Production (…2222)');
  });
});

describe('selection', () => {
  const storage = () => {
    const data = new Map();
    return { getItem: (k) => (data.has(k) ? data.get(k) : null), setItem: (k, v) => data.set(k, v), removeItem: (k) => data.delete(k) };
  };

  test('defaults to every accessible account, so a newly registered account is included', () => {
    expect(loadSelection('u-1', storage())).toBe(ALL_ACCOUNTS);
    expect(resolveSelection(ALL_ACCOUNTS, registry)).toEqual([HUB, DEV, PROD]);
  });

  test('is remembered per user', () => {
    const store = storage();
    saveSelection('u-1', { mode: 'some', selectors: [PROD] }, store);
    expect(loadSelection('u-1', store)).toEqual({ mode: 'some', selectors: [PROD] });
    expect(loadSelection('u-2', store)).toBe(ALL_ACCOUNTS);
  });

  test('saving "all" removes the stored choice; unreadable or invalid storage falls back to all', () => {
    const store = storage();
    saveSelection('u-1', { mode: 'some', selectors: [PROD] }, store);
    saveSelection('u-1', ALL_ACCOUNTS, store);
    expect(loadSelection('u-1', store)).toBe(ALL_ACCOUNTS);
    store.setItem('qs_accounts_u-1', 'not json');
    expect(loadSelection('u-1', store)).toBe(ALL_ACCOUNTS);
    store.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', ids: ['abc'] }));
    expect(loadSelection('u-1', store)).toBe(ALL_ACCOUNTS);
    store.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', selectors: ['abc'] }));
    expect(loadSelection('u-1', store)).toBe(ALL_ACCOUNTS);
    expect(loadSelection('u-1', { getItem: () => { throw new Error('blocked'); } })).toBe(ALL_ACCOUNTS);
  });

  test('ids that are no longer accessible drop out; none left means everything', () => {
    expect(resolveSelection({ mode: 'some', selectors: [PROD, '999999999999'] }, registry)).toEqual([PROD]);
    expect(resolveSelection({ mode: 'some', selectors: ['999999999999'] }, registry)).toEqual([HUB, DEV, PROD]);
  });

  test('choosing every account, or none, is stored as the default', () => {
    expect(selectionFromSelectors(['*'])).toBe(ALL_ACCOUNTS);
    expect(selectionFromSelectors([])).toBe(ALL_ACCOUNTS);
    expect(selectionFromSelectors([DEV, HUB])).toEqual({ mode: 'some', selectors: [DEV, HUB] });
  });
});

describe('results by account', () => {
  const quotas = [
    { service: 'ec2', quota_code: 'L-1', quota_name: 'vCPUs', status: 'ERROR', utilization_pct: 96, region: 'us-east-1' },
    { service: 'lambda', quota_code: 'L-2', quota_name: 'Concurrency', status: 'WATCH', utilization_pct: 61, account_id: PROD, region: 'eu-west-1' },
    { service: 'ec2', quota_code: 'L-1', quota_name: 'vCPUs', status: 'WARN', utilization_pct: 84, account_id: PROD, region: 'us-east-1' },
    { service: 'vpc', quota_code: 'L-3', quota_name: 'VPCs', status: 'WATCH', utilization_pct: 'n/a', account_id: DEV },
  ];

  test('a quota without an account id belongs to the hub account', () => {
    const rows = summarizeByAccount(quotas, registry);
    const hub = rows.find((row) => row.id === HUB);
    expect(hub).toMatchObject({ total: 1, critical: 1, label: 'This account (…1111)', highest: 96, highestQuota: 'vCPUs' });
  });

  test('counts statuses, collects regions, and orders the most critical account first', () => {
    const rows = summarizeByAccount(quotas, registry);
    expect(rows.map((row) => row.id)).toEqual([HUB, PROD, DEV]);
    expect(rows[1]).toMatchObject({ total: 2, warning: 1, watch: 1, regions: ['eu-west-1', 'us-east-1'], highest: 84 });
    expect(rows[2]).toMatchObject({ highest: null, watch: 1 });
  });

  test('spansSeveralAccounts is false for a hub-only run', () => {
    expect(spansSeveralAccounts([quotas[0]], registry)).toBe(false);
    expect(spansSeveralAccounts(quotas, registry)).toBe(true);
    expect(summarizeByAccount(undefined, registry)).toEqual([]);
  });

  test('filterRunByAccounts limits the Detect quotas and returns the same run when nothing is filtered', () => {
    const run = { pipeline_id: 'p', steps: { detect: { quotas, quotas_found: 4 }, report: {} } };
    const filtered = filterRunByAccounts(run, [PROD], registry);
    expect(filtered.steps.detect.quotas).toHaveLength(2);
    expect(filtered.steps.detect.quotas_found).toBe(2);
    expect(filtered.steps.report).toBe(run.steps.report);
    expect(run.steps.detect.quotas).toHaveLength(4);
    expect(filterRunByAccounts(run, [HUB, PROD, DEV], registry)).toBe(run);
    expect(filterRunByAccounts(run, [], registry)).toBe(run);
    const failed = { steps: { detect: { error: 'x' } } };
    expect(filterRunByAccounts(failed, [PROD], registry)).toBe(failed);
  });
});

describe('registration form', () => {
  test('accepts valid input', () => {
    expect(validateRegistration({ accountId: ` ${PROD} `, alias: 'Production', regions: 'us-east-1, eu-west-1' })).toEqual({});
    expect(validateRegistration({ accountId: PROD, alias: 'Production', regions: '' })).toEqual({});
  });

  test('reports each invalid field', () => {
    const errors = validateRegistration({ accountId: '1234', alias: '  ', regions: 'us-east-1, mars' });
    expect(errors.accountId).toMatch(/12-digit/);
    expect(errors.alias).toBeTruthy();
    expect(errors.regions).toMatch(/mars/);
    expect(validateRegistration({ accountId: PROD, alias: 'x'.repeat(65), regions: '' }).alias).toMatch(/64/);
  });

  test('parseList trims, splits on commas and spaces and removes duplicates', () => {
    expect(parseList('a, b  c,,a')).toEqual(['a', 'b', 'c']);
    expect(parseList(undefined)).toEqual([]);
  });
});

// The API addresses the account the stack runs in as 'self'; an empty account id means the same.
describe('the hub account addressed as self', () => {
  const withSelf = normalizeAccounts({
    accounts: [
      { account_id: PROD, alias: 'Production', regions: ['us-east-1'], status: 'active' },
      { account_id: 'self', alias: 'This account', regions: ['us-east-1'], status: 'active', is_hub: true },
    ],
  });

  test('is kept, flagged as the hub, sorted first and labelled without digits', () => {
    expect(withSelf.map((account) => account.id)).toEqual([HUB_ID, PROD]);
    expect(withSelf[0]).toMatchObject({ isHub: true, alias: 'This account' });
    expect(accountLabel(withSelf[0])).toBe('This account');
    expect(accountLabel(withSelf[1])).toBe('Production (…2222)');
  });

  test("an empty account id is the hub too, even without an alias or the is_hub flag", () => {
    const [account] = normalizeAccounts({ accounts: [{ account_id: '' }] });
    expect(account).toMatchObject({ id: 'self', alias: 'This account', isHub: true });
    expect(normalizeAccounts({ accounts: [{ alias: 'no id at all' }] })).toEqual([]);
    expect(isHubAddress('')).toBe(true);
    expect(isHubAddress('self')).toBe(true);
    expect(isHubAddress(PROD)).toBe(false);
  });

  test('labels by id fall back to "This account" when the registry has not loaded', () => {
    expect(accountLabelById([], 'self')).toBe('This account');
    expect(accountLabelById([], '')).toBe('This account');
    expect(accountLabelById([], PROD)).toBe('Account …2222');
  });

  test('quotas labelled self (or without an id) are grouped under the hub, registered accounts under their id', () => {
    expect(quotaAccountId({ account_id: 'self' }, withSelf)).toBe('self');
    expect(quotaAccountId({}, withSelf)).toBe('self');
    expect(quotaAccountId({ account_id: PROD }, withSelf)).toBe(PROD);
    expect(quotaAccountId({ account_id: 'self' }, [])).toBe('self');
    const rows = summarizeByAccount(
      [
        { account_id: 'self', region: 'us-east-1', status: 'ERROR', utilization_pct: 97, quota_name: 'vCPUs' },
        { account_id: PROD, region: 'us-east-1', status: 'WARN', utilization_pct: 85, quota_name: 'ENIs' },
      ],
      withSelf
    );
    expect(rows.map((row) => [row.id, row.label, row.critical, row.warning])).toEqual([
      ['self', 'This account', 1, 0],
      [PROD, 'Production (…2222)', 0, 1],
    ]);
  });

  test('the selection can hold self and survives a reload', () => {
    const storage = { data: {}, getItem(k) { return this.data[k] ?? null; }, setItem(k, v) { this.data[k] = v; }, removeItem(k) { delete this.data[k]; } };
    saveSelection('u-1', { mode: 'some', selectors: ['self', PROD] }, storage);
    expect(loadSelection('u-1', storage)).toEqual({ mode: 'some', selectors: ['self', PROD] });
    expect(resolveSelection({ mode: 'some', selectors: ['self'] }, withSelf)).toEqual(['self']);
  });

  test('the registration form still requires a 12-digit id: self cannot be registered', () => {
    expect(validateRegistration({ accountId: 'self', alias: 'x', regions: '' }).accountId).toMatch(/12-digit/);
  });
});
