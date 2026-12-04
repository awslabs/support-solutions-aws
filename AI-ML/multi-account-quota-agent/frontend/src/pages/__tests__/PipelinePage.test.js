// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider } from '../../components/accounts/AccountDirectory';
import PipelinePage from '../PipelinePage';
import { normalizeAccountSummary, normalizeAccounts } from '../../lib/accounts';
import * as api from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { SUMMARY_RAW, accountId, rawAccounts } from '../../testing/accountFixtures';

jest.mock('../../lib/endpoints');
jest.mock('../../lib/useCatalog', () => ({
  useCatalog: () => ({
    catalog: {
      fromApi: true,
      services: [
        { code: 'ec2', name: 'Amazon EC2', category: 'Compute', isDefault: true },
        { code: 'lambda', name: 'AWS Lambda', category: 'Compute', isDefault: true },
      ],
    },
    loading: false,
    error: '',
  }),
}));
jest.mock('../../components/chat/CodeBlock', () => ({
  __esModule: true,
  default: ({ code }) => require('react').createElement('pre', null, code),
}));
jest.mock('../../components/pipeline/PipelineResults', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/pipeline/PipelineSteps', () => ({ __esModule: true, default: () => null }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();

async function mount() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () =>
    root.render(
      <AccountDirectoryProvider user={{ sub: 'u-1', email: 'a@example.com', groups: [] }}>
        <PipelinePage runHistory={[]} setRunHistory={() => undefined} notify={notify} />
      </AccountDirectoryProvider>
    )
  );
  return createWrapper(container);
}

const run = async (wrapper) => {
  const button = wrapper.findAllButtons().find((candidate) => /^Run pipeline$/.test(candidate.getElement().textContent.trim()));
  await act(async () => button.click());
};

const COMPLETE = (extra = {}) => ({
  status: 'complete',
  pipeline_id: 'p-12345678',
  config: { threshold_pct: 60 },
  steps: { detect: { quotas: [], quotas_found: 0 }, report: { severity: 'HEALTHY', summary: 'ok' } },
  ...extra,
});

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: [{ account_id: 'self', is_hub: true }, ...rawAccounts(99)] }));
  endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ ...SUMMARY_RAW, total: 1000 }));
  jest.spyOn(api, 'apiPost');
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.restoreAllMocks();
});

describe('PipelinePage with many accounts', () => {
  test('asks for every accessible account with the wildcard, never a list of ids', async () => {
    api.apiPost.mockResolvedValue({ status: 200, data: COMPLETE(), correlationId: 'c-12345678' });
    const wrapper = await mount();
    await run(wrapper);
    expect(api.apiPost).toHaveBeenCalledTimes(1);
    expect(api.apiPost.mock.calls[0][0]).toBe('/pipeline');
    expect(api.apiPost.mock.calls[0][1].accounts).toEqual(['*']);
  });

  test('sends the organization or OU the user chose', async () => {
    api.apiPost.mockResolvedValue({ status: 200, data: COMPLETE(), correlationId: 'c-12345678' });
    const wrapper = await mount();
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());
    await act(async () => select.selectOptionByValue('o-abcde12345', { expandToViewport: true }));
    await run(wrapper);
    expect(api.apiPost.mock.calls[0][1].accounts).toEqual(['o-abcde12345']);
  });

  test('tells the user when the selection matched more accounts than a run can use, and the notice can be dismissed', async () => {
    api.apiPost.mockResolvedValue({ status: 200, data: COMPLETE({ config: { threshold_pct: 60, selection: { matched: 300, used: 25, truncated: true } } }), correlationId: 'c-12345678' });
    const wrapper = await mount();
    expect(container.textContent).not.toContain('Your selection matches');
    await run(wrapper);
    expect(container.textContent).toContain('Your selection matches 300 accounts. Interactive questions and runs use the first 25. Choose an organizational unit, or create a workload for scheduled coverage.');
    await act(async () => wrapper.findAllAlerts().find((alert) => alert.getElement().textContent.includes('Your selection matches')).findDismissButton().click());
    expect(container.textContent).not.toContain('Your selection matches');
  });

  test('the next run clears the notice when its answer reports no truncation', async () => {
    api.apiPost
      .mockResolvedValueOnce({ status: 200, data: COMPLETE({ selection: { matched: 300, used: 25, truncated: true } }), correlationId: 'c-12345678' })
      .mockResolvedValueOnce({ status: 200, data: COMPLETE(), correlationId: 'c-12345679' });
    const wrapper = await mount();
    await run(wrapper);
    expect(container.textContent).toContain('Your selection matches 300 accounts.');
    await run(wrapper);
    expect(container.textContent).not.toContain('Your selection matches');
  });

  test('a refused selection is explained and offers to use every accessible account', async () => {
    localStorage.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', selectors: [accountId(5)] }));
    api.apiPost
      .mockResolvedValueOnce({ status: 404, data: { error: 'account_not_found', message: 'One or more selected accounts are not available to you' }, correlationId: 'c-12345678' })
      .mockResolvedValueOnce({ status: 200, data: COMPLETE(), correlationId: 'c-12345679' });
    const wrapper = await mount();
    await run(wrapper);

    expect(api.apiPost.mock.calls[0][1].accounts).toEqual([accountId(5)]);
    const alert = wrapper.findAllAlerts().find((candidate) => candidate.getElement().textContent.includes('Pipeline run failed'));
    expect(alert.getElement().textContent).toContain('Part of your account selection cannot be used right now');
    expect(alert.getElement().textContent).not.toContain('not available to you');
    expect(notify).toHaveBeenCalledWith({ type: 'error', content: expect.stringContaining('Part of your account selection') });

    await act(async () => alert.findActionSlot().findButton().click());
    expect(container.textContent).not.toContain('Pipeline run failed');
    expect(localStorage.getItem('qs_accounts_u-1')).toBeNull();
    await run(wrapper);
    expect(api.apiPost.mock.calls[1][1].accounts).toEqual(['*']);
  });

  test('another failure has no such button', async () => {
    api.apiPost.mockResolvedValue({ status: 500, data: { error: 'internal' }, correlationId: 'c-12345678' });
    const wrapper = await mount();
    await run(wrapper);
    const alert = wrapper.findAllAlerts().find((candidate) => candidate.getElement().textContent.includes('Pipeline run failed'));
    expect(alert.findActionSlot()).toBeNull();
  });
});
