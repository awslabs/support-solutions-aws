// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The Dashboard as the overview of all workloads: the selector, the overview first, and today's content below it.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider } from '../../components/accounts/AccountDirectory';
import { WorkloadDirectoryProvider } from '../../components/workloads/WorkloadDirectory';
import DashboardPage from '../DashboardPage';
import { normalizeAccounts } from '../../lib/accounts';
import { ApiError } from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { normalizeWorkloadList } from '../../lib/workloads';
import { rawAllWorkload, rawList, rawWorkload } from '../../testing/workloadFixtures';

jest.mock('../../lib/endpoints');
jest.mock('../../components/shared/QuotaUtilizationChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/dashboard/StatusDistributionChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/dashboard/StatusTrendChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/shared/useStatusColors', () => ({ __esModule: true, default: () => ({ colors: {}, probe: null }) }));

global.IS_REACT_ACT_ENVIRONMENT = true;

const REGISTRY = normalizeAccounts({ accounts: [{ account_id: 'self', alias: 'This account', is_hub: true, status: 'active' }] });
const RUN = {
  pipeline_id: 'run-0001-aaaa',
  ts: Date.parse('2026-10-09T10:00:00Z'),
  config: { region: 'us-east-1' },
  steps: {
    detect: { quotas_found: 1, quotas: [{ account_id: 'self', region: 'us-east-1', service: 'ec2', quota_name: 'Running On-Demand vCPUs', quota_code: 'L-1216C47A', status: 'ERROR', utilization_pct: 96 }] },
    predict: { urgent_count: 0, predictions: [] },
    report: { severity: 'CRITICAL', summary: 'ok' },
  },
};

let container;
let root;
const onNavigate = jest.fn();
const notify = jest.fn();

async function render({ runHistory = [RUN], approver = false } = {}) {
  await act(async () => {
    root.render(
      <AccountDirectoryProvider user={{ sub: 'u-1', email: 'a@example.com', groups: [] }}>
        <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
          <DashboardPage runHistory={runHistory} onNavigate={onNavigate} approver={approver} notify={notify} />
        </WorkloadDirectoryProvider>
      </AccountDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const list = (...workloads) => normalizeWorkloadList(rawList({ workloads }));

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchAccounts.mockResolvedValue(REGISTRY);
  endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), rawWorkload({ workload_id: 'shop-ab12', name: 'Shop' })));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

describe('Dashboard with workloads', () => {
  test('the overview comes first, with the table of workloads, and the pipeline run sits under its own section', async () => {
    const wrapper = await render();
    expect(container.textContent).toContain('All workloads');
    const tables = wrapper.findAllTables().map((table) => table.getElement().getAttribute('aria-label') || table.getElement().querySelector('table').getAttribute('aria-label'));
    expect(tables[0]).toBe('Workloads');
    expect(wrapper.findTable().findRows()).toHaveLength(2);
    const section = wrapper.findExpandableSection();
    expect(section.findHeader().getElement().textContent).toContain('Latest pipeline run in this browser');
    expect(section.getElement().textContent).toContain('Latest run');
    expect(section.findExpandedContent().getElement().textContent).toContain('Running On-Demand vCPUs');
  });

  test('the section is collapsed when there is no run in this browser yet, and says so when opened', async () => {
    const wrapper = await render({ runHistory: [] });
    const section = wrapper.findExpandableSection();
    expect(section.findExpandedContent()).toBeNull();
    await act(async () => section.findHeader().click());
    expect(section.getElement().textContent).toContain('No pipeline runs yet');
  });

  test('choosing a workload in the selector opens its dashboard', async () => {
    const wrapper = await render();
    const select = wrapper.findSelect();
    expect(select.findTrigger().getElement().textContent).toContain('All workloads');
    await act(async () => select.openDropdown({}));
    await act(async () => select.selectOption(3, { expandToViewport: true }));
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'shop-ab12' });
  });

  test('choosing a name in the table opens that workload', async () => {
    const wrapper = await render();
    await act(async () => wrapper.findTable().findBodyCell(1, 1).find('a').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'all' });
  });

  test('the fleet scan button is still offered to approvers only', async () => {
    const asViewer = await render();
    expect(asViewer.findAllButtons().map((b) => b.getElement().textContent.trim())).not.toContain('Scan fleet');
    await act(async () => root.unmount());
    root = createRoot(container);
    const asApprover = await render({ approver: true });
    expect(asApprover.findAllButtons().map((b) => b.getElement().textContent.trim())).toContain('Scan fleet');
  });

  test('the overview survives a reload because it reads the server: a fresh page shows the same rows', async () => {
    await render({ runHistory: [] });
    await act(async () => root.unmount());
    root = createRoot(container);
    const wrapper = await render({ runHistory: [] });
    expect(wrapper.findTable().findRows()).toHaveLength(2);
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2);
  });
});

describe('the overview is current', () => {
  afterEach(() => jest.restoreAllMocks());

  // The directory stays mounted while the page is left and opened again, as it is in the application.
  const tree = (showPage) => (
    <AccountDirectoryProvider user={{ sub: 'u-1', email: 'a@example.com', groups: [] }}>
      <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
        {showPage && <DashboardPage runHistory={[]} onNavigate={onNavigate} notify={notify} />}
      </WorkloadDirectoryProvider>
    </AccountDirectoryProvider>
  );
  const reopen = async () => {
    await act(async () => root.render(tree(false)));
    await act(async () => root.render(tree(true)));
  };

  test('opening the Dashboard soon after the last read adds no request, and opening it a minute later reads again', async () => {
    const now = jest.spyOn(Date, 'now').mockReturnValue(5000000);
    await act(async () => root.render(tree(true)));
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    now.mockReturnValue(5000000 + 10000);
    await reopen();
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    now.mockReturnValue(5000000 + 61000);
    await reopen();
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2);
  });
});

describe('Dashboard without workloads', () => {
  test('is exactly today: no overview, no selector, no section', async () => {
    endpoints.fetchWorkloads.mockResolvedValue(list());
    const wrapper = await render();
    expect(container.textContent).not.toContain('All workloads');
    expect(wrapper.findExpandableSection()).toBeNull();
    expect(wrapper.findSelect()).toBeNull();
    expect(container.textContent).toContain('Latest run');
    expect(container.textContent).toContain('Fleet');
  });

  test('a failed load keeps today\'s page and offers a retry', async () => {
    endpoints.fetchWorkloads.mockRejectedValueOnce(new ApiError('The workloads could not be read. Reference: abc-12345678.', 500, 'abc-12345678'));
    const wrapper = await render();
    expect(container.textContent).toContain('The workloads could not be loaded');
    expect(container.textContent).toContain('Reference: abc-12345678.');
    expect(container.textContent).toContain('Latest run');
    endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload()));
    await act(async () => wrapper.findAlert().findActionSlot().find('button').click());
    expect(container.textContent).toContain('All workloads');
  });
});
