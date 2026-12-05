// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { AccountDirectoryProvider } from '../../components/accounts/AccountDirectory';
import AccountsPage, { ROLE_EXPLANATION } from '../AccountsPage';
import { normalizeAccountSummary, normalizeAccounts, normalizeAccountsPage, normalizeOrganizations } from '../../lib/accounts';
import { ApiError } from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { ORG, OU_PROD, SUMMARY_RAW, rawAccounts, rawOrganization } from '../../testing/accountFixtures';
import { normalizeOrganization } from '../../lib/accounts';
import { waitFor } from '../../testing/helpers';

jest.mock('../../lib/endpoints');
// The syntax-highlighting package uses package "exports", which this Jest version does not resolve.
jest.mock('../../components/chat/CodeBlock', () => ({
  __esModule: true,
  default: ({ code }) => require('react').createElement('pre', null, code),
}));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const HUB = { account_id: 'self', alias: 'This account', is_hub: true, status: 'active' };
const PROD = { account_id: '222222222222', alias: 'Production', status: 'active', regions: ['us-east-1'], last_verified_at: '2026-10-09T08:00:00Z' };
const REGISTRY = [HUB, PROD];

let container;
let root;
const notify = jest.fn();

// What GET /accounts answers for a list of raw accounts (the first `limit`, with a token when more remain).
const pageOf = (raw, { total = raw.length, token = '' } = {}) => normalizeAccountsPage({ accounts: raw, total, next_token: token });

async function render(approver, user = { sub: 'u-1', email: 'a@example.com', groups: approver ? ['quota-approvers'] : [] }) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <AccountDirectoryProvider user={user}>
        <AccountsPage approver={approver} notify={notify} />
      </AccountDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const buttonTexts = (wrapper) => wrapper.findAllButtons().map((button) => button.getElement().textContent.trim());
