// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One workload's dashboard: the numbers from the server, every banner, the restricted view, Scan now with polling, and the actions.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { WorkloadDirectoryProvider } from '../../components/workloads/WorkloadDirectory';
import WorkloadDashboardPage from '../WorkloadDashboardPage';
import { ApiError } from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { normalizeWorkloadDashboard, normalizeWorkloadList } from '../../lib/workloads';
import { rawAllWorkload, rawDashboard, rawList, rawSnapshot, rawWorkload } from '../../testing/workloadFixtures';

jest.mock('../../lib/endpoints');
// The charts measure their container, which jsdom does not lay out. What they are given is checked through these captures.
const mockCharts = {};
// A function declaration, so that it exists when the hoisted factories run.
function mockCapture(name) {
  return {
    __esModule: true,
    default: (props) => {
      mockCharts[name] = props;
      return null;
    },
  };
}
jest.mock('../../components/shared/QuotaUtilizationChart', () => mockCapture('utilization'));
jest.mock('../../components/dashboard/StatusDistributionChart', () => mockCapture('distribution'));
jest.mock('../../components/dashboard/StatusTrendChart', () => mockCapture('trend'));
jest.mock('../../components/shared/useStatusColors', () => ({ __esModule: true, default: () => ({ colors: { ERROR: 'red' }, probe: null }) }));

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onNavigate = jest.fn();
const notify = jest.fn();

const dashboard = (overrides) => normalizeWorkloadDashboard(rawDashboard(overrides));
const snap = (overrides) => rawSnapshot(overrides);
const list = (...workloads) => normalizeWorkloadList(rawList({ workloads }));

async function render({ approver = false, workloadId = 'checkout-0a9f' } = {}) {
  await act(async () => {
    root.render(
      <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
        <WorkloadDashboardPage workloadId={workloadId} approver={approver} notify={notify} onNavigate={onNavigate} />
      </WorkloadDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const buttonTexts = (wrapper) => wrapper.findAllButtons().map((button) => button.getElement().textContent.trim());
const button = (wrapper, text) => wrapper.findAllButtons().find((candidate) => candidate.getElement().textContent.trim() === text);
const bannerIds = () => Array.from(container.querySelectorAll('[data-testid^="banner-"]')).map((node) => node.getAttribute('data-testid').replace('banner-', ''));
const tableByLabel = (wrapper, label) => wrapper.findAllTables().find((table) => table.getElement().querySelector('table').getAttribute('aria-label') === label);

beforeEach(() => {
  jest.resetAllMocks();
  Object.keys(mockCharts).forEach((key) => delete mockCharts[key]);
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), rawWorkload()));
  endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard());
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

describe('the wording of the charts', () => {
  test('speaks of the last scan and the watch level, not of a pipeline run', async () => {
    await render();
    const expected = 'Nothing at or above the watch level in the last scan.';
    expect(mockCharts.utilization.emptyText).toBe(expected);
    expect(mockCharts.utilization.errorText).toBe('Quota data is not available for the last scan.');
    expect(mockCharts.distribution.emptyText).toBe(expected);
    expect(mockCharts.distribution.errorText).toBe('Quota data is not available for the last scan.');
    expect(mockCharts.distribution.ariaLabel).toBe('Quotas by status in the last scan');
  });

  test('the table below says the same when the scan produced no usable quota data', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: snap({ rows: [], errors: [{ account_id: '100000000001', region: 'us-east-1', service: 'ec2', error: 'AccessDenied' }] }) }));
    await render();
    expect(container.textContent).not.toContain('latest run');
  });
});


