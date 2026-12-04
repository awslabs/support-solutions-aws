// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Places where the console and the API disagreed when the two were written in parallel (found by the integration review of
// the frontend layer against the backend handlers): each test states the API behaviour it relies on.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AddOrganizationWizard from '../components/accounts/AddOrganizationWizard';
import { countMatchingAccounts, RESOLVE_SELECTOR_LIMIT } from '../components/workloads/WorkloadWizard';
import { ApiError } from '../lib/api';
import ModelPanel from '../components/about/ModelPanel';
import ScopePicker from '../components/workloads/ScopePicker';
import { normalizeModel } from '../lib/model';
import { normalizeAccountSummary, normalizeOrganization, syncState } from '../lib/accounts';
import * as endpoints from '../lib/endpoints';
import { rawOrganization, ORG } from '../testing/accountFixtures';

jest.mock('../lib/endpoints');
jest.mock('../components/chat/CodeBlock', () => ({ __esModule: true, default: ({ code }) => require('react').createElement('pre', null, code) }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

describe('GET /accounts search text', () => {
  const real = jest.requireActual('../lib/endpoints');
  const { configure, jsonResponse, storeTokens } = jest.requireActual('../testing/helpers');

  beforeEach(() => {
    localStorage.clear();
    configure();
    storeTokens();
    global.fetch = jest.fn(async () => jsonResponse({ accounts: [], total: 0 }));
  });

  test('the API answers 400 for a search text over 64 characters, so the console sends at most 64', async () => {
    await real.fetchAccountsPage({ q: 'x'.repeat(200) });
    const url = new URL(fetch.mock.calls[0][0]);
    expect(url.searchParams.get('q')).toHaveLength(real.MAX_SEARCH_CHARS);
    expect(real.MAX_SEARCH_CHARS).toBe(64);
  });

  test('a short text, and no text, are sent as typed', async () => {
    await real.fetchAccountsPage({ q: 'prod' });
    await real.fetchAccountsPage({});
    expect(new URL(fetch.mock.calls[0][0]).searchParams.get('q')).toBe('prod');
    expect(new URL(fetch.mock.calls[1][0]).searchParams.has('q')).toBe(false);
  });
});

describe('the sync status of an organization that was never synced', () => {
  test('the API writes "never" and the console reads it as no status', () => {
    const org = normalizeOrganization(rawOrganization({ sync: { status: 'never', phase: '', import_confirmed: false } }));
    expect(org.sync.status).toBe('');
    expect(syncState(org)).toBe('never');
  });

  test('a real status is kept', () => {
    expect(normalizeOrganization(rawOrganization({ sync: { status: 'running', phase: 'write' } })).sync.status).toBe('running');
  });
});

describe('the number of accounts a workload scope matches', () => {
  const refused = () => new ApiError('One or more selected accounts are not available to you', 404, 'c-1', 'account_not_found');
  // A fleet in which only these selectors match anything; the API refuses (404) a request in which ANY selector matches nothing.
  const fleet = { '222222222222': ['222222222222'], 'o-abc1234567': ['222222222222', '333333333333', '444444444444'] };
  let calls;
  const resolve = async (selectors) => {
    calls += 1;
    if (selectors.some((selector) => !fleet[selector])) throw refused();
    const ids = new Set(selectors.flatMap((selector) => fleet[selector]));
    return { accountIds: [], matched: ids.size, truncated: false };
  };

  beforeEach(() => {
    calls = 0;
  });

  test('selectors that all match are counted in one request', async () => {
    expect(await countMatchingAccounts(['222222222222', 'o-abc1234567'], resolve)).toBe(3);
    expect(calls).toBe(1);
  });

  test('a selector that matches nothing does not turn the count into 0', async () => {
    expect(await countMatchingAccounts(['222222222222', '999999999999', 'o-abc1234567'], resolve)).toBe(3);
  });

  test('when no selector matches the count is 0, and a different failure is not hidden', async () => {
    expect(await countMatchingAccounts(['999999999999'], resolve)).toBe(0);
    await expect(countMatchingAccounts(['222222222222'], async () => { throw new ApiError('boom', 500, 'c-2'); })).rejects.toThrow('boom');
  });

  test('more than the 25 selectors a request may carry cannot be counted, and an empty scope is 0', async () => {
    const many = Array.from({ length: RESOLVE_SELECTOR_LIMIT + 1 }, (_, index) => String(100000000000 + index));
    expect(await countMatchingAccounts(many, resolve)).toBeNull();
    expect(calls).toBe(0);
    expect(await countMatchingAccounts([], resolve)).toBe(0);
  });
});

describe('registering an organization is refused with a 409', () => {
  let container;
  let root;

  async function mountAndRegister() {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => root.render(<AddOrganizationWizard orgId={ORG} notify={jest.fn()} onClose={jest.fn()} onChanged={jest.fn()} />));
    const wrapper = createWrapper(container);
    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
    await act(async () => wrapper.findWizard().findPrimaryButton().click());
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('all').click());
    await act(async () => wrapper.findWizard().findPrimaryButton().click());
    return wrapper;
  }

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  test('organizations_disabled gives the instruction to set AllowedOrganizationIds', async () => {
    endpoints.registerOrganization.mockRejectedValue(new ApiError('Organization onboarding is off. Reference: r-1.', 409, 'r-1', 'organizations_disabled'));
    await mountAndRegister();
    expect(container.textContent).toContain('Set the stack parameter AllowedOrganizationIds');
  });

  test('another 409 shows its own message, not the instruction for a switched-off feature', async () => {
    endpoints.registerOrganization.mockRejectedValue(new ApiError('At most 10 organizations can be registered. Reference: r-2.', 409, 'r-2', 'organization_limit_reached'));
    await mountAndRegister();
    expect(container.textContent).toContain('At most 10 organizations can be registered.');
    expect(container.textContent).not.toContain('Set the stack parameter AllowedOrganizationIds');
  });
});

