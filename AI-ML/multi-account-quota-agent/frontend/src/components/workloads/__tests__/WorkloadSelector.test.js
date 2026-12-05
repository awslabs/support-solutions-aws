// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The select that picks a workload: options, the first option for none, loading and error states, and nothing at all without workloads.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import WorkloadSelector from '../WorkloadSelector';
import { WorkloadDirectoryProvider } from '../WorkloadDirectory';
import * as endpoints from '../../../lib/endpoints';
import { normalizeWorkloadList } from '../../../lib/workloads';
import { rawAllWorkload, rawList, rawSummary, rawWorkload } from '../../../testing/workloadFixtures';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onChange = jest.fn();

const list = (...workloads) => normalizeWorkloadList(rawList({ workloads }));
const SHOP = rawWorkload({ workload_id: 'shop-ab12', name: 'Shop', summary: rawSummary({ health: 'WARNING' }) });

async function render(props = {}, { provider = true } = {}) {
  await act(async () => {
    root.render(
      provider ? (
        <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
          <WorkloadSelector onChange={onChange} {...props} />
        </WorkloadDirectoryProvider>
      ) : (
        <WorkloadSelector onChange={onChange} {...props} />
      )
    );
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), SHOP));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = ''; // a dropdown that expands to the viewport is a portal in the body
});

const VIEWPORT = { expandToViewport: true }; // the selector expands to the viewport, so its dropdown is rendered outside the select
const optionTexts = (select) =>
  select
    .findDropdown(VIEWPORT)
    .findOptions()
    .map((option) => [option.findLabel().getElement().textContent, option.findDescription() ? option.findDescription().getElement().textContent : ''].filter(Boolean).join(' / '));

describe('WorkloadSelector', () => {
  test('without a provider, or without any workload, it renders nothing', async () => {
    await render({}, { provider: false });
    expect(container.innerHTML).toBe('');
    await act(async () => root.unmount());
    root = createRoot(container);
    endpoints.fetchWorkloads.mockResolvedValue(list());
    await render();
    expect(container.innerHTML).toBe('');
  });

  test('offers the first option for none, then every workload with its health', async () => {
    const wrapper = await render();
    const select = wrapper.findSelect();
    expect(select.findTrigger().getElement().textContent).toContain('All workloads');
    await act(async () => select.openDropdown());
    expect(optionTexts(select)).toEqual(['All workloads', 'All accounts / Healthy', 'Shop / Warning']);
  });

  test('the first option is named by the caller, for example "No workload" in Chat', async () => {
    const wrapper = await render({ allLabel: 'No workload' });
    expect(wrapper.findSelect().findTrigger().getElement().textContent).toContain('No workload');
  });

  test('shows the selected workload and reports a choice by id, and the first option as an empty id', async () => {
    const wrapper = await render({ selectedId: 'shop-ab12' });
    const select = wrapper.findSelect();
    expect(select.findTrigger().getElement().textContent).toContain('Shop');
    await act(async () => select.openDropdown());
    await act(async () => select.selectOption(1, VIEWPORT));
    expect(onChange).toHaveBeenLastCalledWith('');
    await act(async () => select.openDropdown());
    await act(async () => select.selectOption(3, VIEWPORT));
    expect(onChange).toHaveBeenLastCalledWith('shop-ab12');
  });

  test('an unknown selected id reads as the first option', async () => {
    const wrapper = await render({ selectedId: 'gone-0000' });
    expect(wrapper.findSelect().findTrigger().getElement().textContent).toContain('All workloads');
  });

  test('can be disabled and carries an accessible name', async () => {
    await render({ disabled: true, ariaLabel: 'Workload for the chat' });
    expect(container.querySelector('button[disabled], [aria-disabled="true"]')).not.toBeNull();
    expect(container.querySelector('[aria-label="Workload for the chat"], [aria-labelledby]')).not.toBeNull();
  });

  test('while loading it says so, and after a failure it offers a retry that loads again', async () => {
    endpoints.fetchWorkloads.mockReturnValueOnce(new Promise(() => undefined));
    let wrapper = await render();
    await act(async () => wrapper.findSelect().openDropdown());
    expect(wrapper.findSelect().findDropdown(VIEWPORT).getElement().textContent).toContain('Loading workloads');
    await act(async () => root.unmount());
    root = createRoot(container);

    endpoints.fetchWorkloads.mockRejectedValueOnce(new Error('network down'));
    wrapper = await render();
    await act(async () => wrapper.findSelect().openDropdown());
    expect(wrapper.findSelect().findDropdown(VIEWPORT).getElement().textContent).toContain('The request did not complete');
    endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), SHOP));
    await act(async () => wrapper.findSelect().findErrorRecoveryButton(VIEWPORT).click());
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(3);
  });
});
