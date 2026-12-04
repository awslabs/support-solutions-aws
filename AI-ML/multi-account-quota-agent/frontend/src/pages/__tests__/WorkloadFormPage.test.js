// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Create and edit a workload: the four steps, validation with focus on the first invalid field, the service and account pickers,
// the review, the refusals of the server (field messages, name taken, stale revision) and the built-in workload.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { WorkloadDirectoryProvider } from '../../components/workloads/WorkloadDirectory';
import WorkloadFormPage from '../WorkloadFormPage';
import { ApiError } from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { normalizeWorkload, normalizeWorkloadList } from '../../lib/workloads';
import { rawAllWorkload, rawList, rawWorkload } from '../../testing/workloadFixtures';

jest.mock('../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onNavigate = jest.fn();
const notify = jest.fn();

const CATALOG = {
  fromApi: true,
  services: [
    { code: 'ec2', name: 'Amazon EC2', category: 'Compute', isDefault: true },
    { code: 'lambda', name: 'AWS Lambda', category: 'Compute', isDefault: true },
    { code: 's3', name: 'Amazon S3', category: 'Storage', isDefault: false },
  ],
};
const SHOP = rawWorkload({ workload_id: 'shop-ab12', name: 'Shop', services: ['ec2', 'custom-svc'], accounts: ['self', '222222222222'], regions: ['us-east-1'], allowed_groups: ['platform'], watch_threshold_pct: 70, revision: 4 });
const list = (...workloads) => normalizeWorkloadList(rawList({ workloads }));

async function render({ approver = true, workloadId = '' } = {}) {
  await act(async () => {
    root.render(
      <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
        <WorkloadFormPage workloadId={workloadId} approver={approver} notify={notify} onNavigate={onNavigate} />
      </WorkloadDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const wizard = (wrapper) => wrapper.findWizard();
const content = (wrapper) => wizard(wrapper).findContent().getElement().textContent;
const primary = (wrapper) => wizard(wrapper).findPrimaryButton();
const setInput = async (input, value) => act(async () => input.setInputValue(value));
const next = async (wrapper) => act(async () => primary(wrapper).click());
const stepTitle = (wrapper) => wizard(wrapper).findContent().find('h2').getElement().textContent;
const fillName = (wrapper, name = 'Billing') => setInput(wizard(wrapper).findContent().findInput(), name);

const chooseService = async (wrapper, code) => {
  const select = wizard(wrapper).findContent().findMultiselect();
  await act(async () => select.openDropdown());
  await act(async () => select.selectOptionByValue(code));
};

// Walks a valid new workload to the review step.
async function toReview(wrapper, { name = 'Billing' } = {}) {
  await fillName(wrapper, name);
  await next(wrapper);
  await chooseService(wrapper, 'ec2');
  await next(wrapper);
  await next(wrapper);
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), rawWorkload(), SHOP));
  endpoints.fetchCatalog.mockResolvedValue(CATALOG);
  endpoints.fetchAccountSummary.mockResolvedValue({ total: 30, standalone: 2, organizations: [] });
  endpoints.fetchAccountsPage.mockResolvedValue({ accounts: [], total: 0, nextToken: '' });
  endpoints.fetchOus.mockResolvedValue([]);
  endpoints.resolveSelectors.mockResolvedValue({ accountIds: ['self'], matched: 12, truncated: false });
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

describe('who may use the form', () => {
  test('a viewer is told that only approvers change workloads, with a way back', async () => {
    await render({ approver: false });
    expect(container.textContent).toContain('Only approvers can change workloads');
    expect(container.querySelector('h1').textContent).toBe('Create workload');
    expect(createWrapper(container).findWizard()).toBeNull();
    const back = Array.from(container.querySelectorAll('a')).find((link) => link.textContent === 'Workloads page');
    await act(async () => back.click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'list', workloadId: '' });
    expect(endpoints.fetchWorkloads).not.toHaveBeenCalledTimes(2);
  });
});

describe('creating a workload', () => {
  test('has the four steps of the wizard', async () => {
    const wrapper = await render();
    expect(wizard(wrapper).findMenuNavigationLinks().map((link) => link.getElement().textContent)).toEqual(
      expect.arrayContaining(['Name and alert level', 'Services', 'Accounts and Regions', 'Review and create'])
    );
    expect(stepTitle(wrapper)).toBe('Name and alert level');
    expect(container.querySelector('h1').textContent).toBe('Create workload');
  });

  test('step 1: a missing name is an error on the field, the step does not advance, and the field has the focus', async () => {
    const wrapper = await render();
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Name and alert level');
    expect(content(wrapper)).toContain('Enter a name.');
    expect(document.activeElement).toBe(wizard(wrapper).findContent().findInput().findNativeInput().getElement());
  });

  test('step 1: the watch level is checked against the limits', async () => {
    const wrapper = await render();
    await fillName(wrapper);
    const watch = wizard(wrapper).findContent().findAllInputs()[2];
    await setInput(watch, '95');
    await next(wrapper);
    expect(content(wrapper)).toContain('Enter a whole number from 50 to 79.');
    expect(stepTitle(wrapper)).toBe('Name and alert level');
    await setInput(watch, '65');
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Services');
  });

  test('step 1: a name that another workload has is refused, ignoring case', async () => {
    const wrapper = await render();
    await fillName(wrapper, 'checkout');
    await next(wrapper);
    expect(content(wrapper)).toContain('Another workload has this name.');
  });

  test('step 1: the name of the built-in workload is reserved', async () => {
    const wrapper = await render();
    await fillName(wrapper, 'All Accounts');
    await next(wrapper);
    expect(content(wrapper)).toContain('built-in workload');
  });

  test('step 2: needs a service, offers the catalog and the hint', async () => {
    const wrapper = await render();
    await fillName(wrapper, 'Pay');
    await next(wrapper);
    expect(content(wrapper)).toContain('Choose from the catalog or type a service code.');
    await next(wrapper);
    expect(content(wrapper)).toContain('Choose at least one service.');
    expect(stepTitle(wrapper)).toBe('Services');
    const select = wizard(wrapper).findContent().findMultiselect();
    await act(async () => select.openDropdown());
    expect(select.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent).sort()).toEqual(['ec2', 'lambda', 's3']);
    await act(async () => select.selectOptionByValue('lambda'));
    expect(select.findTokens().map((token) => token.getElement().textContent)).toEqual(['lambda']);
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Accounts and Regions');
  });

  test('step 2: a typed service code is added and tagged "Not in the list"', async () => {
    const wrapper = await render();
    await fillName(wrapper, 'Media');
    await next(wrapper);
    const field = wizard(wrapper).findContent().findAllInputs().find((input) => input.findNativeInput().getElement().getAttribute('placeholder') === 'for example mediaconnect');
    await setInput(field, 'mediaconnect');
    await act(async () => wizard(wrapper).findContent().findAllButtons().find((b) => b.getElement().textContent.trim() === 'Add').click());
    const select = wizard(wrapper).findContent().findMultiselect();
    expect(select.findTokens().map((token) => token.getElement().textContent)).toEqual(['mediaconnectNot in the list']);
    expect(field.getInputValue()).toBe('');
  });

  test('step 2: a typed code that is not a service code is refused with the reason', async () => {
    const wrapper = await render();
    await fillName(wrapper, 'Media');
    await next(wrapper);
    const field = wizard(wrapper).findContent().findAllInputs().find((input) => input.findNativeInput().getElement().getAttribute('placeholder') === 'for example mediaconnect');
    await setInput(field, 'bad$code');
    await act(async () => wizard(wrapper).findContent().findAllButtons().find((b) => b.getElement().textContent.trim() === 'Add').click());
    expect(content(wrapper)).toContain('"bad$code" is not a valid service code.');
    await setInput(field, '');
    await act(async () => wizard(wrapper).findContent().findAllButtons().find((b) => b.getElement().textContent.trim() === 'Add').click());
    expect(content(wrapper)).toContain('Enter a service code.');
  });

  test('step 3: the default is all accounts the user can scan, with its hint', async () => {
    const wrapper = await render();
    await fillName(wrapper);
    await next(wrapper);
    await chooseService(wrapper, 'ec2');
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Accounts and Regions');
    expect(content(wrapper)).toContain('Account ids, an organization, or all accessible accounts.');
    const radio = wizard(wrapper).findContent().findRadioGroup();
    expect(radio.findInputByValue('all').getElement().checked).toBe(true);
    expect(content(wrapper)).toContain('All accounts I can scan');
    expect(content(wrapper)).toContain('Selected accounts and organizations');
  });

  test('step 3: selected accounts come from a search by name or id, organizations and OUs from the summary', async () => {
    endpoints.fetchAccountSummary.mockResolvedValue({
      total: 30,
      standalone: 2,
      organizations: [{ org_id: 'o-abcde12345', alias: 'Acme', accounts: 28, ous: [{ ou_id: 'ou-ab12-11111111', name: 'Payments', accounts: 6 }] }],
    });
    endpoints.fetchAccountsPage.mockResolvedValue({ accounts: [{ id: '222222222222', alias: 'Production', isHub: false, regions: [] }, { id: 'self', alias: 'This account', isHub: true, regions: [] }], total: 2, nextToken: '' });
    const wrapper = await render();
    await fillName(wrapper);
    await next(wrapper);
    await chooseService(wrapper, 'ec2');
    await next(wrapper);
    await act(async () => wizard(wrapper).findContent().findRadioGroup().findInputByValue('some').click());
    const accounts = wizard(wrapper).findContent().findAllMultiselects()[0];
    await act(async () => accounts.openDropdown());
    const labels = accounts.findDropdown().findOptions().map((option) => option.findLabel().getElement().textContent);
    expect(labels).toEqual(expect.arrayContaining(['Production (…2222)', 'Acme', 'Payments']));
    await act(async () => accounts.selectOptionByValue('o-abcde12345/ou-ab12-11111111'));
    await act(async () => accounts.selectOptionByValue('222222222222'));
    expect(accounts.findTokens().map((token) => token.getElement().textContent)).toEqual(expect.arrayContaining([expect.stringContaining('Payments'), expect.stringContaining('Production')]));
    await next(wrapper);
    expect(content(wrapper)).toContain('o-abcde12345/ou-ab12-11111111, 222222222222');
  });

  test('step 3: the search sends the typed text to the server, 100 accounts at most, after a pause', async () => {
    jest.useFakeTimers();
    try {
      const wrapper = await render();
      await fillName(wrapper);
      await next(wrapper);
      await chooseService(wrapper, 'ec2');
      await next(wrapper);
      await act(async () => wizard(wrapper).findContent().findRadioGroup().findInputByValue('some').click());
      await act(async () => jest.advanceTimersByTime(1));
      expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith({ q: '', limit: 100 });
      const accounts = wizard(wrapper).findContent().findAllMultiselects()[0];
      await act(async () => accounts.openDropdown());
      await act(async () => accounts.findFilteringInput().setInputValue('prod'));
      await act(async () => jest.advanceTimersByTime(50));
      expect(endpoints.fetchAccountsPage).not.toHaveBeenLastCalledWith({ q: 'prod', limit: 100 });
      // The list's own debounce first (it reports the text), then the 300 ms pause of the search.
      await act(async () => jest.advanceTimersByTime(1000));
      await act(async () => jest.advanceTimersByTime(300));
      expect(endpoints.fetchAccountsPage).toHaveBeenLastCalledWith({ q: 'prod', limit: 100 });
      // One request for the text, not one per keystroke.
      expect(endpoints.fetchAccountsPage.mock.calls.filter(([args]) => args.q === 'prod')).toHaveLength(1);
    } finally {
      jest.useRealTimers();
    }
  });

  test('step 3: a complete selector typed into the search can be used as it is', async () => {
    jest.useFakeTimers();
    try {
      const wrapper = await render();
      await fillName(wrapper);
      await next(wrapper);
      await chooseService(wrapper, 'ec2');
      await next(wrapper);
      await act(async () => wizard(wrapper).findContent().findRadioGroup().findInputByValue('some').click());
      const accounts = wizard(wrapper).findContent().findAllMultiselects()[0];
      await act(async () => accounts.openDropdown());
      await act(async () => accounts.findFilteringInput().setInputValue('444444444444'));
      await act(async () => jest.advanceTimersByTime(1000));
      await act(async () => accounts.selectOptionByValue('444444444444'));
      await next(wrapper);
      expect(content(wrapper)).toContain('444444444444');
    } finally {
      jest.useRealTimers();
    }
  });

  test('step 3: choosing "selected" and then nothing is an error, and Regions and groups are checked', async () => {
    const wrapper = await render();
    await fillName(wrapper);
    await next(wrapper);
    await chooseService(wrapper, 'ec2');
    await next(wrapper);
    await act(async () => wizard(wrapper).findContent().findRadioGroup().findInputByValue('some').click());
    const [regions, groups] = wizard(wrapper).findContent().findAllInputs();
    await setInput(regions, 'us-east-1, mars-1');
    await setInput(groups, 'bad$group');
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Accounts and Regions');
    expect(content(wrapper)).toContain('Choose which accounts the workload covers.');
    expect(content(wrapper)).toContain('"mars-1" is not a Region name such as us-east-1.');
    expect(content(wrapper)).toContain('"bad$group" is not a valid group name.');
  });

  test('the review lists the choices and counts the accounts of the scope', async () => {
    const wrapper = await render();
    await toReview(wrapper);
    expect(stepTitle(wrapper)).toBe('Review and create');
    const text = content(wrapper);
    expect(text).toContain('Billing');
    expect(text).toContain('ec2');
    expect(text).toContain('All accounts I can scan');
    expect(text).toContain('60% and above');
    expect(text).toContain('This scope matches 12 accounts you can use');
    expect(endpoints.resolveSelectors).toHaveBeenCalledWith(['*'], 1);
    expect(primary(wrapper).getElement().textContent).toBe('Create workload');
  });

  test('the review says so when the scope matches no account, and when the count cannot be read', async () => {
    endpoints.resolveSelectors.mockRejectedValueOnce(new ApiError('One or more selected accounts are not available to you. Reference: abc-12345678.', 404, 'abc-12345678', 'account_not_found'));
    let wrapper = await render();
    await toReview(wrapper);
    expect(content(wrapper)).toContain('This scope matches 0 accounts you can use');
    await act(async () => root.unmount());
    root = createRoot(container);
    endpoints.resolveSelectors.mockRejectedValueOnce(new Error('network down'));
    wrapper = await render();
    await toReview(wrapper, { name: 'Another' });
    expect(content(wrapper)).toContain('The number of matching accounts could not be checked.');
  });

  test('Create workload sends the body in the API field names, tells the user and opens the new dashboard', async () => {
    endpoints.createWorkload.mockResolvedValue({ workload: normalizeWorkload(rawWorkload({ workload_id: 'billing-77aa', name: 'Billing' })), warnings: [] });
    const wrapper = await render();
    await toReview(wrapper);
    await next(wrapper);
    expect(endpoints.createWorkload).toHaveBeenCalledWith({
      name: 'Billing',
      description: '',
      services: ['ec2'],
      accounts: ['*'],
      regions: [],
      allowed_groups: [],
      watch_threshold_pct: 60,
      scan_enabled: true,
    });
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Created Billing.' });
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'billing-77aa' });
  });

  test('warnings of the server (an unknown service code) are shown to the approver', async () => {
    endpoints.createWorkload.mockResolvedValue({
      workload: normalizeWorkload(rawWorkload({ workload_id: 'billing-77aa', name: 'Billing' })),
      warnings: [{ code: 'unknown_service_code', service_code: 'mediaconnect', message: 'The service code mediaconnect is not listed by Service Quotas.' }],
    });
    const wrapper = await render();
    await toReview(wrapper);
    await next(wrapper);
    expect(notify).toHaveBeenCalledWith({ type: 'warning', content: 'Created Billing. The service code mediaconnect is not listed by Service Quotas.' });
  });

  test('two quick clicks on Create send one request', async () => {
    endpoints.createWorkload.mockReturnValue(new Promise(() => undefined));
    const wrapper = await render();
    await toReview(wrapper);
    await act(async () => {
      primary(wrapper).click();
      primary(wrapper).click();
    });
    expect(endpoints.createWorkload).toHaveBeenCalledTimes(1);
  });

  test('Cancel goes back to the list', async () => {
    const wrapper = await render();
    await act(async () => wizard(wrapper).findCancelButton().click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'list', workloadId: '' });
  });

  test('the server can still refuse: its field messages are shown on the step that has the field', async () => {
    endpoints.createWorkload.mockRejectedValue(
      new ApiError('Fix the fields. Reference: abc-12345678.', 400, 'abc-12345678', 'invalid_workload')
    );
    // The refusal carries the fields in its details.
    endpoints.createWorkload.mockRejectedValue(Object.assign(new ApiError('Fix the fields. Reference: abc-12345678.', 400, 'abc-12345678', 'invalid_workload'), { details: { fields: { services: 'Service "x y" is not valid.' } } }));
    const wrapper = await render();
    await toReview(wrapper);
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Services');
    expect(content(wrapper)).toContain('Service "x y" is not valid.');
    expect(onNavigate).not.toHaveBeenCalled();
  });

  test('a name taken since the form was opened goes back to the name', async () => {
    endpoints.createWorkload.mockRejectedValue(new ApiError('Another workload has this name. Reference: abc-12345678.', 409, 'abc-12345678', 'workload_name_taken'));
    const wrapper = await render();
    await toReview(wrapper);
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Name and alert level');
    expect(content(wrapper)).toContain('Another workload has this name.');
  });

  test('another refusal is shown as text and nothing is lost', async () => {
    endpoints.createWorkload.mockRejectedValue(new ApiError('You can have at most 50 workloads. Reference: abc-12345678.', 409, 'abc-12345678', 'workload_limit_reached'));
    const wrapper = await render();
    await toReview(wrapper);
    jest.useFakeTimers();
    try {
      await next(wrapper);
      expect(content(wrapper)).toContain('You can have at most 50 workloads. Reference: abc-12345678.');
      expect(stepTitle(wrapper)).toBe('Review and create');
      expect(primary(wrapper).getElement().textContent).toBe('Create workload');
      // The focus stays on the button, so the refusal is also announced.
      await act(async () => jest.advanceTimersByTime(5000));
      const announced = Array.from(document.querySelectorAll('[aria-live="assertive"]')).map((node) => node.textContent).join(' ');
      expect(announced).toContain('You can have at most 50 workloads. Reference: abc-12345678.');
    } finally {
      jest.useRealTimers();
    }
  });
});

