// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// A saved selection, or a selector, that matches no usable account is refused by the API (404 account_not_found) for every
// question and run. The directory takes such selectors out of the saved selection and says so.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { AccountDirectoryProvider, useAccountDirectory } from '../AccountDirectory';
import { ApiError } from '../../../lib/api';
import { normalizeAccountSummary, normalizeAccounts } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';
import { ORG, OU_PROD, accountId, rawAccounts } from '../../../testing/accountFixtures';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
let directory;
function Probe() {
  directory = useAccountDirectory();
  return null;
}

const GONE = 'o-gone123456';
const WAITING = 'o-waiting1234';
const USER = { sub: 'u-1', email: 'a@example.com', groups: [] };
const summaryOf = (organizations) => normalizeAccountSummary({ total: 10, standalone: 1, organizations });
const org = (id, alias, byStatus) => ({ org_id: id, alias, accounts: 5, by_status: { active: 0, pending_role: 0, disabled: 0, error: 0, ...byStatus }, ous: [{ ou_id: OU_PROD, name: 'Production', accounts: 3 }] });
const refusal = () => Object.assign(new ApiError('One or more selected accounts are not available to you.', 404, 'c-1', 'account_not_found'), { details: { error: 'account_not_found' } });

async function mount() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AccountDirectoryProvider user={USER}><Probe /></AccountDirectoryProvider>));
}
const save = (selectors) => localStorage.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', selectors }));

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: [{ account_id: 'self', alias: 'This account', is_hub: true }, ...rawAccounts(2)] }));
  endpoints.fetchAccountSummary.mockResolvedValue(summaryOf([org(ORG, 'Acme', { active: 4, pending_role: 1 }), org(WAITING, 'Newco', { pending_role: 5 })]));
  endpoints.resolveSelectors.mockResolvedValue({ accountIds: [accountId(1)], matched: 1, truncated: false });
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('a saved selection that matches no usable account', () => {
  test('an organization that is no longer listed is dropped, the selection falls back to every account, and the notice names it', async () => {
    save([GONE]);
    await mount();
    expect(directory.selection.mode).toBe('all');
    expect(directory.requestAccounts).toEqual(['*']);
    expect(localStorage.getItem('qs_accounts_u-1')).toBeNull();
    expect(directory.removedSelectors).toEqual([GONE]);
  });

  test('an organization whose accounts all wait for the role is dropped with its alias, the rest of the selection stays', async () => {
    save([WAITING, accountId(1), `${WAITING}/${OU_PROD}`, ORG]);
    await mount();
    expect(directory.requestAccounts).toEqual([accountId(1), ORG]);
    expect(JSON.parse(localStorage.getItem('qs_accounts_u-1'))).toEqual({ mode: 'some', selectors: [accountId(1), ORG] });
    expect(directory.removedSelectors).toEqual(['Newco', 'Newco / Production']);
  });

  test('a unit of an organization that has usable accounts is kept, and so are plain account ids and self', async () => {
    save([`${ORG}/${OU_PROD}`, 'self', accountId(9)]);
    await mount();
    expect(directory.requestAccounts).toEqual([`${ORG}/${OU_PROD}`, 'self', accountId(9)]);
    expect(directory.removedSelectors).toEqual([]);
  });

  test('an account summary that could not be read judges nothing: the saved selection is left alone', async () => {
    endpoints.fetchAccountSummary.mockRejectedValue(new Error('503'));
    save([GONE]);
    await mount();
    expect(directory.requestAccounts).toEqual([GONE]);
    expect(directory.removedSelectors).toEqual([]);
  });

  test('the notice can be dismissed', async () => {
    save([GONE]);
    await mount();
    await act(async () => directory.dismissRemovedSelectors());
    expect(directory.removedSelectors).toEqual([]);
  });

  test('when the API refuses the list, each selector is asked alone and only the refused ones are dropped', async () => {
    // The summary lists the unit's organization as usable, but the unit itself has only accounts that wait for the role.
    save([ORG, `${ORG}/${OU_PROD}`]);
    endpoints.resolveSelectors.mockImplementation(async (selectors) => {
      if (selectors.includes(`${ORG}/${OU_PROD}`)) throw refusal();
      return { accountIds: [accountId(1)], matched: 1, truncated: false };
    });
    await mount();
    expect(endpoints.resolveSelectors).toHaveBeenCalledWith([ORG, `${ORG}/${OU_PROD}`], 1000);
    expect(endpoints.resolveSelectors).toHaveBeenCalledWith([`${ORG}/${OU_PROD}`], 1);
    expect(directory.requestAccounts).toEqual([ORG]);
    expect(directory.removedSelectors).toEqual(['Acme / Production']);
    expect(directory.selectedIds).toEqual([accountId(1)]);
  });

  test('a refusal that no single selector explains leaves the selection and the unfiltered results as they were', async () => {
    save([ORG, accountId(5)]);
    endpoints.resolveSelectors.mockImplementation(async (selectors) => {
      if (selectors.length > 1) throw refusal();
      return { accountIds: [accountId(1)], matched: 1, truncated: false };
    });
    await mount();
    expect(directory.requestAccounts).toEqual([ORG, accountId(5)]);
    expect(directory.removedSelectors).toEqual([]);
    expect(directory.selectedIds).toEqual([accountId(5)]);
  });
});