describe('the workload scope picker reads the organizations of the accounts summary', () => {
  // D2's picker consumes what D1's normalizer makes of GET /accounts/summary (api/admin.py accounts_summary), not a copy of the wire shape.
  const wire = {
    total: 1240,
    standalone: 1,
    organizations: [{ org_id: 'o-abcdef1234', alias: 'Acme', accounts: 1239, by_status: { active: 1100, pending_role: 139, disabled: 0, error: 0 }, ous: [{ ou_id: 'ou-ab12-11111111', name: 'Production', accounts: 900 }] }],
  };
  let container;
  let root;

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    document.body.innerHTML = '';
  });

  test('the organization and its units are offered, and choosing the organization stores its id', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(wire));
    endpoints.fetchAccountsPage.mockResolvedValue({ accounts: [], total: 0, nextToken: '' });
    endpoints.fetchOus.mockResolvedValue([]);
    const onChange = jest.fn();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => root.render(<ScopePicker value={['*']} onChange={onChange} />));
    const wrapper = createWrapper(container);
    await act(async () => wrapper.findRadioGroup().findInputByValue('some').click());
    const select = wrapper.findMultiselect();
    await act(async () => select.openDropdown());

    const labels = select.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent);
    expect(labels).toEqual(expect.arrayContaining(['Acme', 'Production']));
  });
});

describe('the model panel and the scan model', () => {
  // api/model_settings.py: the scan role reports prompt_caching false (the scan summary never sends a cache point), also for Claude.
  const role = { status: 'ok', model_id: 'global.anthropic.claude-sonnet-4-6', kind: 'profile', routing: 'global', family: 'claude', region: 'us-east-1', prompt_caching: true, temperature: true, thinking_by_default: false, max_output_tokens: 1536, degraded: [], price: { input_usd_per_million: 3.0, output_usd_per_million: 15.0 }, price_status: 'set' };
  let container;
  let root;

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
  });

  test('a Claude scan model is not said to be "not used for this model family"', async () => {
    endpoints.fetchModel.mockResolvedValue(normalizeModel({ chat: role, scan: { ...role, prompt_caching: false, same_as_chat: true } }));
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => root.render(<ModelPanel />));
    await act(async () => undefined);

    const rows = createWrapper(container).findTable().findRows().map((row) => row.getElement().textContent);
    expect(rows[0]).toContain('On');
    expect(rows[1]).toContain('Off (the scan summary does not use it)');
    expect(rows[1]).not.toContain('not used for this model family');
  });
});
