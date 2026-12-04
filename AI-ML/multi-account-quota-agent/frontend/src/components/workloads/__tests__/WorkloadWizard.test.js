// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The wizard on its own: the steps, the checks per step, the body it sends, and what it reports. The page tests cover the same
// wizard through the route; these call it with props.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import WorkloadWizard, { BuiltInWorkloadForm, WATCH_HELPER } from '../WorkloadWizard';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';
import { DEFAULT_LIMITS, normalizeWorkload } from '../../../lib/workloads';
import { rawAllWorkload, rawWorkload } from '../../../testing/workloadFixtures';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onSaved = jest.fn();
const onCancel = jest.fn();
const onReload = jest.fn();

const CATALOG = { fromApi: true, services: [{ code: 'ec2', name: 'Amazon EC2', category: 'Compute', isDefault: true }] };

async function render(props = {}) {
  await act(async () => root.render(<WorkloadWizard onSaved={onSaved} onCancel={onCancel} onReload={onReload} {...props} />));
  return createWrapper(container);
}
const content = (wrapper) => wrapper.findWizard().findContent();
const next = async (wrapper) => act(async () => wrapper.findWizard().findPrimaryButton().click());
const title = (wrapper) => content(wrapper).find('h2').getElement().textContent;

beforeEach(() => {
  jest.resetAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchCatalog.mockResolvedValue(CATALOG);
  endpoints.fetchAccountSummary.mockResolvedValue({ total: 3, standalone: 3, organizations: [] });
  endpoints.fetchAccountsPage.mockResolvedValue({ accounts: [], total: 0, nextToken: '' });
  endpoints.fetchOus.mockResolvedValue([]);
  endpoints.resolveSelectors.mockResolvedValue({ accountIds: ['self'], matched: 1, truncated: false });
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

async function fillValid(wrapper, name = 'Billing') {
  await act(async () => content(wrapper).findInput().setInputValue(name));
  await next(wrapper);
  const select = content(wrapper).findMultiselect();
  await act(async () => select.openDropdown());
  await act(async () => select.selectOptionByValue('ec2'));
  await next(wrapper);
  await next(wrapper);
}

describe('WorkloadWizard', () => {
  test('starts on the first step with the alert level helper and a scheduled scan that is on', async () => {
    const wrapper = await render();
    expect(title(wrapper)).toBe('Name and alert level');
    expect(content(wrapper).getElement().textContent).toContain(WATCH_HELPER);
    expect(content(wrapper).findCheckbox().findNativeInput().getElement().checked).toBe(true);
    expect(wrapper.findWizard().findPrimaryButton().getElement().textContent).toBe('Next');
  });

  test('the description is one line: a single-line input that says so, not a text area that accepts line breaks the API refuses', async () => {
    const wrapper = await render();
    expect(content(wrapper).getElement().querySelectorAll('textarea')).toHaveLength(0);
    expect(content(wrapper).getElement().textContent).toContain('Optional. One line, up to 300 characters.');
    const description = content(wrapper).findAllInputs()[1];
    await act(async () => description.setInputValue('The checkout path'));
    expect(description.getInputValue()).toBe('The checkout path');
  });

  test('the watch level starts at 60 and follows the limits it is given', async () => {
    const wrapper = await render({ limits: { ...DEFAULT_LIMITS, watchMax: 70 } });
    expect(content(wrapper).findAllInputs()[2].getInputValue()).toBe('60');
    await act(async () => content(wrapper).findInput().setInputValue('Billing'));
    await act(async () => content(wrapper).findAllInputs()[2].setInputValue('75'));
    await next(wrapper);
    expect(content(wrapper).getElement().textContent).toContain('Enter a whole number from 50 to 70.');
  });

  test('names that other workloads have are refused, and the check ignores case and spaces at the ends', async () => {
    const wrapper = await render({ otherNames: ['Billing'] });
    await act(async () => content(wrapper).findInput().setInputValue('  billing '));
    await next(wrapper);
    expect(content(wrapper).getElement().textContent).toContain('Another workload has this name.');
  });

  test('the review has the Create workload button and a created workload is reported with its warnings', async () => {
    const created = { workload: normalizeWorkload(rawWorkload({ workload_id: 'billing-77aa', name: 'Billing' })), warnings: [{ code: 'unknown_service_code', message: 'x' }] };
    endpoints.createWorkload.mockResolvedValue(created);
    const wrapper = await render();
    await fillValid(wrapper);
    expect(wrapper.findWizard().findPrimaryButton().getElement().textContent).toBe('Create workload');
    await next(wrapper);
    expect(endpoints.createWorkload).toHaveBeenCalledTimes(1);
    expect(onSaved).toHaveBeenCalledWith(created);
  });

  test('editing sends the revision of the workload that was given, and uses the Save wording', async () => {
    endpoints.updateWorkload.mockResolvedValue({ workload: normalizeWorkload(rawWorkload()), warnings: [] });
    const wrapper = await render({ workload: normalizeWorkload(rawWorkload({ revision: 9 })) });
    await next(wrapper);
    await next(wrapper);
    await next(wrapper);
    expect(title(wrapper)).toBe('Review and save');
    await next(wrapper);
    expect(endpoints.updateWorkload).toHaveBeenCalledWith('checkout-0a9f', expect.objectContaining({ name: 'Checkout', revision: 9 }));
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  test('a revision conflict offers Reload, which calls the reload handler', async () => {
    endpoints.updateWorkload.mockRejectedValue(new ApiError('Changed. Reference: abc-12345678.', 409, 'abc-12345678', 'revision_conflict'));
    const wrapper = await render({ workload: normalizeWorkload(rawWorkload()) });
    await next(wrapper);
    await next(wrapper);
    await next(wrapper);
    await next(wrapper);
    await act(async () => content(wrapper).findAlert().findActionSlot().find('button').click());
    expect(onReload).toHaveBeenCalledTimes(1);
    expect(onSaved).not.toHaveBeenCalled();
  });

  test('a network failure keeps the form and says what happened', async () => {
    endpoints.createWorkload.mockRejectedValue(new Error('network down'));
    const wrapper = await render();
    await fillValid(wrapper);
    await next(wrapper);
    expect(content(wrapper).getElement().textContent).toContain('The request did not complete.');
    expect(title(wrapper)).toBe('Review and create');
  });

  test('the steps can be walked back without losing what was typed', async () => {
    const wrapper = await render();
    await fillValid(wrapper, 'Kept name');
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    await act(async () => wrapper.findWizard().findPreviousButton().click());
    expect(title(wrapper)).toBe('Name and alert level');
    expect(content(wrapper).findInput().getInputValue()).toBe('Kept name');
  });
});

describe('BuiltInWorkloadForm', () => {
  const workload = () => normalizeWorkload(rawAllWorkload({ revision: 2, watch_threshold_pct: 65, scan_enabled: false }));

  async function renderBuiltIn(props = {}) {
    await act(async () => root.render(<BuiltInWorkloadForm workload={workload()} onSaved={onSaved} onCancel={onCancel} onReload={onReload} {...props} />));
    return createWrapper(container);
  }

  test('starts from the two settings of the workload', async () => {
    const wrapper = await renderBuiltIn();
    expect(wrapper.findInput().getInputValue()).toBe('65');
    expect(wrapper.findCheckbox().findNativeInput().getElement().checked).toBe(false);
  });

  test('sends the two fields and the revision, and nothing else', async () => {
    endpoints.updateWorkload.mockResolvedValue({ workload: workload(), warnings: [] });
    const wrapper = await renderBuiltIn();
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Save changes').click());
    expect(endpoints.updateWorkload).toHaveBeenCalledWith('all', { scan_enabled: false, watch_threshold_pct: 65, revision: 2 });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  test('a refusal with field messages shows them on the field', async () => {
    endpoints.updateWorkload.mockRejectedValue(
      Object.assign(new ApiError('Fix. Reference: abc-12345678.', 400, 'abc-12345678', 'invalid_workload'), { details: { fields: { watch_threshold_pct: 'The server says no.' } } })
    );
    const wrapper = await renderBuiltIn();
    await act(async () => wrapper.findAllButtons().find((b) => b.getElement().textContent.trim() === 'Save changes').click());
    expect(container.textContent).toContain('The server says no.');
  });
});