describe('the numbers', () => {
  test('reads the dashboard of the workload with a 7 day trend', async () => {
    await render();
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledWith('checkout-0a9f', { trendDays: 7 });
  });

  test('shows the name, the description, the accounts line and the summary cards', async () => {
    await render();
    expect(container.querySelector('h1').textContent).toBe('Checkout');
    expect(container.textContent).toContain('The checkout path');
    expect(container.textContent).toContain('2 accounts in this workload');
    const text = container.textContent;
    expect(text).toMatch(/Critical\s*2\s*90% and above/);
    expect(text).toMatch(/Warning\s*3\s*80% to 89%/);
    expect(text).toMatch(/Watch\s*5\s*From the watch level to 79%/);
    expect(text).toContain('Measured 28 of 40 quotas');
    expect(text).toContain('1 hour ago');
    expect(text).toContain('Critical');
  });

  test('the charts get the exact counts, the rows of the snapshot and the trend points', async () => {
    await render();
    expect(mockCharts.distribution.counts).toEqual({ critical: 2, warning: 3, watch: 5, total: 10 });
    expect(mockCharts.utilization.quotas.map((quota) => quota.service)).toEqual(['ec2', 'lambda']);
    expect(mockCharts.trend.points).toHaveLength(2);
    expect(mockCharts.trend.points[1].counts).toEqual({ critical: 2, warning: 3, watch: 5 });
  });

  test('one row per account, worst first, with the names the server gave', async () => {
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Accounts in this workload');
    expect(table.findRows()).toHaveLength(2);
    expect(table.findBodyCell(1, 1).getElement().textContent).toBe('Production');
    expect(table.findBodyCell(2, 1).getElement().textContent).toBe('Dev');
    expect(table.findBodyCell(1, 5).getElement().textContent).toBe('14 of 20');
  });

  test('an account without a name reads as the last four digits, and the hub as This account', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({ snapshot: snap({ by_account: [{ account_id: '444444444444', critical: 1 }, { account_id: 'self', alias: '', critical: 0 }], by_account_total: 2 }) })
    );
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Accounts in this workload');
    const names = table.findRows().map((_, index) => table.findBodyCell(index + 1, 1).getElement().textContent);
    expect(names).toEqual(['Account …4444', 'This account']);
  });

  test('a stale account row says Stale and an account never scanned says Never', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({ snapshot: snap({ by_account: [{ account_id: '222222222222', alias: 'Old', stale: true, scanned_at: '2026-10-12T08:00:00Z' }, { account_id: '333333333333', alias: 'Fresh', scanned_at: null }], by_account_total: 2 }) })
    );
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Accounts in this workload');
    expect(table.findBodyCell(1, 8).getElement().textContent).toContain('Stale');
    expect(table.findBodyCell(2, 8).getElement().textContent).toContain('Never');
  });

  test('the closest quotas table uses the name the server gave the account', async () => {
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Quotas closest to their limits');
    expect(table.findBodyCell(1, 2).getElement().textContent).toBe('Production');
    expect(table.findBodyCell(2, 2).getElement().textContent).toBe('Dev');
  });

  test('the closest quotas table has ten rows at most and names the account of each', async () => {
    const rows = Array.from({ length: 12 }, (_, index) => ({ account_id: '444444444444', service: 'ec2', quota_name: `Quota ${index}`, quota_code: `L-${index}`, utilization_pct: 90 - index, status: 'ERROR' }));
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: snap({ rows, rows_total: 12 }) }));
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Quotas closest to their limits');
    expect(table.findRows()).toHaveLength(10);
    expect(table.findBodyCell(1, 2).getElement().textContent).toBe('Account …4444');
    expect(table.findBodyCell(1, 3).getElement().textContent).toBe('Quota 0');
  });

  test('the services table lists the services; a service without usage data says so', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({ snapshot: snap({ by_service: [{ service: 'mediaconnect', critical: 0, warning: 0, watch: 0, inspected: 9, trackable: 0, measured: 0, errors: 0, accounts: 2 }, { service: 'ec2', critical: 2, inspected: 25, trackable: 20, measured: 19, accounts: 2 }] }) })
    );
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Services in this workload');
    const byName = Object.fromEntries(table.findRows().map((_, index) => [table.findBodyCell(index + 1, 1).getElement().textContent, table.findBodyCell(index + 1, 6).getElement().textContent]));
    expect(byName).toEqual({ mediaconnect: 'No usage data', ec2: '19 of 25' });
  });

  test('the coverage panel counts accounts and states that shared services are counted in each workload', async () => {
    await render({ approver: true });
    expect(container.textContent).toContain('Coverage');
    expect(container.textContent).toContain('Services shared with other workloads are counted in each, so these figures do not add up.');
    expect(container.textContent).toContain('Metric queries in the last scan');
  });

  test('errors of the last scan are listed without exception text', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({ snapshot: snap({ errors: [{ account_id: '222222222222', region: 'us-east-1', service: 'ec2', code: 'AccessDenied', kind: 'ClientError' }] }) })
    );
    const wrapper = await render();
    const table = tableByLabel(wrapper, 'Errors in the last scan');
    expect(table.findRows()).toHaveLength(1);
    expect(table.getElement().textContent).toContain('AccessDenied');
  });

  test('the scope container names services, Regions and the watch level', async () => {
    await render();
    expect(container.textContent).toContain('Services: ec2, lambda');
    expect(container.textContent).toContain("Regions: each account's own Regions");
    expect(container.textContent).toContain('Watch level: 60% and above');
  });

  test('the modelled cost is shown to approvers only, because it derives from fleet-wide numbers', async () => {
    await render({ approver: true });
    expect(container.textContent).toContain('Modelled: about 120 metric queries per scan, 240 scans a month, about 0.29 USD a month at list price.');
    await act(async () => root.unmount());
    root = createRoot(container);
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: snap({ cost: null }) }));
    await render();
    expect(container.textContent).not.toContain('Modelled:');
  });
});

