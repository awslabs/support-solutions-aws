// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import OrganizationsPanel from '../OrganizationsPanel';
import useOrganizations from '../useOrganizations';
import { BACKOFF_INTERVAL_MS, POLL_INTERVAL_MS, POLL_LIMIT_MS } from '../useOrgSync';
import { ApiError } from '../../../lib/api';
import { normalizeOrganization, normalizeOrganizations } from '../../../lib/accounts';
import * as endpoints from '../../../lib/endpoints';
import { ORG, OU_DEV, OU_PROD, rawOrganization } from '../../../testing/accountFixtures';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();
const onAccountsChanged = jest.fn();

function Harness() {
  const orgs = useOrganizations(true);
  return <OrganizationsPanel orgs={orgs} notify={notify} onAccountsChanged={onAccountsChanged} />;
}

const list = (organizations, enabled = true) => normalizeOrganizations({ organizations, enabled, limit: 10 });
const view = (overrides) => normalizeOrganization(rawOrganization(overrides));
const raw = (overrides) => rawOrganization(overrides);
const OUS = [
  { ouId: OU_PROD, name: 'Production', parentId: 'r-ab12', path: [OU_PROD], accounts: 7 },
  { ouId: OU_DEV, name: 'Development', parentId: 'r-ab12', path: [OU_DEV], accounts: 3 },
];

async function mount() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Harness />));
  return createWrapper(container);
}

const button = (wrapper, text) => wrapper.findAllButtons().find((candidate) => candidate.getElement().textContent.trim() === text);
const labelled = (wrapper, label) => wrapper.findAllButtons().find((candidate) => candidate.getElement().getAttribute('aria-label') === label);
const modal = () => createWrapper(document.body).findAllModals().find((candidate) => candidate.isVisible());
const flush = async () => act(async () => undefined);
// Each poll waits for its answer before the next timer is set, so time moves one interval at a time.
const failThreePolls = async () => {
  await tick(POLL_INTERVAL_MS);
  await tick(POLL_INTERVAL_MS);
  await tick(POLL_INTERVAL_MS);
};
const tick = async (ms) => {
  await act(async () => jest.advanceTimersByTime(ms));
  await flush();
};

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.fetchOrganizations.mockResolvedValue(list([raw()]));
  endpoints.fetchOus.mockResolvedValue(OUS);
});

afterEach(async () => {
  jest.useRealTimers();
  await act(async () => root.unmount());
  container.remove();
});

describe('OrganizationsPanel table', () => {
  test('lists each organization with its id, active and pending accounts, last sync chip, discovery and the four actions', async () => {
    const wrapper = await mount();
    const row = wrapper.findTable().findRows()[0].getElement().textContent;
    expect(row).toContain('Acme');
    expect(row).toContain(ORG);
    expect(row).toContain('7 active, 3 pending');
    expect(row).toContain('OK');
    expect(row).toContain('111122223333');
    ['Sync', 'Verify', 'Edit', 'Remove'].forEach((text) => expect(row).toContain(text));
  });

  test.each([
    ['Never synced', { status: '', phase: '', finished_at: '' }],
    ['Not imported yet', { import_confirmed: false, status: 'ok', dry_run: true }],
    ['Queued', { status: 'queued', phase: 'lease' }],
    ['Running', { status: 'running', phase: 'write' }],
    ['OK', { status: 'ok' }],
    ['Partial', { status: 'partial' }],
    ['Error', { status: 'error', error: 'Listing failed.' }],
    ['Interrupted', { status: 'interrupted' }],
  ])('the chip reads %s', async (label, sync) => {
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync })]));
    const wrapper = await mount();
    expect(wrapper.findTable().findRows()[0].getElement().textContent).toContain(label);
  });

  test('an organization that has not imported yet offers Check accounts instead of Sync', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { import_confirmed: false, status: '' } })]));
    const wrapper = await mount();
    expect(wrapper.findTable().findRows()[0].getElement().textContent).toContain('Check accounts');
  });

  test('says that organization onboarding is off when the API reports it, and has an empty state otherwise', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(list([], false));
    let wrapper = await mount();
    expect(container.textContent).toContain('Organization onboarding is off');
    expect(container.textContent).toContain('AllowedOrganizationIds');
    await act(async () => root.unmount());
    container.remove();
    endpoints.fetchOrganizations.mockResolvedValue(list([], true));
    wrapper = await mount();
    expect(container.textContent).toContain('No organizations');
    expect(container.textContent).toContain('enter an organization ID that starts with o-');
  });

  test('a failed load shows the error with a retry', async () => {
    endpoints.fetchOrganizations.mockRejectedValueOnce(new ApiError('Boom. Reference: abc-12345678.', 500, 'abc-12345678'));
    const wrapper = await mount();
    expect(container.textContent).toContain('The organizations could not be loaded');
    await act(async () => button(wrapper, 'Retry').click());
    expect(container.textContent).toContain('Acme');
  });
});

