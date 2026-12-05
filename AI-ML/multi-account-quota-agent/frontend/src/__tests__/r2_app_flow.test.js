// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The whole console against an API double that answers with the JSON the backend handlers produce (see src/testing/appFlow.js).
// This half walks the read side: the sign-in state, the Dashboard overview from GET /workloads, Scan fleet, Chat without a workload,
// one workload dashboard, and the Accounts page with a paged answer and an organization. r2_app_flow_forms.test.js walks the rest.
import { ORG, TOTAL_ACCOUNTS, WORKLOAD, buttonByText, callsTo, installAppFlowHooks, linkByText, open, settle, state, text, tools, unlabelled } from '../testing/appFlow';

// jsdom cannot lay out charts or load the Markdown renderer; the data they are given is not what this walk checks.
jest.mock('../components/shared/QuotaUtilizationChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/dashboard/StatusDistributionChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/dashboard/StatusTrendChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/shared/useStatusColors', () => ({ __esModule: true, default: () => ({ colors: {}, probe: null }) }));
jest.mock('../components/chat/MarkdownContent', () => ({ __esModule: true, default: ({ text }) => require('react').createElement('div', null, text) }));
jest.mock('../components/chat/CodeBlock', () => ({ __esModule: true, default: ({ code }) => require('react').createElement('pre', null, code) }));
jest.mock('../components/audit/AuditTrailButton', () => ({ __esModule: true, default: () => null }));

global.IS_REACT_ACT_ENVIRONMENT = true;

installAppFlowHooks();

describe('the console against the API', () => {
  test('signed out: the sign-in page, and no call to the API', async () => {
    await open('#/dashboard', { signedIn: false });

    expect(text()).toContain('Sign in');
    expect(text()).not.toContain('All workloads');
    expect(state.requests).toEqual([]);
  });

  test('the Dashboard shows every workload of GET /workloads with its health, counts and age', async () => {
    const wrapper = await open('#/dashboard');

    expect(window.location.hash).toBe('#/dashboard');
    expect(callsTo('GET /workloads')).toHaveLength(1);
    expect(text()).toContain('All workloads');
    const table = wrapper.findAllTables().find((candidate) => candidate.getElement().querySelector('table').getAttribute('aria-label') === 'Workloads');
    const rows = table.findRows().map((row) => row.getElement().textContent);
    expect(rows).toHaveLength(2);
    const checkout = rows.find((row) => row.includes('Checkout'));
    expect(checkout).toContain('Critical');
    expect(checkout).toContain('1 hour ago');
    expect(rows.find((row) => row.includes('All accounts'))).toContain('Healthy');
    // The overview reads the counts of the API; it never adds them up across workloads.
    expect(text()).toContain('Need attention');
    expect(unlabelled()).toEqual([]);
  });

  test('Scan fleet posts an empty body for the scheduled workloads and says that the dashboards update when the scan finishes', async () => {
    let release;
    state.scanGate = new Promise((resolve) => {
      release = resolve;
    });
    const wrapper = await open('#/dashboard');

    await tools.act(async () => buttonByText(wrapper, 'Scan fleet').click());
    await settle();
    expect(text()).toContain('Starting the scan of the scheduled workloads.');
    expect(callsTo('POST /fleet/scan')[0].body).toEqual({});

    await tools.act(async () => release());
    await settle();
    expect(text()).toContain('Started a scan of the scheduled workloads. The dashboards update when it finishes');
    expect(text()).toContain('Refresh the overview');
  });

  test('Chat without a workload asks about every accessible account: the selector offers the wildcard and the request names it', async () => {
    const wrapper = await open('#/chat');

    expect(text()).not.toContain('Scoped to the workload');
    const selector = wrapper.findMultiselect();
    expect(selector.findTokens().map((token) => token.getElement().textContent)).toEqual([expect.stringContaining('All accessible accounts')]);
    const prompt = wrapper.findPromptInput();
    await tools.act(async () => prompt.setTextareaValue('How close are we to any limit?'));
    await tools.act(async () => prompt.findActionButton().click());
    await settle();

    const body = callsTo('POST /query')[0].body;
    expect(body.accounts).toEqual(['*']);
    expect(body.workload_id).toBeUndefined();
  });

  test('opening a workload shows its dashboard from GET /workloads/{id}/dashboard, and Ask about this workload opens Chat on it', async () => {
    const wrapper = await open('#/dashboard');

    await tools.act(async () => linkByText(wrapper, 'Checkout').click());
    await settle();

    expect(window.location.hash).toBe(`#/workloads/${WORKLOAD}`);
    expect(callsTo(`GET /workloads/${WORKLOAD}/dashboard`)).toHaveLength(1);
    expect(text()).toContain('Checkout');
    expect(text()).toContain('Measured 28 of 40 quotas');
    expect(text()).toContain('Member 0001');
    expect(text()).toContain('Running On-Demand vCPUs');
    expect(unlabelled()).toEqual([]);

    await tools.act(async () => buttonByText(wrapper, 'Ask about this workload').click());
    await settle();

    expect(window.location.hash).toBe('#/chat');
    expect(localStorage.getItem('qs_workload_u-1')).toContain(WORKLOAD);
    expect(text()).toContain('Scoped to the workload "Checkout"');
    expect(text()).toContain('The workload decides the accounts.');
  });

  test('the Accounts page pages the accounts and lists the organization; the directory never holds more than a sample', async () => {
    const wrapper = await open('#/accounts');

    // Directory sample (default page of 100) and the page's own first page of 50; the summary counts what the user may use.
    const firsts = callsTo('GET /accounts');
    expect(firsts.some((request) => request.query.get('limit') === '50')).toBe(true);
    expect(firsts.every((request) => !request.query.get('limit') || Number(request.query.get('limit')) <= 100)).toBe(true);
    expect(text()).toContain('Showing 50 of 1,240');
    expect(text()).toContain('Pending role');
    expect(text()).toContain('Member 0001');
    expect(wrapper.findAllTables()[0].findRows().length).toBeLessThanOrEqual(50);

    // Load more asks for the next page with the opaque token the API returned.
    await tools.act(async () => buttonByText(wrapper, 'Load more').click());
    await settle();
    expect(text()).toContain('Showing 100 of 1,240');
    expect(callsTo('GET /accounts').some((request) => request.query.get('next_token') === btoa('50'))).toBe(true);

    // The Organizations tab (approver) lists the organization; an organization that was never synced reads Never synced.
    await tools.act(async () => wrapper.findTabs().findTabLinkById('organizations').click());
    await settle();
    expect(callsTo('GET /organizations')).toHaveLength(1);
    expect(text()).toContain('Acme');
    expect(text()).toContain(ORG);
    expect(text()).toContain('Never synced');
    expect(text()).not.toContain('Not imported yet');
    expect(unlabelled()).toEqual([]);
  });
});
