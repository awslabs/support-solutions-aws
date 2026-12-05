// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AddOrganizationWizard from '../AddOrganizationWizard';
import { POLL_INTERVAL_MS, POLL_LIMIT_MS } from '../useOrgSync';
import { ApiError } from '../../../lib/api';
import { normalizeOrganization } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';
import { ORG, OU_PROD, rawOrganization } from '../../../testing/accountFixtures';

jest.mock('../../../lib/endpoints');
jest.mock('../../chat/CodeBlock', () => ({
  __esModule: true,
  default: ({ code }) => require('react').createElement('pre', null, code),
}));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();
const onClose = jest.fn();
const onChanged = jest.fn();

// An OrgView before any sync, after a dry run, while a sync runs and after the import.
const org = (overrides) => normalizeOrganization(rawOrganization(overrides));
const registered = org({ sync: { import_confirmed: false, status: '', phase: '', finished_at: '', last_ok_at: '' }, counts: { in_scope: 0, imported: 0, active: 0, pending_role: 0, ous: 0 } });
const queued = org({ sync: { import_confirmed: false, status: 'queued', phase: 'lease' } });
const running = org({ sync: { import_confirmed: false, status: 'running', phase: 'discover' } });
const dryRun = org({ sync: { import_confirmed: false, status: 'ok', phase: 'done', dry_run: true }, counts: { in_scope: 12, imported: 0, active: 0, pending_role: 0, ous: 5, estimated_queries_per_full_scan: 14400 } });
const importQueued = org({ sync: { import_confirmed: true, status: 'queued', phase: 'lease' }, counts: { in_scope: 12, imported: 0, pending_role: 0 } });
const imported = org({ sync: { import_confirmed: true, status: 'ok', phase: 'done', dry_run: false }, counts: { in_scope: 12, imported: 12, active: 0, pending_role: 12, ous: 5 } });

const REGISTERED = {
  organization: registered,
  created: true,
  externalId: 'ext-0123456789abcdef',
  onboarding: {
    templateFile: 'spoke/multi-account-quota-agent-org-onboarding.template.yaml',
    templateUrl: 'https://example.com/spoke/multi-account-quota-agent-org-onboarding.template.yaml',
    deployCommand: "aws cloudformation deploy --stack-name multi-account-quota-agent-org-onboarding --template-file spoke/multi-account-quota-agent-org-onboarding.template.yaml",
    readerOnlyCommand: 'aws cloudformation deploy --stack-name multi-account-quota-agent-org-reader --parameter-overrides CreateSpokeStackSet=false',
    managementAccountSpokeCommand: 'aws cloudformation deploy --stack-name multi-account-quota-agent-spoke --template-file spoke/multi-account-quota-agent-spoke.template.yaml',
  },
  verify: { ok: false, message: 'The organization reader role could not be assumed. Check that the onboarding stack is deployed and that the external id matches.' },
  syncRecommended: false,
};

async function mount() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<AddOrganizationWizard orgId={ORG} notify={notify} onClose={onClose} onChanged={onChanged} />));
  return createWrapper(container);
}

const inputByLabel = (wrapper, label) =>
  wrapper.findAllInputs().find((input) => input.findNativeInput().getElement().getAttribute('aria-label') === label);
const primary = (wrapper) => wrapper.findWizard().findPrimaryButton();
const next = async (wrapper) => act(async () => primary(wrapper).click());
const button = (wrapper, text) => wrapper.findAllButtons().find((candidate) => candidate.getElement().textContent.trim() === text);
const flush = async () => act(async () => undefined);
const tick = async (ms) => {
  await act(async () => jest.advanceTimersByTime(ms));
  await flush();
};

async function reachScopeStep(wrapper) {
  await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
  await next(wrapper);
}

async function register(wrapper, ouText = OU_PROD) {
  await reachScopeStep(wrapper);
  await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('ous').click());
  await act(async () => inputByLabel(wrapper, 'Organizational unit IDs to include').setInputValue(ouText));
  await next(wrapper);
}

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.registerOrganization.mockResolvedValue(REGISTERED);
  endpoints.fetchOus.mockResolvedValue([]);
});

