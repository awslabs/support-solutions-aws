// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The accounts of a workload at the size of a large organization: 1,000 and 1,500 entries are paged, 25 to a page, filtered by
// text, and never rendered all at once.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import WorkloadAccountsTable, { entryLabel } from '../WorkloadAccountsTable';
import { normalizeWorkloadDashboard } from '../../../lib/workloads';
import { rawDashboard, rawEntry, rawSnapshot } from '../../../testing/workloadFixtures';

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

const entries = (count) =>
  normalizeWorkloadDashboard(
    rawDashboard({
      snapshot: rawSnapshot({
        by_account: Array.from({ length: count }, (_, i) =>
          rawEntry({ account_id: String(100000000000 + i), alias: `Account ${String(i).padStart(4, '0')}`, critical: count - i, warning: 0, watch: 0 })
        ),
        by_account_total: count,
      }),
    })
  ).snapshot.byAccount;

async function render(props) {
  await act(async () => root.render(<WorkloadAccountsTable {...props} />));
  return createWrapper(container);
}

beforeEach(() => {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('WorkloadAccountsTable at 1,000 accounts', () => {
  test('renders one page of 25 rows, not the 1,000', async () => {
    const wrapper = await render({ entries: entries(1000), total: 1000 });
    expect(wrapper.findTable().findRows()).toHaveLength(25);
    expect(container.querySelectorAll('tbody tr')).toHaveLength(25);
    expect(container.textContent).toContain('Accounts (1,000)');
    expect(wrapper.findPagination().findPageNumbers().length).toBeGreaterThan(1);
    expect(wrapper.findPagination().findPageNumbers().pop().getElement().textContent).toBe('40');
  });

  test('the worst accounts come first', async () => {
    const wrapper = await render({ entries: entries(1000), total: 1000 });
    expect(wrapper.findTable().findBodyCell(1, 1).getElement().textContent).toBe('Account 0000');
    expect(wrapper.findTable().findBodyCell(1, 2).getElement().textContent).toBe('1,000');
  });

  test('the next page shows the next 25, and still only 25 rows are in the page', async () => {
    const wrapper = await render({ entries: entries(1000), total: 1000 });
    await act(async () => wrapper.findPagination().findNextPageButton().click());
    expect(wrapper.findTable().findBodyCell(1, 1).getElement().textContent).toBe('Account 0025');
    expect(container.querySelectorAll('tbody tr')).toHaveLength(25);
  });

  test('a filter narrows by name or account id, in the table, without a request', async () => {
    const wrapper = await render({ entries: entries(1000), total: 1000 });
    await act(async () => wrapper.findTextFilter().findInput().setInputValue('Account 0999'));
    expect(wrapper.findTable().findRows()).toHaveLength(1);
    await act(async () => wrapper.findTextFilter().findInput().setInputValue('100000000007'));
    expect(wrapper.findTable().findRows().length).toBeGreaterThan(0);
    expect(wrapper.findTable().findBodyCell(1, 1).getElement().textContent).toBe('Account 0007');
  });

  test('the filter says how many match', async () => {
    const wrapper = await render({ entries: entries(1000), total: 1000 });
    await act(async () => wrapper.findTextFilter().findInput().setInputValue('Account 00'));
    expect(wrapper.findTextFilter().findResultsCount().getElement().textContent).toBe('100 matches');
  });
});

describe('WorkloadAccountsTable when the snapshot holds fewer accounts than the workload has', () => {
  test('the header counts the workload and the description says which accounts are listed', async () => {
    await render({ entries: entries(1500), total: 4200 });
    expect(container.textContent).toContain('Accounts (4,200)');
    expect(container.textContent).toContain('The 1,500 accounts with the most findings.');
    expect(container.querySelectorAll('tbody tr')).toHaveLength(25);
  });

  test('a short list has no filter and no pagination, and says worst first', async () => {
    const wrapper = await render({ entries: entries(10), total: 10 });
    expect(wrapper.findTextFilter()).toBeNull();
    expect(wrapper.findPagination()).toBeNull();
    expect(container.textContent).toContain('Worst first.');
  });

  test('before the first scan the table says no account has been scanned', async () => {
    await render({ entries: [], total: 0 });
    expect(container.textContent).toContain('No account has been scanned yet.');
  });
});

describe('entryLabel', () => {
  test('uses the name, then the hub wording, then the last four digits', () => {
    expect(entryLabel({ accountId: '222222222222', alias: 'Production' })).toBe('Production');
    expect(entryLabel({ accountId: 'self', alias: '' })).toBe('This account');
    expect(entryLabel({ accountId: '222222221234', alias: '' })).toBe('Account …1234');
  });
});
