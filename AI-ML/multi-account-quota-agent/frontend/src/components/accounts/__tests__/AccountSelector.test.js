// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider, useAccountDirectory } from '../AccountDirectory';
import AccountSelector from '../AccountSelector';
import { normalizeAccountSummary, normalizeAccounts, normalizeAccountsPage } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';
import { ORG, OU_DEV, OU_PROD, SUMMARY_RAW, accountId, rawAccounts } from '../../../testing/accountFixtures';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
let directory;
function Probe() {
  directory = useAccountDirectory();
  return null;
}

const ALL_ACCOUNTS = rawAccounts(1000);
const HUB = { account_id: 'self', alias: 'This account', is_hub: true, status: 'active' };
const OPTIONS = { expandToViewport: true };

async function mount(groups = []) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () =>
    root.render(
      <AccountDirectoryProvider user={{ sub: 'u-1', email: 'a@example.com', groups }}>
        <AccountSelector />
        <Probe />
      </AccountDirectoryProvider>
    )
  );
  return createWrapper(container).findMultiselect();
}

const optionTexts = (select) => select.findDropdown(OPTIONS).findOptions().map((option) => option.getElement().textContent);
// Cloudscape reports a typed text after 200 ms; the selector waits 100 ms more, so the server is asked 300 ms after the last key.
const REPORT_DELAY = 200;
const ASK_DELAY = 100;
// The reason of a disabled option is a hidden text that the option points at with aria-describedby.
const reasonOf = (option) => {
  const item = option.getElement().closest('[aria-describedby]');
  const reason = item ? document.getElementById(item.getAttribute('aria-describedby')) : null;
  return reason ? reason.textContent : '';
};
const wait = async (ms) => {
  await act(async () => jest.advanceTimersByTime(ms));
  // Let the answers of the mocked requests arrive.
  await act(async () => undefined);
  await act(async () => undefined);
};
const type = async (select, text) => {
  await act(async () => select.findFilteringInput(OPTIONS).setInputValue(text));
};
// Types a text and waits until the server has been asked and has answered.
const search = async (select, text) => {
  await type(select, text);
  await wait(REPORT_DELAY);
  await wait(ASK_DELAY);
};

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: [HUB, ...ALL_ACCOUNTS.slice(0, 99)] }));
  endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ ...SUMMARY_RAW, total: 1001, standalone: 1000 }));
  endpoints.fetchAccountsPage.mockImplementation(async ({ q }) => {
    const found = ALL_ACCOUNTS.filter((account) => account.alias.toLowerCase().includes(String(q).toLowerCase()) || account.account_id.includes(q));
    return normalizeAccountsPage({ accounts: found.slice(0, 100), total: found.length });
  });
  endpoints.fetchOus.mockResolvedValue([]);
});

afterEach(async () => {
  jest.useRealTimers();
  await act(async () => root.unmount());
  container.remove();
});