describe('editing a workload', () => {
  test('starts from a fresh read and fills the form from the workload', async () => {
    const wrapper = await render({ workloadId: 'shop-ab12' });
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2); // the directory, and the read that makes the revision current
    expect(container.querySelector('h1').textContent).toBe('Edit Shop');
    expect(wizard(wrapper).findContent().findInput().getInputValue()).toBe('Shop');
    expect(wizard(wrapper).findContent().findAllInputs()[2].getInputValue()).toBe('70');
  });

  test('Save changes sends the revision that was read, and the other steps start from the workload', async () => {
    endpoints.updateWorkload.mockResolvedValue({ workload: normalizeWorkload(rawWorkload({ workload_id: 'shop-ab12', name: 'Shop' })), warnings: [] });
    const wrapper = await render({ workloadId: 'shop-ab12' });
    await next(wrapper);
    expect(wizard(wrapper).findContent().findMultiselect().findTokens().map((t) => t.getElement().textContent)).toEqual(['ec2', 'custom-svcNot in the list']);
    await next(wrapper);
    const [regions, groups] = wizard(wrapper).findContent().findAllInputs();
    expect(regions.getInputValue()).toBe('us-east-1');
    expect(groups.getInputValue()).toBe('platform');
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Review and save');
    expect(primary(wrapper).getElement().textContent).toBe('Save changes');
    await next(wrapper);
    expect(endpoints.updateWorkload).toHaveBeenCalledWith('shop-ab12', {
      name: 'Shop',
      description: 'The checkout path',
      services: ['ec2', 'custom-svc'],
      accounts: ['self', '222222222222'],
      regions: ['us-east-1'],
      allowed_groups: ['platform'],
      watch_threshold_pct: 70,
      scan_enabled: true,
      revision: 4,
    });
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Saved Shop.' });
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'shop-ab12' });
  });

  test('a name the workload already has is not a clash with itself', async () => {
    const wrapper = await render({ workloadId: 'shop-ab12' });
    await next(wrapper);
    expect(stepTitle(wrapper)).toBe('Services');
  });

  test('a stale revision shows an alert with Reload, and Reload reads the current version into the form', async () => {
    endpoints.updateWorkload.mockRejectedValue(new ApiError('Changed. Reference: abc-12345678.', 409, 'abc-12345678', 'revision_conflict'));
    const wrapper = await render({ workloadId: 'shop-ab12' });
    await next(wrapper);
    await next(wrapper);
    await next(wrapper);
    await next(wrapper);
    expect(content(wrapper)).toContain('The workload changed');
    expect(content(wrapper)).toContain('This workload was changed by someone else after you opened it.');
    endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), rawWorkload({ workload_id: 'shop-ab12', name: 'Shop renamed', revision: 5 })));
    const reload = wizard(wrapper).findContent().findAlert().findActionSlot().find('button');
    await act(async () => reload.click());
    expect(container.querySelector('h1').textContent).toBe('Edit Shop renamed');
    expect(stepTitle(wrapper)).toBe('Name and alert level');
    expect(wizard(wrapper).findContent().findInput().getInputValue()).toBe('Shop renamed');
  });

  test('a workload that does not exist is not found', async () => {
    await render({ workloadId: 'gone-0000' });
    expect(container.textContent).toContain('Workload not found');
  });

  test('while the read is running it says so', async () => {
    endpoints.fetchWorkloads.mockReturnValue(new Promise(() => undefined));
    await render({ workloadId: 'shop-ab12' });
    expect(container.textContent).toContain('Loading the workload');
  });
});