afterEach(async () => {
  jest.useRealTimers();
  await act(async () => root.unmount());
  container.remove();
});

describe('AddOrganizationWizard', () => {
  test('step 1 needs a name, and another account needs a 12-digit id', async () => {
    const wrapper = await mount();
    expect(container.textContent).toContain(ORG);
    await next(wrapper);
    expect(container.textContent).toContain('Enter a name that people will recognize.');
    expect(endpoints.registerOrganization).not.toHaveBeenCalled();

    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('other').click());
    await next(wrapper);
    expect(container.textContent).toContain('Enter the 12-digit ID of the account that has the organization reader role.');
    await act(async () => wrapper.findAllInputs()[1].setInputValue('111122223333'));
    await next(wrapper);
    expect(container.textContent).toContain('Scope and defaults');
    expect(container.textContent).toContain('The whole organization');
  });

  test('step 1 names the two places the organization can be read from and warns about StackSets administrators', async () => {
    await mount();
    expect(container.textContent).toContain('In this account (it is the management account or a delegated administrator)');
    expect(container.textContent).toContain('In another account');
    expect(container.textContent).toContain('A delegated administrator for StackSets has broad rights');
  });

  test('step 2 starts with selected units and none chosen, and a scope of units needs at least one', async () => {
    const wrapper = await mount();
    await reachScopeStep(wrapper);
    // Selected units is the start, with no unit in the box: an organization is never imported whole by default.
    expect(wrapper.findAllRadioGroups()[0].findInputByValue('ous').getElement().checked).toBe(true);
    expect(inputByLabel(wrapper, 'Organizational unit IDs to include').getInputValue()).toBe('');
    expect(container.textContent).toContain('Target the same OUs you include: excluding an OU here only skips the import, and a StackSet that targets the root still creates the role in it.');
    expect(container.textContent).toContain('Include the management account');
    await next(wrapper);
    expect(container.textContent).toContain('Enter at least one organizational unit, or choose The whole organization.');
    expect(endpoints.registerOrganization).not.toHaveBeenCalled();
  });

  test('registers the whole configuration at the end of step 2 and shows the external id, the commands and Lost the ID', async () => {
    const wrapper = await mount();
    await register(wrapper);

    expect(endpoints.registerOrganization).toHaveBeenCalledTimes(1);
    expect(endpoints.registerOrganization).toHaveBeenCalledWith(ORG, {
      alias: 'Acme',
      discovery_account_id: 'self',
      include_ou_ids: [OU_PROD],
      exclude_ou_ids: [],
      exclude_account_ids: [],
      include_management_account: false,
      default_allowed_groups: [],
      rules: [],
      sync_enabled: true,
    });
    expect(container.textContent).toContain('Copy the external ID now');
    expect(container.textContent).toContain('ext-0123456789abcdef');
    expect(container.textContent).toContain('shared by every account of the organization and is not a secret');
    expect(container.textContent).toContain(REGISTERED.onboarding.deployCommand);
    expect(container.textContent).toContain(REGISTERED.onboarding.readerOnlyCommand);
    expect(container.textContent).toContain('Lost the ID?');
    expect(container.textContent).toContain(`aws ssm get-parameter --with-decryption --name "<ExternalIdParameterPrefix output>${ORG}/external-id" --query Parameter.Value --output text`);
    expect(container.textContent).toContain('The organization could not be read yet');
    expect(container.textContent).toContain('The organization reader role could not be assumed.');
    expect(container.textContent).toContain('Nothing is imported yet');
    expect(onChanged).toHaveBeenCalledWith(registered);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'success' }));
  });

  test('the deploy step starts with the trusted access check that the StackSet needs, before the commands', async () => {
    const wrapper = await mount();
    await register(wrapper);
    const text = container.textContent;
    expect(text).toContain('Check trusted access before you deploy');
    expect(text).toContain('aws cloudformation describe-organizations-access. The status must be ENABLED.');
    expect(text).toContain('If it is DISABLED, run aws cloudformation activate-organizations-access, which also creates a service-linked role.');
    expect(text).toContain('Do not rely on the list of trusted services of AWS Organizations for this check');
    expect(text.indexOf('Check trusted access before you deploy')).toBeGreaterThan(-1);
    expect(text.indexOf('Check trusted access before you deploy')).toBeLessThan(text.indexOf('Copy the external ID now'));
    expect(text.indexOf('Check trusted access before you deploy')).toBeLessThan(text.indexOf(REGISTERED.onboarding.deployCommand));
  });

  test('another account can be named the management account or a delegated administrator, and the answer goes into the registration', async () => {
    const wrapper = await mount();
    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
    expect(container.textContent).not.toContain('Type of this account');
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('other').click());
    await act(async () => wrapper.findAllInputs()[1].setInputValue('111122223333'));
    expect(container.textContent).toContain('Type of this account');
    expect(container.textContent).toContain('The management account');
    expect(container.textContent).toContain('A delegated administrator for CloudFormation StackSets');
    // No default: the person has to say which kind it is, or leave the question open.
    expect(wrapper.findAllRadioGroups()[1].findInputByValue('management').getElement().checked).toBe(false);
    expect(wrapper.findAllRadioGroups()[1].findInputByValue('delegated_admin').getElement().checked).toBe(false);
    await act(async () => wrapper.findAllRadioGroups()[1].findInputByValue('delegated_admin').click());
    expect(wrapper.findAllRadioGroups()[1].findInputByValue('delegated_admin').getElement().checked).toBe(true);
    await next(wrapper);
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('ous').click());
    await act(async () => inputByLabel(wrapper, 'Organizational unit IDs to include').setInputValue(OU_PROD));
    await next(wrapper);
    expect(endpoints.registerOrganization).toHaveBeenCalledWith(ORG, expect.objectContaining({ discovery_account_id: '111122223333', discovery_account_kind: 'delegated_admin' }));
  });

  test('another account without an answer sends no type, and the rest of the registration is unchanged', async () => {
    const wrapper = await mount();
    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('other').click());
    await act(async () => wrapper.findAllInputs()[1].setInputValue('111122223333'));
    await next(wrapper);
    await act(async () => wrapper.findAllRadioGroups()[0].findInputByValue('ous').click());
    await act(async () => inputByLabel(wrapper, 'Organizational unit IDs to include').setInputValue(OU_PROD));
    await next(wrapper);
    expect(endpoints.registerOrganization.mock.calls[0][1]).not.toHaveProperty('discovery_account_kind');
    expect(endpoints.registerOrganization).toHaveBeenCalledWith(ORG, {
      alias: 'Acme',
      discovery_account_id: '111122223333',
      include_ou_ids: [OU_PROD],
      exclude_ou_ids: [],
      exclude_account_ids: [],
      include_management_account: false,
      default_allowed_groups: [],
      rules: [],
      sync_enabled: true,
    });
  });

  test('the external id lives only on the screen: not in browser storage, not in the notices, and gone when the wizard is closed', async () => {
    const wrapper = await mount();
    await register(wrapper);
    expect(container.textContent).toContain('ext-0123456789abcdef');
    expect(JSON.stringify({ ...localStorage })).not.toContain('ext-0123456789abcdef');
    expect(JSON.stringify({ ...sessionStorage })).not.toContain('ext-0123456789abcdef');
    expect(JSON.stringify(notify.mock.calls)).not.toContain('ext-0123456789abcdef');
    expect(JSON.stringify(onChanged.mock.calls)).not.toContain('ext-0123456789abcdef');
    await act(async () => root.unmount());
    container.remove();
    await mount();
    expect(container.textContent).not.toContain('ext-0123456789abcdef');
  });

  test('Verify calls the API and shows the result', async () => {
    endpoints.verifyOrganization.mockResolvedValue({ verify: { ok: true, message: '' }, organization: registered });
    const wrapper = await mount();
    await register(wrapper);
    await act(async () => button(wrapper, 'Verify').click());
    expect(endpoints.verifyOrganization).toHaveBeenCalledWith(ORG);
    expect(container.textContent).toContain('The organization could be read');
  });

  test('a slow check comes back as data with its own message, not as a failure of the wizard', async () => {
    endpoints.verifyOrganization.mockResolvedValue({ verify: { ok: false, message: 'The check took longer than expected. Choose Verify to run it again.' }, organization: registered });
    const wrapper = await mount();
    await register(wrapper);
    await act(async () => button(wrapper, 'Verify').click());
    expect(container.textContent).toContain('The check took longer than expected. Choose Verify to run it again.');
  });

  test('a 409 says that organization onboarding is off and names the parameter and the organization', async () => {
    endpoints.registerOrganization.mockRejectedValue(new ApiError('Organization onboarding is off. Reference: abc-12345678.', 409, 'abc-12345678'));
    const wrapper = await mount();
    await register(wrapper);
    expect(container.textContent).toContain(`Organization onboarding is off. Set the stack parameter AllowedOrganizationIds to ${ORG} and update the stack (docs/IMPLEMENTATION_GUIDE.md, section 4).`);
    expect(container.textContent).toContain('Scope and defaults');
  });

  test('any other refusal shows the server message', async () => {
    endpoints.registerOrganization.mockRejectedValue(new ApiError('This organization is not in the allow-list. Reference: abc-12345678.', 403, 'abc-12345678'));
    const wrapper = await mount();
    await register(wrapper);
    expect(container.textContent).toContain('This organization is not in the allow-list.');
  });

  test('an organization the API reports as registered before gets a warning, and the wizard own second registration does not', async () => {
    endpoints.registerOrganization.mockResolvedValueOnce({ ...REGISTERED, created: false, externalId: '' }).mockResolvedValueOnce({ ...REGISTERED, created: false, externalId: '' });
    const wrapper = await mount();
    await register(wrapper);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify).toHaveBeenCalledWith({ type: 'warning', content: expect.stringContaining('was already registered') });

    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await act(async () => inputByLabel(wrapper, 'Organizational unit IDs to include').setInputValue(`${OU_PROD}, ou-ab12-22222222`));
    await next(wrapper);
    expect(endpoints.registerOrganization).toHaveBeenCalledTimes(2);
    expect(notify).toHaveBeenCalledTimes(1);
  });

  test('going back and changing the scope registers again, and the external id stays on screen although the API returns it once', async () => {
    endpoints.registerOrganization.mockResolvedValueOnce(REGISTERED).mockResolvedValueOnce({ ...REGISTERED, created: false, externalId: '' });
    const wrapper = await mount();
    await register(wrapper);
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await act(async () => inputByLabel(wrapper, 'Organizational unit IDs to include').setInputValue(`${OU_PROD}, ou-ab12-22222222`));
    await next(wrapper);
    expect(endpoints.registerOrganization).toHaveBeenCalledTimes(2);
    expect(endpoints.registerOrganization.mock.calls[1][1].include_ou_ids).toEqual([OU_PROD, 'ou-ab12-22222222']);
    expect(container.textContent).toContain('ext-0123456789abcdef');

    // Without a change the organization is not written again.
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await next(wrapper);
    expect(endpoints.registerOrganization).toHaveBeenCalledTimes(2);
  });

  test('Check accounts runs the dry run, follows it, and offers the import with the counts and the cost sentence', async () => {
    jest.useFakeTimers();
    endpoints.startOrgSync.mockResolvedValue({ syncId: 'sync-1', status: 'queued', organization: queued });
    endpoints.fetchOrganization.mockResolvedValueOnce(running).mockResolvedValueOnce(dryRun);
    endpoints.fetchOus.mockResolvedValue([{ ouId: OU_PROD, name: 'Production', parentId: 'r-ab12', path: [OU_PROD], accounts: 7 }]);
    const wrapper = await mount();
    await register(wrapper);
    await next(wrapper);
    expect(container.textContent).toContain('The check reads the organization and counts the accounts.');

    await act(async () => button(wrapper, 'Check accounts').click());
    expect(endpoints.startOrgSync).toHaveBeenCalledWith(ORG, { import: false });
    expect(container.textContent).toContain('Sync queued: lease');
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Sync running: discover');
    await tick(POLL_INTERVAL_MS);

    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(
      'Found 12 accounts in 5 organizational units. At 12 accounts and 1 Region, a full scan of the default services would read about 14,400 metric series (Assumed; docs/COST_ESTIMATE.md, section 10). To limit the cost, create workloads for the accounts you care about, then turn the scan of All accounts off.'
    );
    expect(container.textContent).toContain("aws cloudformation list-stack-instances --stack-set-name MultiAccountQuotaAgent-Spoke --query \"length(Summaries[?Status=='CURRENT'])\"");
    expect(container.textContent).toContain('--call-as DELEGATED_ADMIN');
    expect(container.textContent).toContain('A manual sync ignores the back-off of members that failed before.');
    expect(button(wrapper, 'Import 12 accounts')).toBeDefined();

    // The organizational units read by the dry run are offered to the scope step.
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    expect(wrapper.findAllMultiselects().length).toBeGreaterThan(0);
  });

  test('Import starts the sync with import: true and ends with the number of accounts waiting for the role', async () => {
    jest.useFakeTimers();
    endpoints.startOrgSync
      .mockResolvedValueOnce({ syncId: 'sync-1', status: 'queued', organization: dryRun })
      .mockResolvedValueOnce({ syncId: 'sync-2', status: 'queued', organization: importQueued });
    endpoints.fetchOrganization.mockResolvedValueOnce(imported);
    const wrapper = await mount();
    await register(wrapper);
    await next(wrapper);
    await act(async () => button(wrapper, 'Check accounts').click());
    expect(button(wrapper, 'Import 12 accounts')).toBeDefined();

    await act(async () => button(wrapper, 'Import 12 accounts').click());
    expect(endpoints.startOrgSync).toHaveBeenLastCalledWith(ORG, { import: true });
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Imported 12 accounts. 12 are waiting for the role (status Pending role).');
  });

  test('a sync that does not finish in 15 minutes says so and stops polling', async () => {
    jest.useFakeTimers();
    endpoints.startOrgSync.mockResolvedValue({ syncId: 'sync-1', status: 'queued', organization: queued });
    endpoints.fetchOrganization.mockResolvedValue(running);
    const wrapper = await mount();
    await register(wrapper);
    await next(wrapper);
    await act(async () => button(wrapper, 'Check accounts').click());
    // The poll waits for each answer before it sets the next timer, so time is advanced one interval at a time.
    for (let elapsed = 0; elapsed <= POLL_LIMIT_MS + POLL_INTERVAL_MS; elapsed += POLL_INTERVAL_MS) {
      // eslint-disable-next-line no-await-in-loop
      await tick(POLL_INTERVAL_MS);
    }
    expect(container.textContent).toContain('The sync is taking longer than expected. Check the OrgSync function logs.');
    const calls = endpoints.fetchOrganization.mock.calls.length;
    expect(calls).toBeLessThanOrEqual(POLL_LIMIT_MS / POLL_INTERVAL_MS);
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(calls);
  });

  test('a sync already in progress is followed instead of started twice', async () => {
    jest.useFakeTimers();
    endpoints.startOrgSync.mockRejectedValue(new ApiError('A sync is running. Reference: abc-12345678.', 409, 'abc-12345678'));
    endpoints.fetchOrganization.mockResolvedValue(dryRun);
    const wrapper = await mount();
    await register(wrapper);
    await next(wrapper);
    await act(async () => button(wrapper, 'Check accounts').click());
    expect(container.textContent).toContain('A sync is already running for this organization.');
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchOrganization).toHaveBeenCalled();
  });

  test('Cancel closes the wizard', async () => {
    const wrapper = await mount();
    await act(async () => wrapper.findWizard().findCancelButton().click());
    expect(onClose).toHaveBeenCalled();
  });
});