describe('AccountSelector', () => {
  test('starts with one token, All accessible accounts, instead of a token for every account', async () => {
    const select = await mount();
    expect(select.findTokens()).toHaveLength(1);
    expect(select.findToken(1).getElement().textContent).toContain('All accessible accounts');
  });

  test('offers the wildcard, each organization with its top units, and at most 100 accounts of the 1,000', async () => {
    const select = await mount();
    await act(async () => select.openDropdown());
    const texts = optionTexts(select);
    expect(texts[0]).toContain('All accessible accounts');
    expect(texts.some((text) => text.includes('Acme') && text.includes('2 accounts'))).toBe(true);
    expect(texts.some((text) => text.includes('Acme / Production'))).toBe(true);
    expect(texts.some((text) => text.includes('Acme / Development'))).toBe(true);
    const accountOptions = texts.filter((text) => text.startsWith('Account 0'));
    expect(accountOptions.length).toBeLessThanOrEqual(100);
    expect(texts.length).toBeLessThan(110);
    // The list is the sample; the selector did not ask the API for accounts yet.
    expect(endpoints.fetchAccountsPage).not.toHaveBeenCalled();
  });

  test('filters on the server: the text goes to GET /accounts?q= after 300 ms, and the options are what the server returned', async () => {
    jest.useFakeTimers();
    const select = await mount();
    await act(async () => select.openDropdown());
    await type(select, 'Account 0777');
    await wait(REPORT_DELAY);
    await wait(ASK_DELAY - 5);
    expect(endpoints.fetchAccountsPage).not.toHaveBeenCalled();
    await wait(5);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith(expect.objectContaining({ q: 'Account 0777', limit: 100 }));
    const texts = optionTexts(select);
    expect(texts.filter((text) => text.startsWith('Account 0'))).toEqual(['Account 0777 (…0777)us-east-1']);
    // The organizations and units are matched by name in the browser; this text matches none of them.
    expect(texts.some((text) => text.includes('Acme'))).toBe(false);
  });

  test('typing quickly asks once, for the last text', async () => {
    jest.useFakeTimers();
    const select = await mount();
    await act(async () => select.openDropdown());
    await type(select, 'Acc');
    await wait(150);
    await type(select, 'Account 0010');
    await wait(REPORT_DELAY);
    await wait(ASK_DELAY);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith(expect.objectContaining({ q: 'Account 0010' }));
  });

  test('choosing an organization and an OU stores the selectors and shows tokens with names', async () => {
    const select = await mount();
    await act(async () => select.openDropdown());
    await act(async () => select.selectOptionByValue(ORG, OPTIONS));
    expect(directory.requestAccounts).toEqual([ORG]);
    expect(select.findTokens().map((token) => token.getElement().textContent)).toEqual(['Acme']);

    await act(async () => select.selectOptionByValue(`${ORG}/${OU_DEV}`, OPTIONS));
    expect(directory.requestAccounts).toEqual([ORG, `${ORG}/${OU_DEV}`]);
    expect(select.findTokens().map((token) => token.getElement().textContent)).toEqual(['Acme', 'Acme / Development']);
    expect(JSON.parse(localStorage.getItem('qs_accounts_u-1')).selectors).toEqual([ORG, `${ORG}/${OU_DEV}`]);
  });

  test('choosing All accessible accounts replaces the other choices; removing the last choice returns to all', async () => {
    const select = await mount();
    await act(async () => select.openDropdown());
    await act(async () => select.selectOptionByValue(accountId(5), OPTIONS));
    expect(directory.requestAccounts).toEqual([accountId(5)]);
    await act(async () => select.selectOptionByValue('*', OPTIONS));
    expect(directory.requestAccounts).toEqual(['*']);
    expect(directory.selection.mode).toBe('all');

    await act(async () => select.selectOptionByValue(accountId(5), OPTIONS));
    expect(directory.selection.mode).toBe('some');
    await act(async () => select.selectOptionByValue(accountId(5), OPTIONS));
    expect(directory.selection.mode).toBe('all');
  });

  test('a chosen account outside the sample is named by a cached lookup, not by its digits only', async () => {
    const select = await mount();
    await act(async () => directory.setSelection([accountId(900)]));
    await act(async () => undefined);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith({ q: accountId(900), limit: 5 });
    expect(select.findToken(1).getElement().textContent).toContain('Account 0900 (…0900)');
  });

  test('stops offering more choices at 25 selectors', async () => {
    const select = await mount();
    await act(async () => directory.setSelection(Array.from({ length: 25 }, (_, i) => accountId(i + 1))));
    await act(async () => select.openDropdown());
    const dropdown = select.findDropdown(OPTIONS);
    const disabled = dropdown.findDisabledOptions().length;
    const chosen = dropdown.findSelectedOptions().length;
    expect(chosen).toBeGreaterThan(0);
    expect(disabled).toBeGreaterThan(0);
    expect(dropdown.findDisabledOptions().some((option) => option.getElement().textContent.includes('Account 0050'))).toBe(true);
    expect(dropdown.findDisabledOptions().some((option) => option.getElement().textContent.includes('Account 0001'))).toBe(false);
  });

  test('an organization whose accounts all wait for the role is greyed out with the reason, with its units; others stay open', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(
      normalizeAccountSummary({
        total: 10,
        standalone: 1,
        organizations: [
          { ...SUMMARY_RAW.organizations[0], alias: 'Newco', org_id: 'o-waiting1234', by_status: { active: 0, pending_role: 2, disabled: 0, error: 0 } },
          { ...SUMMARY_RAW.organizations[0], by_status: { active: 0, pending_role: 1, disabled: 0, error: 1 } },
        ],
      })
    );
    const select = await mount();
    await act(async () => select.openDropdown());
    const dropdown = select.findDropdown(OPTIONS);
    const option = (text) => dropdown.findOptions().find((candidate) => candidate.getElement().textContent.includes(text));
    expect(option('Newco').isDisabled()).toBe(true);
    expect(option('Newco / Production').isDisabled()).toBe(true);
    expect(reasonOf(option('Newco'))).toContain('waiting for the Multi-Account Quota Agent role');
    // An access error still counts: the API includes such accounts in an expansion.
    expect(option('Acme / Production').isDisabled()).toBe(false);
    expect(option('All accessible accounts').isDisabled()).toBe(false);
  });

  test('at 25 selectors the greyed-out options say why, and All accessible accounts stays available and replaces the list', async () => {
    const select = await mount();
    await act(async () => directory.setSelection(Array.from({ length: 25 }, (_, i) => accountId(i + 1))));
    await act(async () => select.openDropdown());
    const dropdown = select.findDropdown(OPTIONS);
    const option = (text) => dropdown.findOptions().find((candidate) => candidate.getElement().textContent.includes(text));
    expect(option('Account 0050').isDisabled()).toBe(true);
    expect(reasonOf(option('Account 0050'))).toContain('At most 25 entries');
    expect(option('All accessible accounts').isDisabled()).toBe(false);

    await act(async () => select.selectOptionByValue('*', OPTIONS));
    expect(directory.selection.mode).toBe('all');
  });

  test('approvers can search the whole OU tree of an organization by name', async () => {
    jest.useFakeTimers();
    endpoints.fetchOus.mockResolvedValue([
      { ouId: OU_PROD, name: 'Production', parentId: 'r-ab12', path: [OU_PROD], accounts: 1 },
      { ouId: 'ou-ab12-33333333', name: 'Payments', parentId: OU_PROD, path: [OU_PROD, 'ou-ab12-33333333'], accounts: 4 },
    ]);
    const select = await mount(['quota-approvers']);
    await act(async () => select.openDropdown());
    await search(select, 'Payments');
    expect(endpoints.fetchOus).toHaveBeenCalledWith(ORG);
    expect(optionTexts(select).some((text) => text.includes('Acme / Payments'))).toBe(true);
  });

  test('others never call an organization route: the units come from the summary', async () => {
    jest.useFakeTimers();
    const select = await mount();
    await act(async () => select.openDropdown());
    await search(select, 'Production');
    expect(endpoints.fetchOus).not.toHaveBeenCalled();
    expect(optionTexts(select).some((text) => text.includes('Acme / Production'))).toBe(true);
  });

  test('a failed search shows the error with a retry that asks again', async () => {
    jest.useFakeTimers();
    const select = await mount();
    await act(async () => select.openDropdown());
    endpoints.fetchAccountsPage.mockRejectedValueOnce(new Error('network'));
    await search(select, 'zzz');
    expect(select.findDropdown(OPTIONS).getElement().textContent).toContain('The request did not complete');
    await act(async () => select.findErrorRecoveryButton(OPTIONS).click());
    await wait(ASK_DELAY);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(2);
  });

  test('says so when nothing matches', async () => {
    jest.useFakeTimers();
    const select = await mount();
    await act(async () => select.openDropdown());
    await search(select, 'no such account anywhere');
    expect(select.findDropdown(OPTIONS).getElement().textContent).toContain('No matching accounts');
  });
});