describe('banners', () => {
  test('a fresh complete scan has none', async () => {
    await render();
    expect(bannerIds()).toEqual([]);
  });

  test('no scan yet: banner for an approver mentions Scan now, there are no charts or tables', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: null, trend: null }));
    const wrapper = await render({ approver: true });
    expect(bannerIds()).toEqual(['no-scan']);
    expect(container.textContent).toContain('No scan yet');
    expect(container.textContent).toContain('Choose Scan now to start one.');
    expect(wrapper.findAllTables()).toHaveLength(0);
    expect(mockCharts.utilization).toBeUndefined();
  });

  test('no scan yet for a viewer does not offer a button they do not have', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: null, trend: null }));
    await render();
    expect(container.textContent).not.toContain('Scan now');
  });

  test('an unreadable snapshot', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard({ snapshot: null, snapshot_unreadable: true }));
    await render();
    expect(bannerIds()).toEqual(['unreadable']);
  });

  test('every banner, in the order of docs/WORKLOADS.md', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({
        view: { full: false, accounts_visible: 3 },
        trend: null,
        trend_restricted: true,
        snapshot: snap({
          stale: true,
          age_seconds: 90000,
          scope_changed: true,
          counts: { critical: 0, warning: 0, watch: 0, inspected: 12, trackable: 0, measured: 0 },
          coverage: { partial: true, targets_expected: 3, targets_skipped: 0, targets_carried: 1, targets_never_scanned: 1, targets_pending_role: 2, entries_unmatched: 1 },
          by_service: null,
          cost: null,
        }),
      })
    );
    await render();
    expect(bannerIds()).toEqual(['no-usage-data', 'stale', 'partial', 'scope-changed', 'restricted', 'pending-role', 'unmatched']);
    const text = container.textContent;
    expect(text).toContain('No usage data. None of the 12 quotas in this workload publish usage data');
    expect(text).toContain('The last scan is 1 day old. Scans normally run every 3 hours.');
    expect(text).toContain('This scan was partial: 2 accounts were not scanned.');
    expect(text).toContain('The accounts it skipped show data from an earlier scan, or none. The next scan continues with them.');
    expect(text).toContain('The workload changed after the last scan.');
    expect(text).toContain('You see 3 of the accounts in this workload.');
    expect(text).toContain('2 accounts are waiting for their spoke role and are not scanned yet.');
    expect(text).toContain('1 selector in this workload matches no account.');
  });
});