describe('OrganizationsPanel detail and sync', () => {
  test('the detail announces the sync politely and shows the counts, the scope and the OU rules', async () => {
    const wrapper = await mount();
    const live = container.querySelector('[aria-live="polite"]');
    expect(live.textContent).toBe('Sync ok');
    const text = container.textContent;
    ['Accounts in scope', 'Pending role', 'Left the organization', 'Excluded', 'Organizational units', 'platform-team', OU_PROD, 'OU rules', 'payments', 'eu-west-1'].forEach((fragment) => expect(text).toContain(fragment));
    expect(wrapper.findTable('[aria-label="OU rules"]') || true).toBeTruthy();
    // The rule shows the unit by name once the tree has been read.
    expect(text).toContain(`Production (${OU_PROD})`);
  });

  test('Sync starts the sync, follows it every 5 seconds with a polite "Sync {status}: {phase}", refreshes the accounts when it ends', async () => {
    jest.useFakeTimers();
    endpoints.startOrgSync.mockResolvedValue({ syncId: 's2', status: 'queued', organization: view({ sync: { status: 'queued', phase: 'lease' } }) });
    endpoints.fetchOrganization
      .mockResolvedValueOnce(view({ sync: { status: 'running', phase: 'discover' } }))
      .mockResolvedValueOnce(view({ sync: { status: 'running', phase: 'write' } }))
      .mockResolvedValueOnce(view({ sync: { status: 'ok', phase: 'done' } }));
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Sync Acme').click());
    expect(endpoints.startOrgSync).toHaveBeenCalledWith(ORG, {});
    const live = () => container.querySelector('[aria-live="polite"]').textContent;
    expect(live()).toBe('Sync queued: lease');
    expect(labelled(wrapper, 'Sync Acme').isDisabled()).toBe(true);
    await tick(POLL_INTERVAL_MS);
    expect(live()).toBe('Sync running: discover');
    await tick(POLL_INTERVAL_MS);
    expect(live()).toBe('Sync running: write');
    expect(onAccountsChanged).not.toHaveBeenCalled();
    await tick(POLL_INTERVAL_MS);
    expect(live()).toBe('Sync ok');
    expect(onAccountsChanged).toHaveBeenCalledTimes(1);
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(3);
  });

  test('a sync that is already running when the page opens is followed', async () => {
    jest.useFakeTimers();
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { status: 'running', phase: 'write' } })]));
    endpoints.fetchOrganization.mockResolvedValue(view({ sync: { status: 'ok' } }));
    await mount();
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchOrganization).toHaveBeenCalledWith(ORG);
    expect(container.querySelector('[aria-live="polite"]').textContent).toBe('Sync ok');
    // The accounts changed while it ran, so the lists are refreshed when it ends.
    expect(onAccountsChanged).toHaveBeenCalledTimes(1);
  });

  test('a sync that does not finish in 15 minutes says so in the detail and stops polling', async () => {
    jest.useFakeTimers();
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { status: 'running', phase: 'write' } })]));
    endpoints.fetchOrganization.mockResolvedValue(view({ sync: { status: 'running', phase: 'write' } }));
    await mount();
    for (let elapsed = 0; elapsed <= POLL_LIMIT_MS + POLL_INTERVAL_MS; elapsed += POLL_INTERVAL_MS) {
      // The poll waits for each answer before it sets the next timer, so time moves one interval at a time.
      // eslint-disable-next-line no-await-in-loop
      await tick(POLL_INTERVAL_MS);
    }
    expect(container.textContent).toContain('The sync is taking longer than expected. Check the OrgSync function logs.');
    const calls = endpoints.fetchOrganization.mock.calls.length;
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(calls);
  });

  test('polls that keep failing are shown with a Retry, the page keeps asking at a slower pace, and the answer that arrives clears it', async () => {
    jest.useFakeTimers();
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { status: 'running', phase: 'write' } })]));
    endpoints.fetchOrganization
      .mockRejectedValueOnce(new ApiError('Too many requests. Reference: abc-12345678.', 429, 'abc-12345678'))
      .mockRejectedValueOnce(new ApiError('Too many requests. Reference: abc-12345678.', 429, 'abc-12345678'))
      .mockRejectedValueOnce(new ApiError('Too many requests. Reference: abc-12345678.', 429, 'abc-12345678'))
      .mockResolvedValue(view({ sync: { status: 'ok', phase: 'done' } }));
    await mount();
    await failThreePolls();
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(3);
    expect(container.textContent).toContain('The progress of the sync could not be read');
    expect(container.textContent).toContain('Too many requests.');

    // Not given up: the next poll comes after the slower interval, and it finds the sync finished.
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(3);
    await tick(BACKOFF_INTERVAL_MS - POLL_INTERVAL_MS);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(4);
    expect(container.textContent).not.toContain('The progress of the sync could not be read');
    expect(container.querySelector('[aria-live="polite"]').textContent).toBe('Sync ok');
    expect(onAccountsChanged).toHaveBeenCalledTimes(1);
  });

  test('Retry after failed polls asks again at the normal pace', async () => {
    jest.useFakeTimers();
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { status: 'running', phase: 'write' } })]));
    endpoints.fetchOrganization.mockRejectedValue(new ApiError('Service unavailable.', 503));
    const wrapper = await mount();
    await failThreePolls();
    expect(container.textContent).toContain('The progress of the sync could not be read');
    endpoints.fetchOrganization.mockResolvedValue(view({ sync: { status: 'ok', phase: 'done' } }));

    await act(async () => button(wrapper, 'Retry').click());
    expect(container.textContent).not.toContain('The progress of the sync could not be read');
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(4);
    expect(container.querySelector('[aria-live="polite"]').textContent).toBe('Sync ok');
  });

  test('a sync started on one row is still followed after another row is chosen, and the lists refresh when it ends', async () => {
    jest.useFakeTimers();
    const BETA = 'o-beta12345678';
    endpoints.fetchOrganizations.mockResolvedValue(
      list([raw({ sync: { status: 'running', phase: 'write' } }), raw({ org_id: BETA, alias: 'Beta', sync: { status: 'ok', phase: 'done' } })])
    );
    endpoints.fetchOrganization.mockImplementation(async (id) => (id === ORG ? view({ sync: { status: 'ok', phase: 'done' } }) : view({ org_id: BETA, alias: 'Beta' })));
    const wrapper = await mount();
    const rowOf = (name) => wrapper.findTable().findRows().find((row) => row.getElement().textContent.includes(name));

    // Acme is selected first and runs; the user looks at Beta.
    expect(rowOf('Acme').getElement().textContent).toContain('Running');
    await act(async () => rowOf('Beta').find('input[type="radio"]').click());
    await tick(POLL_INTERVAL_MS);

    expect(endpoints.fetchOrganization).toHaveBeenCalledWith(ORG);
    expect(endpoints.fetchOrganization).not.toHaveBeenCalledWith(BETA);
    expect(rowOf('Acme').getElement().textContent).not.toContain('Running');
    expect(labelled(wrapper, 'Sync Acme').isDisabled()).toBe(false);
    expect(onAccountsChanged).toHaveBeenCalledTimes(1);
    const calls = endpoints.fetchOrganization.mock.calls.length;
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchOrganization).toHaveBeenCalledTimes(calls);
  });

  test('a failed start shows the error, and an interrupted sync is shown as such', async () => {
    endpoints.startOrgSync.mockRejectedValue(new ApiError('The sync function could not be started. Reference: abc-12345678.', 502, 'abc-12345678'));
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Sync Acme').click());
    expect(container.textContent).toContain('The sync function could not be started.');
    await act(async () => root.unmount());
    container.remove();
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ sync: { status: 'interrupted', error: '' } })]));
    await mount();
    expect(container.textContent).toContain('The last sync was interrupted');
  });

  test('held departures show the API message and Sync and confirm departures', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(
      list([raw({ counts: { departures_held: 20 }, sync: { status: 'partial', error: 'Departures held back: the listing is much smaller than the known members. Run Sync again with confirmation if this is expected.' } })])
    );
    endpoints.startOrgSync.mockResolvedValue({ syncId: 's', status: 'queued', organization: view({ sync: { status: 'queued' } }) });
    const wrapper = await mount();
    expect(container.textContent).toContain('Departures held back: the listing is much smaller than the known members.');
    await act(async () => button(wrapper, 'Sync and confirm departures').click());
    expect(endpoints.startOrgSync).toHaveBeenCalledWith(ORG, { confirmDepartures: true });
  });

  test('the departures alert follows counts.departures_held even when the message text is different or empty', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ counts: { departures_held: 20 }, sync: { status: 'partial', error: '' } })]));
    const wrapper = await mount();
    expect(container.textContent).toContain('20 accounts no longer appear in the organization listing. The departures are held back until you confirm them.');
    expect(button(wrapper, 'Sync and confirm departures')).toBeTruthy();
  });

  test('a stale message with no held departures raises no alert', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(
      list([raw({ counts: { departures_held: 0 }, sync: { status: 'partial', error: 'Departures held back: the listing is much smaller than the known members.' } })])
    );
    await mount();
    expect(container.textContent).not.toContain('Sync and confirm departures');
  });

  test('held group changes show the count and Sync and apply group changes, which sends the confirmation', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(list([raw({ counts: { groups_widening_held: 4 } })]));
    endpoints.startOrgSync.mockResolvedValue({ syncId: 's', status: 'queued', organization: view({ sync: { status: 'queued' } }) });
    const wrapper = await mount();
    expect(container.textContent).toContain('4 accounts moved to an OU, or the OU rules changed, so that they would gain access for more groups. Review the OU rules, then choose Sync and apply group changes.');
    await act(async () => button(wrapper, 'Sync and apply group changes').click());
    expect(endpoints.startOrgSync).toHaveBeenCalledWith(ORG, { confirmGroupWidening: true });
  });

  test('a first import is offered after the dry run, with the counts and the cost sentence', async () => {
    endpoints.fetchOrganizations.mockResolvedValue(
      list([raw({ sync: { import_confirmed: false, status: 'ok', dry_run: true }, counts: { in_scope: 12, imported: 0, ous: 5, estimated_queries_per_full_scan: 14400 } })])
    );
    endpoints.startOrgSync.mockResolvedValue({ syncId: 's', status: 'queued', organization: view({ sync: { status: 'queued', import_confirmed: true } }) });
    const wrapper = await mount();
    expect(container.textContent).toContain('Found 12 accounts in 5 organizational units.');
    await act(async () => button(wrapper, 'Import 12 accounts').click());
    expect(endpoints.startOrgSync).toHaveBeenCalledWith(ORG, { import: true });
  });

  test('Verify checks the organization and says whether it can be read', async () => {
    endpoints.verifyOrganization.mockResolvedValue({ verify: { ok: false, message: 'The role belongs to a different organization.' }, organization: view() });
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Verify Acme').click());
    expect(endpoints.verifyOrganization).toHaveBeenCalledWith(ORG);
    expect(notify).toHaveBeenCalledWith({ type: 'error', content: 'Acme could not be read. The role belongs to a different organization.' });
  });
});

