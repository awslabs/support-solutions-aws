// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The overview of all workloads on the Dashboard: three figures that never sum quota counts, a sortable table, and the banners.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import WorkloadOverview from '../WorkloadOverview';
import { normalizeWorkloadList } from '../../../lib/workloads';
import { rawAllWorkload, rawList, rawSummary, rawWorkload } from '../../../testing/workloadFixtures';

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onOpen = jest.fn();
const onReload = jest.fn();

const SHOP = rawWorkload({
  workload_id: 'shop-ab12',
  name: 'Shop',
  services: ['ec2', 'lambda', 's3'],
  accounts: ['self', '222222222222'],
  summary: rawSummary({ health: 'WARNING', counts: { critical: 0, warning: 4, watch: 7, inspected: 20, trackable: 15, measured: 15 }, age_seconds: 18000, stale: true, coverage: { targets_expected: 12 } }),
});
const NEVER = rawWorkload({ workload_id: 'new-0001', name: 'Never scanned', summary: null });
const workloadsOf = (...raw) => normalizeWorkloadList(rawList({ workloads: raw })).workloads;
const scanOf = (extra = {}) => normalizeWorkloadList(rawList({ scan: { schedule: 'rate(3 hours)', interval_seconds: 10800, ...extra } })).scan;

async function render(props) {
  await act(async () => {
    root.render(<WorkloadOverview workloads={workloadsOf(rawAllWorkload(), rawWorkload(), SHOP, NEVER)} scan={scanOf()} onOpen={onOpen} onReload={onReload} {...props} />);
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const rows = (wrapper, columns = 8) => {
  const table = wrapper.findTable();
  return table.findRows().map((_, r) => Array.from({ length: columns }, (__, c) => table.findBodyCell(r + 1, c + 1).getElement().textContent.replace(/\s+/g, ' ').trim()));
};

describe('WorkloadOverview', () => {
  test('the heading, and the three figures: workloads, need attention, oldest scan', async () => {
    await render();
    expect(container.textContent).toContain('All workloads');
    const text = container.textContent;
    expect(text).toMatch(/Workloads\s*4/);
    // Checkout is Critical and Shop is Warning; All accounts is Healthy and the new one has no scan.
    expect(text).toMatch(/Need attention\s*2/);
    // The oldest scan is Shop's, five hours.
    expect(text).toContain('5 hours ago');
  });

  test('no figure adds quota counts across workloads', async () => {
    await render();
    // Checkout 2 critical, Shop 0, All 0: the total of 2 critical, 7 warning or 16 watch must not appear as a figure.
    const figures = Array.from(container.querySelectorAll('[class*="display-l"]')).map((node) => node.textContent.trim());
    expect(figures).toEqual(['4', '2', '5 hours ago']);
  });

  test('the table has a row per workload with health, counts, services, accounts and last scan', async () => {
    const wrapper = await render();
    expect(wrapper.findTable().findColumnHeaders().map((header) => header.getElement().textContent.trim())).toEqual([
      'Name', 'Health', 'Critical', 'Warning', 'Watch', 'Services', 'Accounts', 'Last scan',
    ]);
    const table = rows(wrapper);
    expect(table[0]).toEqual(['All accounts', 'Healthy', '0', '0', '4', '2', '2', '1 hour ago']);
    expect(table[1]).toEqual(['Checkout', 'Critical', '2', '3', '5', '2', '2', '1 hour ago']);
    expect(table[2]).toEqual(['Shop', 'WarningStale', '0', '4', '7', '3', '12', '5 hours ago']);
    expect(table[3]).toEqual(['Never scanned', 'No data', '-', '-', '-', '2', 'All accounts', 'No scan yet']);
  });

  test('the name opens the workload without leaving the page', async () => {
    const wrapper = await render();
    await act(async () => wrapper.findTable().findBodyCell(3, 1).find('a').click());
    expect(onOpen).toHaveBeenCalledWith('shop-ab12');
    expect(wrapper.findTable().findBodyCell(3, 1).find('a').getElement().getAttribute('href')).toBe('#/workloads/shop-ab12');
  });

  test('health and counts sort', async () => {
    const wrapper = await render();
    const sortByHealth = () => wrapper.findTable().findColumnHeaders()[1].find('[role="button"]');
    await act(async () => sortByHealth().click());
    await act(async () => sortByHealth().click());
    expect(rows(wrapper).map((row) => row[0])).toEqual(['Checkout', 'Shop', 'All accounts', 'Never scanned']);
  });

  test('a partial last scan is a banner for approvers only, because only they receive the numbers', async () => {
    await render({ scan: scanOf({ last_scan_truncated: true, targets_planned: 1000, targets_skipped: 120, targets_unreachable: 3 }) });
    expect(container.textContent).toContain('The last scan was partial');
    expect(container.textContent).toContain('It did not reach 120 of 1,000 accounts.');
    await act(async () => root.unmount());
    root = createRoot(container);
    await render({ scan: scanOf() });
    expect(container.textContent).not.toContain('The last scan was partial');
    await act(async () => root.unmount());
    root = createRoot(container);
    await render({ scan: scanOf({ last_scan_truncated: false, targets_planned: 10, targets_skipped: 0 }) });
    expect(container.textContent).not.toContain('The last scan was partial');
  });

  test('a truncated scan without the counts still says so', async () => {
    await render({ scan: scanOf({ last_scan_truncated: true }) });
    expect(container.textContent).toContain('Some accounts were not scanned.');
  });

  test('a load error is shown with a retry', async () => {
    const wrapper = await render({ error: 'The workloads could not be read. Reference: abc-12345678.' });
    expect(container.textContent).toContain('The workloads could not be loaded');
    expect(container.textContent).toContain('Reference: abc-12345678.');
    await act(async () => wrapper.findAlert().findActionSlot().find('button').click());
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  test('nothing scanned yet: the oldest scan reads No scan yet', async () => {
    await render({ workloads: workloadsOf(NEVER) });
    expect(container.textContent).toContain('No scan yet');
    expect(container.textContent).toMatch(/Need attention\s*0/);
  });

  test('the table is labelled for assistive technology', async () => {
    const wrapper = await render();
    expect(wrapper.findTable().getElement().querySelector('table').getAttribute('aria-label')).toBe('Workloads');
  });
});
