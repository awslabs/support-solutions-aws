// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AccountSummaryTable, { SUMMARY_PAGE_SIZE } from '../AccountSummaryTable';
import { accountIndex, normalizeAccounts } from '../../../lib/accounts';
import { accountId, rawAccounts } from '../../../testing/accountFixtures';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

async function mount(props) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AccountSummaryTable {...props} />));
  return createWrapper(container);
}

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const quotasFor = (n) =>
  Array.from({ length: n }, (_, i) => ({
    account_id: accountId(i + 1),
    region: 'us-east-1',
    quota_name: `Quota ${i + 1}`,
    status: i % 3 === 0 ? 'ERROR' : 'WARN',
    utilization_pct: 80 + (i % 20),
  }));

describe('AccountSummaryTable', () => {
  test('shows one row per account for a small run, from an array or from a Map', async () => {
    const registry = normalizeAccounts({ accounts: rawAccounts(3) });
    let wrapper = await mount({ quotas: quotasFor(3), accounts: registry });
    expect(wrapper.findTable().findRows()).toHaveLength(3);
    expect(container.textContent).toContain('Account 0001 (…0001)');
    expect(wrapper.findPagination()).toBeNull();
    await act(async () => root.unmount());
    container.remove();
    wrapper = await mount({ quotas: quotasFor(3), accounts: accountIndex(registry) });
    expect(wrapper.findTable().findRows()).toHaveLength(3);
  });

  test('at 1,000 accounts the table renders one page of rows, not a thousand, and pages through them', async () => {
    const registry = normalizeAccounts({ accounts: rawAccounts(100) });
    const wrapper = await mount({ quotas: quotasFor(1000), accounts: registry });
    expect(wrapper.findTable().findRows()).toHaveLength(SUMMARY_PAGE_SIZE);
    expect(container.textContent).toContain('By account (1000)');
    expect(wrapper.findPagination().findPageNumbers().length).toBeGreaterThan(1);
    expect(wrapper.findPagination().findPageNumbers().length).toBeLessThan(40);

    await act(async () => wrapper.findPagination().findNextPageButton().click());
    expect(wrapper.findTable().findRows()).toHaveLength(SUMMARY_PAGE_SIZE);
  });

  test('an account outside the sample is named by the alias the run reported', async () => {
    const wrapper = await mount({
      quotas: [{ account_id: accountId(500), account_alias: 'Far away', region: 'us-east-1', quota_name: 'q', status: 'ERROR', utilization_pct: 91 }],
      accounts: normalizeAccounts({ accounts: rawAccounts(2) }),
    });
    expect(wrapper.findTable().findRows()[0].getElement().textContent).toContain('Far away');
  });

  test('says so when there is nothing to summarize', async () => {
    const wrapper = await mount({ quotas: [], accounts: [], emptyText: 'Nothing here.' });
    expect(wrapper.findTable().getElement().textContent).toContain('Nothing here.');
  });
});