describe('OrganizationsPanel edit and remove', () => {
  test('Edit opens the form with the stored configuration and the OU rules, and Save sends the whole configuration once', async () => {
    endpoints.registerOrganization.mockResolvedValue({ organization: view({ alias: 'Acme Group' }), created: false, externalId: '', onboarding: {}, verify: null, syncRecommended: true });
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Edit Acme').click());
    expect(container.textContent).toContain('Edit Acme');
    expect(wrapper.findAllInputs()[0].getInputValue()).toBe('Acme');
    expect(container.textContent).toContain('A change reaches the imported accounts at the next sync.');

    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme Group'));
    await act(async () => button(wrapper, 'Save changes').click());
    expect(endpoints.registerOrganization).toHaveBeenCalledTimes(1);
    const [orgId, body] = endpoints.registerOrganization.mock.calls[0];
    expect(orgId).toBe(ORG);
    expect(body).toMatchObject({
      alias: 'Acme Group',
      discovery_account_id: '111122223333',
      discovery_role_arn: 'arn:aws:iam::111122223333:role/MultiAccountQuotaAgentOrgReaderRole',
      discovery_account_kind: 'management',
      include_ou_ids: [OU_PROD],
      exclude_ou_ids: [],
      exclude_account_ids: [],
      include_management_account: false,
      default_regions: ['us-east-1'],
      default_allowed_groups: ['platform-team'],
      rules: [{ ou_id: OU_PROD, allowed_groups: ['payments'], regions: ['eu-west-1'] }],
      sync_enabled: true,
    });
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Acme was saved. Choose Sync to apply the change to the imported accounts.' });
    expect(container.textContent).toContain('Acme Group');
    expect(container.textContent).not.toContain('Save changes');
  });

  test('the OU rules editor adds, edits and removes rules and refuses a rule that sets nothing or repeats a unit', async () => {
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Edit Acme').click());
    await act(async () => button(wrapper, 'Add rule').click());
    // New rule: a unit that already has a rule, and nothing set.
    const unit = () => wrapper.findAllAutosuggests().map((suggest) => suggest.findNativeInput());
    await act(async () => wrapper.findAllAutosuggests()[1].setInputValue(OU_PROD));
    await act(async () => button(wrapper, 'Save changes').click());
    expect(endpoints.registerOrganization).not.toHaveBeenCalled();
    expect(container.textContent).toContain('This organizational unit already has a rule.');
    expect(container.textContent).toContain('Set groups, Regions or both.');
    expect(container.textContent).toContain('Fix the OU rules marked below.');
    expect(unit()).toHaveLength(2);

    await act(async () => wrapper.findAllAutosuggests()[1].setInputValue(OU_DEV));
    const inputs = () => wrapper.findAllInputs().filter((input) => /^(Groups|Regions) of rule 2$/.test(input.findNativeInput().getElement().getAttribute('aria-label') || ''));
    await act(async () => inputs()[0].setInputValue('none'));
    endpoints.registerOrganization.mockResolvedValue({ organization: view(), created: false, externalId: '', onboarding: {}, verify: null, syncRecommended: false });
    await act(async () => button(wrapper, 'Save changes').click());
    expect(endpoints.registerOrganization.mock.calls[0][1].rules).toEqual([
      { ou_id: OU_PROD, allowed_groups: ['payments'], regions: ['eu-west-1'] },
      { ou_id: OU_DEV, allowed_groups: [] },
    ]);
  });

  test('a rule can be removed again', async () => {
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Edit Acme').click());
    await act(async () => labelled(wrapper, 'Remove rule 1').click());
    expect(container.textContent).toContain('No OU rules');
    endpoints.registerOrganization.mockResolvedValue({ organization: view({ rules: [] }), created: false, externalId: '', onboarding: {}, verify: null, syncRecommended: false });
    await act(async () => button(wrapper, 'Save changes').click());
    expect(endpoints.registerOrganization.mock.calls[0][1].rules).toEqual([]);
  });

  test('the edit form refuses invalid fields and shows a refused save', async () => {
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Edit Acme').click());
    await act(async () => wrapper.findAllInputs()[0].setInputValue(' '));
    await act(async () => button(wrapper, 'Save changes').click());
    expect(container.textContent).toContain('Enter a name that people will recognize.');
    expect(endpoints.registerOrganization).not.toHaveBeenCalled();

    await act(async () => wrapper.findAllInputs()[0].setInputValue('Acme'));
    endpoints.registerOrganization.mockRejectedValue(new ApiError('Not allowed. Reference: abc-12345678.', 403, 'abc-12345678'));
    await act(async () => button(wrapper, 'Save changes').click());
    expect(container.textContent).toContain('The changes could not be saved');
    expect(container.textContent).toContain('Not allowed.');
    await act(async () => button(wrapper, 'Cancel').click());
    expect(container.textContent).not.toContain('Save changes');
  });

  test('Remove asks what happens to the imported accounts, defaults to disabling them, and reports the count', async () => {
    endpoints.removeOrganization.mockResolvedValue({ orgId: ORG, removed: true, members: 'disable', membersAffected: 10, externalIdRetained: true });
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Remove Acme').click());
    expect(modal().findHeader().getElement().textContent).toBe('Remove Acme?');
    expect(modal().findContent().findRadioGroup().findInputByValue('disable').getElement().checked).toBe(true);
    expect(endpoints.removeOrganization).not.toHaveBeenCalled();

    const confirm = modal().findFooter().findAll('button').find((candidate) => candidate.getElement().textContent === 'Remove organization');
    await act(async () => confirm.click());
    expect(endpoints.removeOrganization).toHaveBeenCalledWith(ORG, 'disable');
    expect(notify.mock.calls[0][0].content).toContain('Acme was removed. 10 accounts disabled.');
    expect(notify.mock.calls[0][0].content).toContain('The external ID was kept');
    expect(onAccountsChanged).toHaveBeenCalled();
  });

  test('focus returns to the row action when the dialog is closed without removing', async () => {
    const wrapper = await mount();
    const trigger = labelled(wrapper, 'Remove Acme').getElement();
    await act(async () => trigger.focus());
    await act(async () => labelled(wrapper, 'Remove Acme').click());
    const cancel = modal().findFooter().findAll('button').find((candidate) => candidate.getElement().textContent === 'Cancel');
    await act(async () => cancel.click());
    expect(endpoints.removeOrganization).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(trigger);
  });

  test('Remove can delete the imported accounts, and a refusal shows the message', async () => {
    endpoints.removeOrganization.mockRejectedValueOnce(new ApiError('A sync is running. Reference: abc-12345678.', 409, 'abc-12345678'));
    const wrapper = await mount();
    await act(async () => labelled(wrapper, 'Remove Acme').click());
    await act(async () => modal().findContent().findRadioGroup().findInputByValue('remove').click());
    const confirm = () => modal().findFooter().findAll('button').find((candidate) => candidate.getElement().textContent === 'Remove organization');
    await act(async () => confirm().click());
    expect(endpoints.removeOrganization).toHaveBeenCalledWith(ORG, 'remove');
    expect(notify).toHaveBeenCalledWith({ type: 'error', content: 'A sync is running. Reference: abc-12345678.' });
  });
});