describe('a restricted view', () => {
  const restricted = () =>
    dashboard({
      view: { full: false, accounts_visible: 3 },
      trend: null,
      trend_restricted: true,
      snapshot: snap({
        by_service: null,
        cost: null,
        coverage: { partial: false, targets_expected: 3, targets_carried: 0, targets_never_scanned: 0 },
        by_account: [{ account_id: '222222222222', alias: 'Mine', critical: 1 }],
        by_account_total: 1,
      }),
    });

  test('has no services table, no trend, no cost, and talks of the accounts the viewer may use', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(restricted());
    const wrapper = await render();
    expect(bannerIds()).toEqual(['restricted']);
    expect(tableByLabel(wrapper, 'Services in this workload')).toBeUndefined();
    expect(mockCharts.trend).toBeUndefined();
    expect(container.textContent).toContain('3 accounts in this workload');
    expect(container.textContent).toContain('Accounts you can use');
    expect(container.textContent).not.toContain('Modelled:');
    expect(container.textContent).not.toContain('Metric queries in the last scan');
  });

  test('a viewer who can use every account still gets the reduced coverage, because that is all the server sends', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(
      dashboard({ snapshot: snap({ cost: null, coverage: { partial: false, targets_expected: 2, targets_carried: 0, targets_never_scanned: 0 } }) })
    );
    await render();
    expect(container.textContent).toContain('Accounts you can use');
    expect(container.textContent).not.toContain('Skipped for lack of time');
    expect(container.textContent).not.toContain('Metric queries in the last scan');
    await act(async () => root.unmount());
    root = createRoot(container);
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboard());
    await render({ approver: true });
    expect(container.textContent).toContain('Skipped for lack of time');
    expect(container.textContent).toContain('Metric queries in the last scan');
  });

  test('never shows a number that is not in the response: the visible count is the only count', async () => {
    endpoints.fetchWorkloadDashboard.mockResolvedValue(restricted());
    await render();
    expect(container.textContent).not.toMatch(/\b50\b/);
  });
});

describe('states of the page', () => {
  test('while loading it says so', async () => {
    endpoints.fetchWorkloadDashboard.mockReturnValue(new Promise(() => undefined));
    await render();
    expect(container.textContent).toContain('Loading the workload dashboard');
  });

  test('a workload that does not exist or is hidden is the same message, with a way back', async () => {
    endpoints.fetchWorkloadDashboard.mockRejectedValue(new ApiError('Workload not found. Reference: abc-12345678.', 404, 'abc-12345678', 'workload_not_found'));
    await render({ workloadId: 'gone-0000' });
    expect(container.textContent).toContain('Workload not found');
    expect(container.textContent).toContain('This workload does not exist, or you cannot see it.');
    const back = Array.from(container.querySelectorAll('a')).find((link) => link.textContent === 'Back to Workloads');
    await act(async () => back.click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'list', workloadId: '' });
  });

  test('another failure is shown with a retry that reads again', async () => {
    endpoints.fetchWorkloadDashboard.mockRejectedValueOnce(new ApiError('The dashboard could not be read. Reference: abc-12345678.', 500, 'abc-12345678'));
    const wrapper = await render();
    expect(container.textContent).toContain('The workload dashboard could not be loaded');
    expect(container.textContent).toContain('Reference: abc-12345678.');
    await act(async () => wrapper.findAlert().findActionSlot().find('button').click());
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(2);
    expect(container.querySelector('h1').textContent).toBe('Checkout');
  });

  test('the dashboard survives a reload: a fresh page reads the same server data', async () => {
    await render();
    const first = container.textContent;
    await act(async () => root.unmount());
    root = createRoot(container);
    await render();
    expect(container.textContent).toBe(first);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(2);
  });

  test('an answer for a workload the user has already left is dropped', async () => {
    let resolveFirst;
    endpoints.fetchWorkloadDashboard.mockReturnValueOnce(new Promise((resolve) => (resolveFirst = resolve)));
    await render();
    await act(async () => root.unmount());
    root = createRoot(container);
    await render({ workloadId: 'other-0001' });
    await act(async () => resolveFirst(dashboard({ workload: rawWorkload({ workload_id: 'checkout-0a9f', name: 'Late answer' }) })));
    expect(container.textContent).not.toContain('Late answer');
  });
});

