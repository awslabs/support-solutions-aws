// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The account scope picker at the size of a large organization: the list is a search, never the whole fleet.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ScopePicker, { isAllScope } from '../ScopePicker';
import * as endpoints from '../../../lib/endpoints';
import { waitFor } from '../../../testing/helpers';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onChange = jest.fn();

const hundred = Array.from({ length: 100 }, (_, i) => ({ id: String(100000000000 + i), alias: `Member ${i}`, isHub: false, regions: [] }));
const SUMMARY = { total: 1000, standalone: 0, organizations: [{ org_id: 'o-abcde12345', alias: 'Acme', accounts: 1000, ous: [{ ou_id: 'ou-ab12-11111111', name: 'Payments', accounts: 40 }] }] };

async function render(props = {}) {
  await act(async () => root.render(<ScopePicker value={['*']} onChange={onChange} {...props} />));
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchAccountSummary.mockResolvedValue(SUMMARY);
  endpoints.fetchAccountsPage.mockResolvedValue({ accounts: hundred, total: 1000, nextToken: 'next' });
  endpoints.fetchOus.mockResolvedValue([{ ouId: 'ou-ab12-11111111', name: 'Payments', parentId: 'r-ab12', path: [], accounts: 40 }, { ouId: 'ou-ab12-22222222', name: 'Retail', parentId: 'r-ab12', path: [], accounts: 900 }]);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

describe('ScopePicker', () => {
  test('starts as all accounts, with no search and no list of accounts', async () => {
    const wrapper = await render();
    expect(wrapper.findRadioGroup().findInputByValue('all').getElement().checked).toBe(true);
    expect(wrapper.findMultiselect()).toBeNull();
    expect(endpoints.fetchAccountsPage).not.toHaveBeenCalled();
  });

  test('with 1,000 accounts the list holds the first 100 matches, and the whole list is never read', async () => {
    const wrapper = await render();
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith({ q: '', limit: 100 });
    expect(endpoints.fetchAccounts).not.toHaveBeenCalled();
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    const labels = select.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent);
    // 100 accounts, one organization and the OUs; never 1,000 rows.
    expect(labels.filter((label) => label.startsWith('Member'))).toHaveLength(100);
    expect(labels.length).toBeLessThan(110);
    expect(labels).toEqual(expect.arrayContaining(['Acme', 'Payments', 'Retail']));
  });

  test('an approver reads the OU tree of each organization; anyone else uses the OUs of the summary', async () => {
    let wrapper = await render({ approver: true });
    expect(endpoints.fetchOus).toHaveBeenCalledWith('o-abcde12345');
    await act(async () => root.unmount());
    root = createRoot(container);
    endpoints.fetchOus.mockClear();
    wrapper = await render({ approver: false });
    expect(endpoints.fetchOus).not.toHaveBeenCalled();
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    const labels = select.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent);
    expect(labels).toEqual(expect.arrayContaining(['Acme', 'Payments']));
    expect(labels).not.toContain('Retail');
  });

  test('an OU is selected as organization/ou, an organization as its id, an account as its id', async () => {
    const wrapper = await render({ value: [] });
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    await act(async () => select.selectOptionByValue('o-abcde12345/ou-ab12-11111111'));
    expect(onChange).toHaveBeenLastCalledWith(['o-abcde12345/ou-ab12-11111111']);
  });

  test('switching to selected accounts clears the wildcard, and switching back restores it', async () => {
    const wrapper = await render();
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    expect(onChange).toHaveBeenLastCalledWith([]);
    await act(async () => wrapper.findRadioGroup().findInputByValue('all').click());
    expect(onChange).toHaveBeenLastCalledWith(['*']);
    expect(isAllScope(['*'])).toBe(true);
    expect(isAllScope(['*', 'self'])).toBe(false);
    expect(isAllScope([])).toBe(false);
  });

  test('a saved list opens as selected, with the entries as tokens', async () => {
    const wrapper = await render({ value: ['self', '222222222222'] });
    expect(wrapper.findRadioGroup().findInputByValue('some').getElement().checked).toBe(true);
    expect(wrapper.findMultiselect().findTokens().map((token) => token.getElement().textContent)).toEqual(['This account', '222222222222']);
  });

  test('the search failing is a message in the list, not an empty list', async () => {
    endpoints.fetchAccountsPage.mockRejectedValue(new Error('network down'));
    const wrapper = await render({ value: [] });
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    expect(select.findDropdown().getElement().textContent).toContain('The accounts could not be loaded.');
  });

  test('Retry in the list asks the server again for the same search', async () => {
    endpoints.fetchAccountsPage.mockRejectedValueOnce(new Error('network down'));
    const wrapper = await render({ value: [] });
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    expect(select.findDropdown().getElement().textContent).toContain('The accounts could not be loaded.');
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(1);

    await act(async () => select.findErrorRecoveryButton().click());
    // The request is made on a timer of the next turn: wait for the new list instead of for a fixed time.
    await waitFor(() => {
      expect(endpoints.fetchAccountsPage).toHaveBeenCalledTimes(2);
      expect(select.findDropdown().getElement().textContent).not.toContain('The accounts could not be loaded.');
    });
    expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith({ q: '', limit: 100 });
    const labels = select.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent);
    expect(labels.filter((label) => label.startsWith('Member')).length).toBeGreaterThan(0);
  });

  test('shows the error of the field', async () => {
    await render({ value: [], error: 'Choose which accounts the workload covers.' });
    expect(container.textContent).toContain('Choose which accounts the workload covers.');
  });
});