describe('the built-in workload', () => {
  test('has two settings and nothing else: the watch level and the scheduled scan', async () => {
    endpoints.updateWorkload.mockResolvedValue({ workload: normalizeWorkload(rawAllWorkload()), warnings: [] });
    const wrapper = await render({ workloadId: 'all' });
    expect(wrapper.findWizard()).toBeNull();
    expect(container.textContent).toContain('This workload covers the default services in every account you can use.');
    const watch = wrapper.findInput();
    expect(watch.getInputValue()).toBe('60');
    await setInput(watch, '75');
    await act(async () => wrapper.findCheckbox().findNativeInput().click());
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Save changes').click());
    expect(endpoints.updateWorkload).toHaveBeenCalledWith('all', { scan_enabled: false, watch_threshold_pct: 75, revision: 0 });
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'all' });
  });

  test('checks the watch level and keeps the focus on it', async () => {
    const wrapper = await render({ workloadId: 'all' });
    await setInput(wrapper.findInput(), '10');
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Save changes').click());
    expect(container.textContent).toContain('Enter a whole number from 50 to 79.');
    expect(endpoints.updateWorkload).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(wrapper.findInput().findNativeInput().getElement());
  });

  test('Cancel goes back to the dashboard of the workload', async () => {
    const wrapper = await render({ workloadId: 'all' });
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Cancel').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'all' });
  });

  test('a stale revision offers Reload here too', async () => {
    endpoints.updateWorkload.mockRejectedValue(new ApiError('Changed. Reference: abc-12345678.', 409, 'abc-12345678', 'revision_conflict'));
    const wrapper = await render({ workloadId: 'all' });
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Save changes').click());
    expect(container.textContent).toContain('The workload changed');
    expect(wrapper.findAlert().findActionSlot().find('button')).not.toBeNull();
  });
});