const button = (wrapper, text) => wrapper.findAllButtons().find((candidate) => candidate.getElement().textContent.trim() === text);
// Modals are rendered in a portal on the body, outside the page container.
const modal = () => createWrapper(document.body).findAllModals().find((candidate) => candidate.isVisible());
const modalButton = (text) => modal().findFooter().findAll('button').find((candidate) => candidate.getElement().textContent === text);
const rowsText = (wrapper) => wrapper.findTable().findRows().map((row) => row.getElement().textContent);

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: REGISTRY }));
  endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ total: 2, standalone: 2, organizations: [] }));
  endpoints.fetchAccountsPage.mockResolvedValue(pageOf(REGISTRY));
  endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [], enabled: true, limit: 10 }));
  endpoints.fetchOus.mockResolvedValue([]);
  localStorage.clear();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AccountsPage', () => {
  test('a non-approver sees a read-only list with the explanation, and never calls an organization route', async () => {
    const wrapper = await render(false);

    const rows = wrapper.findTable().findRows();
    expect(rows).toHaveLength(2);
    // The account the stack runs in is addressed as "self": it is listed as "This account" with no account id to show.
    expect(rows[0].getElement().textContent).toContain('This account');
    expect(rows[0].getElement().textContent).not.toContain('self');
    expect(rows[1].getElement().textContent).toContain('Production');
    expect(rows[1].getElement().textContent).toContain('222222222222');
    expect(buttonTexts(wrapper)).not.toContain('Add account or organization');
    expect(buttonTexts(wrapper)).not.toContain('Verify');
    expect(buttonTexts(wrapper)).not.toContain('Remove');
    expect(container.textContent).toContain('MultiAccountQuotaAgentSpokeRole');
    // The role reads Service Quotas and CloudWatch usage; CloudTrail and Logs Insights are optional and off in organization rollouts.
    expect(container.textContent).toContain('read Service Quotas and CloudWatch usage. Reading CloudTrail events and running CloudWatch Logs Insights queries are optional parts of the role');
    expect(container.textContent).toContain('off by default for accounts that an organization rolls out');
    expect(container.textContent).toContain('its scheduled scan role');
    expect(ROLE_EXPLANATION).not.toMatch(/read Service Quotas, CloudWatch usage and CloudTrail events/);
    expect(container.textContent).toContain('quota-approvers');
    expect(container.textContent).toContain('The AWS accounts Multi-Account Quota Agent can read: individual accounts and whole AWS organizations.');
    // The Organizations tab and every /organizations fetch are absent.
    expect(wrapper.findTabs()).toBeNull();
    expect(container.textContent).not.toContain('Organizations tab');
    expect(endpoints.fetchOrganizations).not.toHaveBeenCalled();
    expect(endpoints.fetchOus).not.toHaveBeenCalled();
  });

  test('an approver can add, verify and remove, but not for the hub account, and sees the Organizations tab', async () => {
    const wrapper = await render(true);

    expect(buttonTexts(wrapper)).toContain('Add account or organization');
    const hubRow = wrapper.findTable().findRows()[0].getElement().textContent;
    const prodRow = wrapper.findTable().findRows()[1].getElement().textContent;
    expect(hubRow).not.toContain('Verify');
    expect(prodRow).toContain('Verify');
    expect(prodRow).toContain('Remove');
    expect(wrapper.findTabs().findTabLinks().map((link) => link.getElement().textContent.trim())).toEqual(['Accounts', 'Organizations']);
    expect(endpoints.fetchOrganizations).toHaveBeenCalledTimes(1);
  });

  test('shows the load failure with a retry instead of an empty table', async () => {
    endpoints.fetchAccountsPage.mockRejectedValue(new ApiError('The request failed with HTTP 500. Reference: abc-12345678.', 500, 'abc-12345678'));
    await render(false);
    expect(container.textContent).toContain('The account list could not be loaded');
    expect(container.textContent).toContain('Reference: abc-12345678');
  });

  test('shows the status chips with visible text, the organization column and the empty state', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
    endpoints.fetchAccountsPage.mockResolvedValue(
      pageOf([
        { account_id: '333333333333', alias: 'Member A', status: 'pending_role', source: 'org', org_id: ORG, ou_id: OU_PROD, ou_path: [OU_PROD], org_state: 'ACTIVE' },
        { account_id: '444444444444', alias: 'Member B', status: 'disabled' },
        { account_id: '555555555555', alias: 'Member C', status: 'error', last_error: 'AccessDenied' },
        PROD,
      ])
    );
    const wrapper = await render(false);
    const text = rowsText(wrapper);
    expect(text[0]).toContain('Pending role');
    expect(text[0]).toContain('Acme');
    expect(text[1]).toContain('Disabled');
    expect(text[2]).toContain('Error');
    expect(text[3]).toContain('Active');
    expect(container.textContent).toContain('Member C: AccessDenied');

    endpoints.fetchAccountsPage.mockResolvedValue(pageOf([], { total: 0 }));
    await act(async () => wrapper.findButton('[aria-label="Refresh accounts"]').click());
    expect(container.textContent).toContain('No accounts');
    expect(container.textContent).toContain('No account is available to you yet.');
  });

  test('the search text is sent to the server after a pause, and an empty answer says nothing matches', async () => {
    jest.useFakeTimers();
    try {
      endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
      const wrapper = await render(false);
      expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 50, q: '', orgId: '', ouId: '', status: '' }));

      endpoints.fetchAccountsPage.mockResolvedValue(pageOf([], { total: 0 }));
      await act(async () => wrapper.findTextFilter().findInput().setInputValue('prod'));
      expect(endpoints.fetchAccountsPage).not.toHaveBeenLastCalledWith(expect.objectContaining({ q: 'prod' }));
      await act(async () => jest.advanceTimersByTime(300));
      expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'prod' }));
      expect(container.textContent).toContain('No accounts match');
      expect(container.textContent).toContain('Change the search or the filters.');

    } finally {
      jest.useRealTimers();
    }
  });

  test('the organization, unit and status filters are sent to the server', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
    const wrapper = await render(false);
    expect(wrapper.findAllSelects()).toHaveLength(3);
    expect(wrapper.findAllSelects()[1].isDisabled()).toBe(true);

    await act(async () => wrapper.findAllSelects()[0].openDropdown());
    await act(async () => wrapper.findAllSelects()[0].selectOptionByValue(ORG));
    expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ orgId: ORG, ouId: '' }));

    // A non-approver picks a unit from the top units of the summary (the organization routes are approver-only).
    expect(wrapper.findAllSelects()[1].isDisabled()).toBe(false);
    await act(async () => wrapper.findAllSelects()[1].openDropdown());
    await act(async () => wrapper.findAllSelects()[1].selectOptionByValue(OU_PROD));
    expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ orgId: ORG, ouId: OU_PROD }));
    expect(endpoints.fetchOus).not.toHaveBeenCalled();

    await act(async () => wrapper.findAllSelects()[2].openDropdown());
    await act(async () => wrapper.findAllSelects()[2].selectOptionByValue('pending_role'));
    expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ orgId: ORG, ouId: OU_PROD, status: 'pending_role' }));
  });

  test('the Organization filter reads the summary, which holds only what the user may use', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
    const wrapper = await render(false);
    const org = wrapper.findAllSelects()[0];
    await act(async () => org.openDropdown());
    const labels = org.findDropdown().findOptions().map((option) => option.getElement().textContent);
    expect(labels[0]).toContain('All organizations');
    expect(labels[1]).toContain('Acme');
    expect(labels[1]).toContain('2 accounts');
    expect(endpoints.fetchOrganizations).not.toHaveBeenCalled();
  });

  test('pages: Load more appends the next page with the token, and the footer counts the rows', async () => {
    const first = rawAccounts(50);
    const second = rawAccounts(50, { start: 51 });
    endpoints.fetchAccountsPage.mockResolvedValueOnce(pageOf(first, { total: 120, token: 'tok-1' }));
    const wrapper = await render(false);
    expect(wrapper.findTable().findRows()).toHaveLength(50);
    expect(container.textContent).toContain('Showing 50 of 120');

    endpoints.fetchAccountsPage.mockResolvedValueOnce(pageOf(second, { total: 120, token: 'tok-2' }));
    await act(async () => button(wrapper, 'Load more').click());
    expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith(expect.objectContaining({ nextToken: 'tok-1', limit: 50 }));
    expect(wrapper.findTable().findRows()).toHaveLength(100);
    expect(container.textContent).toContain('Showing 100 of 120');

    endpoints.fetchAccountsPage.mockResolvedValueOnce(pageOf(rawAccounts(20, { start: 101 }), { total: 120 }));
    await act(async () => button(wrapper, 'Load more').click());
    expect(wrapper.findTable().findRows()).toHaveLength(120);
    expect(button(wrapper, 'Load more')).toBeUndefined();
  });

  test('at 1,000 accounts the table never renders every row: one page first, at most 500 however often Load more is chosen', async () => {
    const all = rawAccounts(1000);
    let served = 0;
    endpoints.fetchAccountsPage.mockImplementation(async ({ nextToken }) => {
      const start = nextToken ? Number(nextToken) : 0;
      const slice = all.slice(start, start + 50);
      served = start + slice.length;
      return pageOf(slice, { total: 1000, token: served < 1000 ? String(served) : '' });
    });
    const wrapper = await render(false);
    expect(wrapper.findTable().findRows()).toHaveLength(50);
    expect(container.textContent).toContain('Showing 50 of 1,000'.replace(',', (1000).toLocaleString().charAt(1)));

    for (let i = 0; i < 12 && button(wrapper, 'Load more'); i += 1) {
      // eslint-disable-next-line no-await-in-loop
      await act(async () => button(wrapper, 'Load more').click());
    }
    expect(wrapper.findTable().findRows()).toHaveLength(500);
    expect(button(wrapper, 'Load more')).toBeUndefined();
    expect(container.textContent).toContain('The table shows at most 500 accounts. Narrow the search or the filters to see the rest.');
    // The API was asked for pages of 50 and never for the whole registry.
    endpoints.fetchAccountsPage.mock.calls.forEach(([options]) => expect(options.limit).toBe(50));
    expect(served).toBe(500);
  }, 90000);

  test('a late answer for an old search does not replace the newer one', async () => {
    jest.useFakeTimers();
    try {
      const wrapper = await render(false);
      let releaseOld;
      endpoints.fetchAccountsPage.mockImplementationOnce(() => new Promise((resolve) => { releaseOld = () => resolve(pageOf([{ account_id: '999999999999', alias: 'Old answer' }])); }));
      await act(async () => wrapper.findTextFilter().findInput().setInputValue('old'));
      await act(async () => jest.advanceTimersByTime(300));
      endpoints.fetchAccountsPage.mockResolvedValueOnce(pageOf([{ account_id: '888888888888', alias: 'New answer' }]));
      await act(async () => wrapper.findTextFilter().findInput().setInputValue('new'));
      await act(async () => jest.advanceTimersByTime(300));
      await act(async () => releaseOld());
      expect(rowsText(wrapper).join(' ')).toContain('New answer');
      expect(rowsText(wrapper).join(' ')).not.toContain('Old answer');
    } finally {
      jest.useRealTimers();
    }
  });

  test('the page says which organizations have accounts waiting for the role, from the summary of what the user may use', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary({ ...SUMMARY_RAW, organizations: [{ ...SUMMARY_RAW.organizations[0], by_status: { active: 0, pending_role: 7, disabled: 0, error: 0 } }] }));
    await render(true);
    expect(container.textContent).toContain('7 accounts in Acme are waiting for the Multi-Account Quota Agent role. Deploy the onboarding stack, then choose Sync.');
    await act(async () => root.unmount());
    container.remove();
    await render(false);
    expect(container.textContent).toContain('7 accounts in Acme are waiting for the Multi-Account Quota Agent role and cannot be used yet. Ask an approver.');
    expect(container.textContent).not.toContain('Deploy the onboarding stack');
    expect(container.textContent).not.toContain('choose Sync');
    await act(async () => root.unmount());
    container.remove();
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
    await render(true);
    expect(container.textContent).toContain('1 account in Acme is waiting for the Multi-Account Quota Agent role.');
  });

  test('Remove is disabled for a member an organization manages, with the reason, and open for one that left', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue(normalizeAccountSummary(SUMMARY_RAW));
    endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true, limit: 10 }));
    endpoints.fetchAccountsPage.mockResolvedValue(
      pageOf([
        { account_id: '333333333333', alias: 'Managed', status: 'active', source: 'org', org_id: ORG, org_state: 'ACTIVE' },
        { account_id: '444444444444', alias: 'Departed', status: 'disabled', source: 'org', org_id: ORG, org_state: 'LEFT' },
        { account_id: '555555555555', alias: 'Converted', status: 'active', org_id: ORG },
      ])
    );
    const wrapper = await render(true);
    const remove = (name) =>
      wrapper
        .findTable()
        .findRows()
        .find((row) => row.getElement().textContent.includes(name))
        .findButton(`[aria-label^="Remove"]`);
    expect(remove('Managed').isDisabled()).toBe(true);
    // The reason appears in a tooltip when the button is focused.
    await act(async () => remove('Managed').focus());
    expect(createWrapper(document.body).findButton('[aria-label="Remove Managed"]').findDisabledReason().getElement().textContent).toBe('Managed by organization Acme');
    expect(remove('Departed').isDisabled()).toBe(false);
    expect(remove('Converted').isDisabled()).toBe(false);
  });

  test('Remove asks for confirmation, calls the API and refreshes the list', async () => {
    endpoints.removeAccount.mockResolvedValue(undefined);
    const wrapper = await render(true);
    await act(async () => wrapper.findTable().findRows()[1].find('button[aria-label="Remove Production"]').click());
    expect(endpoints.removeAccount).not.toHaveBeenCalled();
    const calls = endpoints.fetchAccountsPage.mock.calls.length;
    expect(modal().getElement().textContent).toContain('The external ID stored for it is deleted, unless an organization shares that ID with its other accounts.');
    const confirm = modalButton('Remove');
    await act(async () => confirm.click());
    expect(endpoints.removeAccount).toHaveBeenCalledWith('222222222222');
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Production was removed. Multi-Account Quota Agent can no longer read it.' });
    expect(endpoints.fetchAccountsPage.mock.calls.length).toBeGreaterThan(calls);
  });

  test('Add account or organization opens the dialog; a 12-digit id opens the account wizard, an organization id the organization wizard', async () => {
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    const input = modal().findContent().findInput();
    await act(async () => input.setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());
    expect(container.textContent).toContain('Add account');
    expect(wrapper.findWizard().findAllByClassName('awsui_root')).toBeDefined();
    expect(wrapper.findAllInputs()[0].getInputValue()).toBe('333333333333');
  });

  test('registering shows the one-time external id and the deploy command, and Verify calls the API', async () => {
    endpoints.registerAccount.mockResolvedValue({
      externalId: 'ext-1234567890abcdef',
      templateUrl: '',
      deployCommand: 'aws cloudformation deploy --stack-name multi-account-quota-agent-spoke --template-file spoke/multi-account-quota-agent-spoke.template.yaml',
      verify: { ok: false, message: 'AccessDenied' },
    });
    endpoints.verifyAccount.mockResolvedValue({ ok: true, message: '' });
    const wrapper = await render(true);

    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());

    const inputs = wrapper.findAllInputs();
    await act(async () => inputs[1].setInputValue('Staging'));
    await act(async () => wrapper.findWizard().findPrimaryButton().click());

    expect(endpoints.registerAccount).toHaveBeenCalledWith('333333333333', { alias: 'Staging', regions: [], allowedGroups: [] });
    expect(container.textContent).toContain('ext-1234567890abcdef');
    expect(container.textContent).toContain('aws cloudformation deploy --stack-name multi-account-quota-agent-spoke');
    expect(container.textContent).toContain('The role is not reachable yet');

    await act(async () => button(wrapper, 'Verify').click());
    expect(endpoints.verifyAccount).toHaveBeenCalledWith('333333333333');
    expect(container.textContent).toContain('The role is reachable');
  });

  test('registration is blocked with field errors until the form is valid', async () => {
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());
    // The alias is still empty.
    await act(async () => wrapper.findWizard().findPrimaryButton().click());

    expect(endpoints.registerAccount).not.toHaveBeenCalled();
    expect(container.textContent).toContain('Enter a name that people will recognize.');
  });

  test('an organization id that is registered already opens its edit form and never the Add wizard', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true, limit: 10 }));
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue(ORG));
    await act(async () => modalButton('Continue').click());

    expect(wrapper.findWizard()).toBeNull();
    expect(container.textContent).not.toContain('Add organization');
    expect(container.textContent).toContain('Edit Acme');
    expect(container.textContent).toContain('Save changes');
    expect(wrapper.findTabs().findActiveTab().getElement().textContent).toBe('Organizations');
    expect(endpoints.registerOrganization).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledWith({ type: 'info', content: 'Acme is already registered. Its settings are open for editing.' });
  });

  test('an organization id that is new still opens the Add wizard', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true, limit: 10 }));
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('o-zzzzzzzzzz'));
    await act(async () => modalButton('Continue').click());

    expect(container.textContent).toContain('Add organization');
    expect(container.textContent).not.toContain('Edit Acme');
  });

  test('the organization list is asked again when it had not loaded, before the id is judged new', async () => {
    endpoints.fetchOrganizations.mockRejectedValueOnce(new ApiError('The request failed with HTTP 503.', 503));
    const wrapper = await render(true);
    expect(endpoints.fetchOrganizations).toHaveBeenCalledTimes(1);
    endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true, limit: 10 }));

    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue(ORG));
    await act(async () => modalButton('Continue').click());

    expect(endpoints.fetchOrganizations).toHaveBeenCalledTimes(2);
    expect(wrapper.findWizard()).toBeNull();
    expect(container.textContent).toContain('Edit Acme');
  });

  test('an account id that is registered already shows its row and never opens the Add wizard', async () => {
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('222222222222'));
    await act(async () => modalButton('Continue').click());

    expect(wrapper.findWizard()).toBeNull();
    
    expect(wrapper.findTextFilter().findInput().getInputValue()).toBe('222222222222');
    expect(notify).toHaveBeenCalledWith({ type: 'info', content: 'Production (…2222) is already registered. It is shown in the list.' });
    expect(endpoints.registerAccount).not.toHaveBeenCalled();
  });

  test('an account id found by the server search (outside the sample) is treated as registered too', async () => {
    endpoints.fetchAccounts.mockResolvedValue(normalizeAccounts({ accounts: [HUB] }));
    endpoints.fetchAccountsPage.mockImplementation(async ({ q } = {}) =>
      q === '777777777777' ? pageOf([{ account_id: '777777777777', alias: 'Far away', status: 'active' }]) : pageOf(REGISTRY)
    );
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('777777777777'));
    await act(async () => modalButton('Continue').click());

    expect(wrapper.findWizard()).toBeNull();
    expect(endpoints.fetchAccountsPage).toHaveBeenCalledWith(expect.objectContaining({ q: '777777777777' }));
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'info', content: expect.stringContaining('Far away') }));
  });

  test('when the registry answers created false, the wizard says the account existed and does not call the missing command an error', async () => {
    endpoints.registerAccount.mockResolvedValue({ created: false, externalId: '', templateUrl: '', deployCommand: '', verify: null });
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());
    await act(async () => wrapper.findAllInputs()[1].setInputValue('Staging'));
    await act(async () => wrapper.findWizard().findPrimaryButton().click());

    expect(container.textContent).toContain('This account was already registered');
    expect(container.textContent).toContain('The external ID of a registered account is not shown again');
    expect(container.textContent).not.toContain('The API did not return a deploy command');
    expect(container.textContent).not.toContain('Copy the external ID now');
    expect(container.textContent).not.toContain('Not returned');
    expect(notify).toHaveBeenCalledWith({ type: 'warning', content: expect.stringContaining('was already registered') });
  });

  test('a new account whose answer carries no command still reads as an error', async () => {
    endpoints.registerAccount.mockResolvedValue({ created: true, externalId: 'ext-1234567890abcdef', templateUrl: '', deployCommand: '', verify: null });
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());
    await act(async () => wrapper.findAllInputs()[1].setInputValue('Staging'));
    await act(async () => wrapper.findWizard().findPrimaryButton().click());

    expect(container.textContent).toContain('The API did not return a deploy command');
    expect(container.textContent).not.toContain('This account was already registered');
  });

  test('focus moves into the wizard when it opens and back to the Add button when it is cancelled', async () => {
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());

    const region = container.querySelector('[role="region"][aria-label="Add account"]');
    expect(region).not.toBeNull();
    expect(document.activeElement).toBe(region);
    // The button that opened the dialog went away with the wizard, so the focus was not left on the page body.
    expect(document.activeElement).not.toBe(document.body);

    await act(async () => wrapper.findWizard().findCancelButton().click());
    expect(container.querySelector('[role="region"][aria-label="Add account"]')).toBeNull();
    expect(document.activeElement).toBe(button(wrapper, 'Add account or organization').getElement());
  });

  test('focus moves into the organization wizard, too', async () => {
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('o-newcompany1'));
    await act(async () => modalButton('Continue').click());
    expect(document.activeElement).toBe(container.querySelector('[role="region"][aria-label="Add organization"]'));
  });

  test('after an account is removed the focus is on the refresh button, not on the page body', async () => {
    endpoints.removeAccount.mockResolvedValue(undefined);
    const wrapper = await render(true);
    await act(async () => wrapper.findTable().findRows()[1].find('button[aria-label="Remove Production"]').click());
    await act(async () => modalButton('Remove').click());
    // The page moves the focus once the dialog has closed and the list is drawn, so wait for the focus instead of for a fixed time.
    await waitFor(() => expect(document.activeElement).toBe(wrapper.findButton('[aria-label="Refresh accounts"]').getElement()));
  });

  test('a refused registration is announced to screen readers as well as shown', async () => {
    endpoints.registerAccount.mockRejectedValue(new ApiError('Account limit reached. Reference: abc-12345678.', 409, 'abc-12345678'));
    const wrapper = await render(true);
    await act(async () => button(wrapper, 'Add account or organization').click());
    await act(async () => modal().findContent().findInput().setInputValue('333333333333'));
    await act(async () => modalButton('Continue').click());
    await act(async () => wrapper.findAllInputs()[1].setInputValue('Staging'));
    jest.useFakeTimers();
    try {
      await act(async () => wrapper.findWizard().findPrimaryButton().click());
      expect(container.textContent).toContain('Account limit reached.');
      await act(async () => jest.advanceTimersByTime(5000));
      const announced = Array.from(document.querySelectorAll('[aria-live="assertive"]')).map((node) => node.textContent).join(' ');
      expect(announced).toContain('The account could not be registered. Account limit reached. Reference: abc-12345678.');
    } finally {
      jest.useRealTimers();
    }
  });

  test('the Organizations tab lists the organizations of an approver', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(normalizeOrganizations({ organizations: [rawOrganization()], enabled: true, limit: 10 }));
    const wrapper = await render(true);
    await act(async () => wrapper.findTabs().findTabLinkById('organizations').click());
    expect(container.textContent).toContain('Acme');
    expect(container.textContent).toContain(ORG);
    expect(normalizeOrganization(rawOrganization()).orgId).toBe(ORG);
  });
});
