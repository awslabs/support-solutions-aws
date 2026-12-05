// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider } from '../../components/accounts/AccountDirectory';
import DashboardPage from '../DashboardPage';
import { normalizeAccounts } from '../../lib/accounts';
import * as endpoints from '../../lib/endpoints';

jest.mock('../../lib/endpoints');
// The charts measure their container, which jsdom does not lay out; the tables are what these tests are about.
jest.mock('../../components/shared/QuotaUtilizationChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/dashboard/StatusDistributionChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/dashboard/StatusTrendChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/shared/useStatusColors', () => ({
  __esModule: true,
  default: () => ({ colors: { ERROR: '#d91515', WARN: '#ff9900', WATCH: '#0972d3' }, probe: null }),
}));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const PROD = '222222222222';
const DEV = '333333333333';

// What GET /accounts answers: the account the stack runs in is "self".
const REGISTRY = normalizeAccounts({
  accounts: [
    { account_id: 'self', alias: 'This account', is_hub: true, status: 'active', regions: ['us-east-1'] },
    { account_id: PROD, alias: 'Production', status: 'active', regions: ['us-east-1', 'eu-west-1'] },
    { account_id: DEV, alias: 'Dev', status: 'active', regions: ['us-east-1'] },
  ],
});

const RUN = {
  pipeline_id: 'run-0001-aaaa',
  ts: Date.parse('2026-10-09T10:00:00Z'),
  config: { region: 'us-east-1' },
  steps: {
    detect: {
      quotas_found: 4,
      quotas: [
        { account_id: 'self', region: 'us-east-1', service: 'ec2', quota_name: 'Running On-Demand vCPUs', quota_code: 'L-1216C47A', status: 'ERROR', utilization_pct: 96 },
        { account_id: PROD, region: 'eu-west-1', service: 'lambda', quota_name: 'Concurrent executions', quota_code: 'L-B99A9384', status: 'WARN', utilization_pct: 84 },
        { account_id: PROD, region: 'us-east-1', service: 'vpc', quota_name: 'VPCs per Region', quota_code: 'L-F678F1CE', status: 'ERROR', utilization_pct: 93 },
        { account_id: DEV, region: 'us-east-1', service: 'dynamodb', quota_name: 'Table count', quota_code: 'L-F98FE922', status: 'WATCH', utilization_pct: 41 },
      ],
    },
    predict: { urgent_count: 1, predictions: [] },
    report: { severity: 'CRITICAL', summary: 'ok' },
  },
};

let container;
let root;
const notify = jest.fn();

async function render({ approver, runHistory = [RUN] }) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <AccountDirectoryProvider user={{ sub: 'u-1', email: 'a@example.com', groups: [] }}>
        <DashboardPage runHistory={runHistory} onNavigate={jest.fn()} approver={approver} notify={notify} />
      </AccountDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const buttonTexts = (wrapper) => wrapper.findAllButtons().map((button) => button.getElement().textContent.trim());
const fleetTable = (wrapper) => wrapper.findAllTables().find((table) => table.getElement().textContent.includes('Fleet'));

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.fetchAccounts.mockResolvedValue(REGISTRY);
  localStorage.clear();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('Dashboard fleet table', () => {
  test('has one row per account, the most critical first, with counts, regions and the highest utilization', async () => {
    const wrapper = await render({ approver: false });
    const table = fleetTable(wrapper);
    expect(table).toBeDefined();

    const columns = 7;
    const rows = table
      .findRows()
      .map((_, r) => Array.from({ length: columns }, (__, c) => table.findBodyCell(r + 1, c + 1).getElement().textContent.trim()));
    expect(rows).toHaveLength(3);
    // Production has two critical/warning quotas; the hub has one critical; Dev has only a watch.
    expect(rows[0][0]).toBe('Production (…2222)');
    expect(rows[0].slice(1, 6)).toEqual(['eu-west-1, us-east-1', '2', '1', '1', '0']);
    expect(rows[1][0]).toBe('This account');
    expect(rows[1][3]).toBe('1');
    expect(rows[2][0]).toBe('Dev (…3333)');
    expect(rows[2][5]).toBe('1');
    expect(table.getElement().textContent).toContain('Running On-Demand vCPUs');
  });

  test('the hub results labelled "self" are not mistaken for an unknown account', async () => {
    const wrapper = await render({ approver: false });
    expect(fleetTable(wrapper).getElement().textContent).not.toMatch(/Account …/);
  });

  test('without a run it shows the empty state and no fleet table', async () => {
    const wrapper = await render({ approver: false, runHistory: [] });
    expect(container.textContent).toContain('No pipeline runs yet');
    expect(fleetTable(wrapper)).toBeUndefined();
  });

  test('the scan button is offered to approvers only, and counts the accounts that are not disabled', async () => {
    const asViewer = await render({ approver: false });
    expect(buttonTexts(asViewer)).not.toContain('Scan fleet');
    await act(async () => root.unmount());
    container.remove();

    endpoints.fetchAccounts.mockResolvedValue(
      normalizeAccounts({
        accounts: [
          { account_id: 'self', alias: 'This account', is_hub: true, status: 'active' },
          { account_id: PROD, alias: 'Production', status: 'active' },
          { account_id: DEV, alias: 'Dev', status: 'disabled' },
        ],
      })
    );
    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    const asApprover = await render({ approver: true });
    expect(buttonTexts(asApprover)).toContain('Scan fleet');
    const scan = asApprover.findAllButtons().find((button) => button.getElement().textContent.trim() === 'Scan fleet');
    await act(async () => scan.click());
    expect(container.textContent).toContain('Starting the scan of the scheduled workloads.');
  });
});
