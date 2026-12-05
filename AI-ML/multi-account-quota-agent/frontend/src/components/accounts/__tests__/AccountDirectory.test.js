// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { AccountDirectoryProvider, useAccountDirectory } from '../AccountDirectory';
import { normalizeAccountSummary, normalizeAccounts, normalizeAccountsPage } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';
import { ORG, OU_PROD, SUMMARY_RAW, accountId, rawAccounts } from '../../../testing/accountFixtures';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
let directory;
function Probe() {
  directory = useAccountDirectory();
  return null;
}

const USER = { sub: 'u-1', email: 'a@example.com', groups: [] };
const sample = (n) => normalizeAccounts({ accounts: [{ account_id: 'self', alias: 'This account', is_hub: true }, ...rawAccounts(n - 1)] });

async function mount(user = USER) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AccountDirectoryProvider user={user}><Probe /></AccountDirectoryProvider>));
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  endpoints.fetchAccounts.mockResolvedValue(sample(100));
  endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ ...SUMMARY_RAW, total: 1000, standalone: 1000 }));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AccountDirectory at scale', () => {
  test('holds a sample of at most 100 accounts, the total from the summary, and asks for everything with the wildcard', async () => {
    await mount();
    expect(directory.accounts).toHaveLength(100);
    expect(directory.accounts[0].id).toBe('self');
    expect(directory.total).toBe(1000);
    expect(directory.summary.organizations[0].alias).toBe('Acme');
    expect(directory.requestAccounts).toEqual(['*']);
    // The sample is not the whole list, so "all" means: do not filter results by account.
    expect(directory.selectedIds).toEqual([]);
    expect(directory.selectedCount).toBe(25);
    expect(endpoints.fetchAccounts).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchAccountsPage).not.toHaveBeenCalled();
  });

  test('a registry that fits the sample keeps the old behaviour: every account id is selected', async () => {
    endpoints.fetchAccounts.mockResolvedValue(sample(3));
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ total: 3, standalone: 3, organizations: [] }));
    await mount();
    expect(directory.selectedIds).toEqual(directory.accounts.map((account) => account.id));
    expect(directory.selectedCount).toBe(3);
    expect(directory.requestAccounts).toEqual(['*']);
  });

  test('a summary that cannot be read does not hide the accounts', async () => {
    endpoints.fetchAccountSummary.mockRejectedValue(new Error('404'));
    await mount();
    expect(directory.accounts).toHaveLength(100);
    expect(directory.total).toBe(100);
    expect(directory.error).toBe('');
  });

  test('a registry that cannot be read reports the error and reload tries again', async () => {
    endpoints.fetchAccounts.mockRejectedValueOnce(new Error('down'));
    await mount();
    expect(directory.error).toMatch(/did not complete/);
    await act(async () => directory.reload());
    expect(directory.error).toBe('');
    expect(directory.accounts).toHaveLength(100);
  });

  test('a choice of selectors is sent as it is, remembered per user, and expanded by the API for filtering results', async () => {
    endpoints.resolveSelectors.mockResolvedValue({ accountIds: ['self', accountId(1), accountId(2)], matched: 3, truncated: false });
    await mount();
    await act(async () => directory.setSelection([ORG, accountId(7)]));
    expect(directory.requestAccounts).toEqual([ORG, accountId(7)]);
    expect(JSON.parse(localStorage.getItem('qs_accounts_u-1'))).toEqual({ mode: 'some', selectors: [ORG, accountId(7)] });
    expect(endpoints.resolveSelectors).toHaveBeenCalledWith([ORG, accountId(7)], 1000);
    expect(directory.selectedIds).toEqual(expect.arrayContaining(['self', accountId(1), accountId(2), accountId(7)]));
    expect(directory.selectedCount).toBe(4);

    await act(async () => directory.setSelection([]));
    expect(directory.selection.mode).toBe('all');
    expect(localStorage.getItem('qs_accounts_u-1')).toBeNull();
  });

  test('a selection of plain account ids needs no expansion', async () => {
    await mount();
    await act(async () => directory.setSelection([accountId(1), 'self']));
    expect(endpoints.resolveSelectors).not.toHaveBeenCalled();
    expect(directory.selectedIds).toEqual([accountId(1), 'self']);
  });

  test('if the API cannot expand a selection, the results are filtered by the ids that were named', async () => {
    endpoints.resolveSelectors.mockRejectedValue(new Error('boom'));
    await mount();
    await act(async () => directory.setSelection([ORG, accountId(7)]));
    expect(directory.selectedIds).toEqual([accountId(7)]);
  });

  test('a selection saved by the earlier version (ids) is read as selectors', async () => {
    localStorage.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', ids: [accountId(3), 'self'] }));
    await mount();
    expect(directory.selection).toEqual({ mode: 'some', selectors: [accountId(3), 'self'] });
    expect(directory.requestAccounts).toEqual([accountId(3), 'self']);
  });

  test('lookup answers from the sample, then from one cached search for an id it does not hold', async () => {
    endpoints.fetchAccountsPage.mockResolvedValue(normalizeAccountsPage({ accounts: [{ account_id: accountId(500), alias: 'Far away' }] }));
    await mount();
    expect(directory.lookup(accountId(1)).alias).toBe('Account 0001');
    expect(directory.lookup('self').isHub).toBe(true);

    expect(directory.lookup(accountId(500))).toBeNull();
    await act(async () => undefined);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith({ q: accountId(500), limit: 5 });
    expect(directory.lookup(accountId(500)).alias).toBe('Far away');
    directory.lookup(accountId(500));
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(1);
  });

  test('a truncated selection reported by a page is kept until the next report', async () => {
    await mount();
    expect(directory.selectionNote).toBeNull();
    await act(async () => directory.reportSelection({ matched: 40, used: 25, truncated: true }));
    expect(directory.selectionNote).toEqual({ matched: 40, used: 25, truncated: true });
    await act(async () => directory.reportSelection(null));
    expect(directory.selectionNote).toBeNull();
  });

  test('approvers are recognized from the user, and nothing loads without a user', async () => {
    await mount({ ...USER, groups: ['quota-approvers'] });
    expect(directory.approver).toBe(true);
    await act(async () => root.unmount());
    container.remove();
    jest.resetAllMocks();
    await mount(null);
    expect(directory.approver).toBe(false);
    expect(endpoints.fetchAccounts).not.toHaveBeenCalled();
  });

  test('the union of selectors never exceeds what the interactive cap allows to be counted', async () => {
    await mount();
    await act(async () => directory.setSelection(Array.from({ length: 30 }, (_, i) => accountId(i + 1))));
    expect(directory.requestAccounts).toHaveLength(25);
    expect(directory.selectedCount).toBe(25);
  });

  test(`${OU_PROD} paths are accepted as selectors`, async () => {
    endpoints.resolveSelectors.mockResolvedValue({ accountIds: [accountId(1)], matched: 1, truncated: false });
    await mount();
    await act(async () => directory.setSelection([`${ORG}/${OU_PROD}`]));
    expect(endpoints.resolveSelectors).toHaveBeenCalledWith([`${ORG}/${OU_PROD}`], 1000);
    expect(directory.selectedIds).toEqual([accountId(1)]);
  });
});