describe('actions', () => {
  test('a viewer has no Scan now and no Edit, but can ask about the workload', async () => {
    const wrapper = await render();
    expect(buttonTexts(wrapper)).not.toContain('Scan now');
    expect(buttonTexts(wrapper)).not.toContain('Edit');
    expect(buttonTexts(wrapper)).toContain('Ask about this workload');
  });

  test('an approver can edit', async () => {
    const wrapper = await render({ approver: true });
    await act(async () => button(wrapper, 'Edit').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'edit', workloadId: 'checkout-0a9f' });
  });

  test('Ask about this workload selects it for the chat and opens the chat', async () => {
    const wrapper = await render();
    await act(async () => button(wrapper, 'Ask about this workload').click());
    expect(localStorage.getItem('qs_workload_u-1')).toBe('checkout-0a9f');
    expect(onNavigate).toHaveBeenCalledWith('chat');
  });

  test('the selector shows this workload and moves to another, or back to the overview', async () => {
    const wrapper = await render();
    const select = wrapper.findSelect();
    expect(select.findTrigger().getElement().textContent).toContain('Checkout');
    await act(async () => select.openDropdown());
    await act(async () => select.selectOption(1, { expandToViewport: true }));
    expect(onNavigate).toHaveBeenLastCalledWith('dashboard');
    await act(async () => select.openDropdown());
    await act(async () => select.selectOption(2, { expandToViewport: true }));
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'workloads', view: 'detail', workloadId: 'all' });
  });

  test('there is no account selector: the accounts of a workload are part of its definition', async () => {
    await render();
    expect(container.textContent).not.toContain('Choose accounts');
  });
});

describe('Scan now on the page', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  test('polls until the new scan id shows, then the page shows the new numbers and the list is reloaded', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    const old = dashboard();
    const fresh = dashboard({ snapshot: snap({ scan_id: 'scan-new', counts: { critical: 9, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28 }, age_seconds: 5 }) });
    endpoints.fetchWorkloadDashboard.mockResolvedValueOnce(old).mockResolvedValueOnce(old).mockResolvedValueOnce(fresh);
    const wrapper = await render({ approver: true });
    expect(mockCharts.distribution.counts.critical).toBe(2);
    await act(async () => button(wrapper, 'Scan now').click());
    expect(container.textContent).toContain('Scanning Checkout. A scan of a large scope can take up to 15 minutes.');
    await act(async () => jest.advanceTimersByTime(10000));
    expect(mockCharts.distribution.counts.critical).toBe(2);
    await act(async () => jest.advanceTimersByTime(10000));
    expect(container.textContent).toContain('Scan finished. The dashboard shows the new numbers.');
    expect(mockCharts.distribution.counts.critical).toBe(9);
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2);
  });

  test('a scan requested a moment ago is said so in the words of the notice', async () => {
    endpoints.startFleetScan.mockRejectedValue(new ApiError('A scan was requested. Reference: abc-12345678.', 409, 'abc-12345678', 'scan_already_requested'));
    const wrapper = await render({ approver: true });
    await act(async () => button(wrapper, 'Scan now').click());
    expect(container.textContent).toContain('A scan of Checkout was requested a moment ago. Wait for it to finish.');
  });
});
