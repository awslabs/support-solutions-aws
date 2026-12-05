// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The Workloads page: the list for everyone, and create, edit, delete and scan for approvers; the empty state, the limit and errors.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { WorkloadDirectoryProvider } from '../../components/workloads/WorkloadDirectory';
import WorkloadsPage, { PAGE_DESCRIPTION } from '../WorkloadsPage';
import { ApiError } from '../../lib/api';
import * as endpoints from '../../lib/endpoints';
import { normalizeWorkloadList } from '../../lib/workloads';
import { rawAllWorkload, rawList, rawSummary, rawWorkload } from '../../testing/workloadFixtures';

jest.mock('../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onNavigate = jest.fn();
const notify = jest.fn();

const SHOP = rawWorkload({ workload_id: 'shop-ab12', name: 'Shop', summary: rawSummary({ health: 'WARNING', counts: { critical: 0, warning: 4, watch: 7, inspected: 20, trackable: 15, measured: 15 } }) });
const CHECKOUT = rawWorkload();
const list = (workloads, extra = {}) => normalizeWorkloadList(rawList({ workloads, ...extra }));

async function render({ approver = false } = {}) {
  await act(async () => {
    root.render(
      <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>
        <WorkloadsPage approver={approver} notify={notify} onNavigate={onNavigate} />
      </WorkloadDirectoryProvider>
    );
  });
  return createWrapper(container);
}

const buttonTexts = (wrapper) => wrapper.findAllButtons().map((button) => button.getElement().textContent.trim());
const button = (wrapper, text) => wrapper.findAllButtons().find((candidate) => candidate.getElement().textContent.trim() === text);
const selectRow = async (wrapper, index) => act(async () => wrapper.findTable().findRowSelectionArea(index).find('input').click());

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), CHECKOUT, SHOP]));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  document.body.innerHTML = '';
});

describe('WorkloadsPage as a viewer', () => {
  test('describes what a workload is, with its documented sentence', async () => {
    await render();
    expect(PAGE_DESCRIPTION).toBe(
      'A workload is a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan. This is not a Well-Architected workload review, and it is not the CloudWatch dashboard.'
    );
    expect(container.textContent).toContain(PAGE_DESCRIPTION);
  });

  test('lists the workloads read-only: no create, edit, delete, scan or selection', async () => {
    const wrapper = await render();
    expect(wrapper.findTable().findRows()).toHaveLength(3);
    expect(wrapper.findTable().findRowSelectionArea(1)).toBeNull();
    expect(buttonTexts(wrapper)).not.toEqual(expect.arrayContaining(['Create workload']));
    ['Edit', 'Delete', 'Scan now'].forEach((text) => expect(buttonTexts(wrapper)).not.toContain(text));
  });

  test('shows health, counts, accounts and the last scan per workload', async () => {
    const wrapper = await render();
    const table = wrapper.findTable();
    const cells = (row) => Array.from({ length: 10 }, (_, c) => table.findBodyCell(row, c + 1).getElement().textContent.replace(/\s+/g, ' ').trim());
    expect(cells(1)).toEqual(['All accounts', 'Healthy', '0', '0', '4', '2', '2', 'Each account\'s own', 'On', '1 hour ago']);
    expect(cells(3).slice(0, 6)).toEqual(['Shop', 'Warning', '0', '4', '7', '2']);
  });

  test('the name opens the dashboard of the workload', async () => {
    const wrapper = await render();
    await act(async () => wrapper.findTable().findBodyCell(3, 1).find('a').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'detail', workloadId: 'shop-ab12' });
  });

  test('with no custom workload a viewer is told to ask an approver, and the built-in workload is still listed', async () => {
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload()]));
    const wrapper = await render();
    expect(container.textContent).toContain('No workloads yet');
    expect(container.textContent).toContain('Ask an approver to create one.');
    expect(container.textContent).toContain('Until then, the All accounts workload covers the default services in every account you can use.');
    expect(container.textContent).not.toContain('Create a workload to see its dashboard here.');
    expect(wrapper.findTable().findRows()).toHaveLength(1);
  });

  test('a viewer sees how many accounts they may use, not the entries', async () => {
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), rawWorkload({ accounts: [], accounts_visible: 3, summary: null, created_by: undefined })]));
    const wrapper = await render();
    expect(wrapper.findTable().findBodyCell(2, 7).getElement().textContent).toBe('3');
  });

  test('a failed load is a message with a retry, and not the empty state', async () => {
    endpoints.fetchWorkloads.mockRejectedValueOnce(new ApiError('The workloads could not be read. Reference: abc-12345678.', 500, 'abc-12345678'));
    const wrapper = await render();
    expect(container.textContent).toContain('The workloads could not be loaded');
    expect(container.textContent).toContain('Reference: abc-12345678.');
    expect(container.textContent).not.toContain('No workloads yet');
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), SHOP]));
    await act(async () => wrapper.findAlert().findActionSlot().find('button').click());
    expect(wrapper.findTable().findRows()).toHaveLength(2);
  });

  test('says how often the scheduled scan runs', async () => {
    await render();
    expect(container.textContent).toContain('The scheduled scan runs every 3 hours.');
  });
});

describe('WorkloadsPage is current', () => {
  afterEach(() => jest.restoreAllMocks());

  test('opening the list a minute after the last read reads the workloads again', async () => {
    const now = jest.spyOn(Date, 'now').mockReturnValue(5000000);
    const tree = (show) => (
      <WorkloadDirectoryProvider user={{ sub: 'u-1' }}>{show && <WorkloadsPage approver={false} notify={notify} onNavigate={onNavigate} />}</WorkloadDirectoryProvider>
    );
    await act(async () => root.render(tree(true)));
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    await act(async () => root.render(tree(false)));
    now.mockReturnValue(5000000 + 61000);
    await act(async () => root.render(tree(true)));
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2);
  });
});

describe('WorkloadsPage as an approver', () => {
  test('Create workload opens the form', async () => {
    const wrapper = await render({ approver: true });
    await act(async () => button(wrapper, 'Create workload').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'new', workloadId: '' });
  });

  test('Edit, Delete and Scan now need a selected row', async () => {
    const wrapper = await render({ approver: true });
    expect(button(wrapper, 'Edit').isDisabled()).toBe(true);
    expect(button(wrapper, 'Delete').isDisabled()).toBe(true);
    expect(button(wrapper, 'Scan now')).toBeUndefined();
    await selectRow(wrapper, 2);
    expect(button(wrapper, 'Edit').isDisabled()).toBe(false);
    expect(button(wrapper, 'Delete').isDisabled()).toBe(false);
    expect(button(wrapper, 'Scan now')).toBeDefined();
  });

  test('Edit opens the form of the selected workload', async () => {
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Edit').click());
    expect(onNavigate).toHaveBeenCalledWith({ page: 'workloads', view: 'edit', workloadId: 'shop-ab12' });
  });

  test('the built-in workload can be edited and scanned but not deleted', async () => {
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 1);
    expect(button(wrapper, 'Edit').isDisabled()).toBe(false);
    expect(button(wrapper, 'Scan now')).toBeDefined();
    expect(button(wrapper, 'Delete').isDisabled()).toBe(true);
  });

  test('Scan now scans the selected workload', async () => {
    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Scan now').click());
    expect(endpoints.startFleetScan.mock.calls[0][0]).toMatchObject({ workloadId: 'shop-ab12' });
    expect(container.textContent).toContain('Scanning Shop. A scan of a large scope can take up to 15 minutes.');
  });

  test('Delete asks first, with its documented words, and Cancel changes nothing', async () => {
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Delete').click());
    const modal = createWrapper(document.body).findModal();
    expect(modal.findHeader().getElement().textContent).toBe('Delete workload?');
    expect(modal.findContent().getElement().textContent).toBe('Delete Shop? Its dashboard and history are removed. No account, quota or alert changes.');
    await act(async () => modal.findFooter().findButton('[class*="link"]').click());
    expect(endpoints.deleteWorkload).not.toHaveBeenCalled();
  });

  test('confirming deletes, announces it and reloads the list', async () => {
    endpoints.deleteWorkload.mockResolvedValue({ workloadId: 'shop-ab12', removed: true });
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Delete').click());
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), CHECKOUT]));
    const modal = createWrapper(document.body).findModal();
    await act(async () => modal.findFooter().findButton('[class*="primary"]').click());
    expect(endpoints.deleteWorkload).toHaveBeenCalledWith('shop-ab12');
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Deleted Shop.' });
    expect(wrapper.findTable().findRows()).toHaveLength(2);
    expect(createWrapper(document.body).findModal().isVisible()).toBe(false);
  });

  test('deleting a workload keeps the workload that Chat is scoped to, unless it is the deleted one', async () => {
    endpoints.deleteWorkload.mockResolvedValue({ workloadId: 'shop-ab12', removed: true });
    localStorage.setItem('qs_workload_u-1', 'checkout-0a9f');
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Delete').click());
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), CHECKOUT]));
    await act(async () => createWrapper(document.body).findModal().findFooter().findButton('[class*="primary"]').click());
    expect(endpoints.deleteWorkload).toHaveBeenCalledWith('shop-ab12');
    expect(localStorage.getItem('qs_workload_u-1')).toBe('checkout-0a9f');

    // Deleting the chosen workload clears the choice.
    endpoints.deleteWorkload.mockResolvedValue({ workloadId: 'checkout-0a9f', removed: true });
    await selectRow(wrapper, 2);
    await act(async () => button(wrapper, 'Delete').click());
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload()]));
    await act(async () => createWrapper(document.body).findModal().findFooter().findButton('[class*="primary"]').click());
    expect(endpoints.deleteWorkload).toHaveBeenCalledWith('checkout-0a9f');
    expect(localStorage.getItem('qs_workload_u-1')).toBeNull();
  });

  test('a refused delete stays in the dialog with the server message, and the dialog can be used again', async () => {
    endpoints.deleteWorkload.mockRejectedValueOnce(new ApiError('Only approvers can delete workloads. Reference: abc-12345678.', 403, 'abc-12345678', 'forbidden'));
    const wrapper = await render({ approver: true });
    await selectRow(wrapper, 3);
    await act(async () => button(wrapper, 'Delete').click());
    const modal = () => createWrapper(document.body).findModal();
    await act(async () => modal().findFooter().findButton('[class*="primary"]').click());
    expect(modal().findContent().getElement().textContent).toContain('Only approvers can delete workloads. Reference: abc-12345678.');
    expect(modal().isVisible()).toBe(true);
    endpoints.deleteWorkload.mockResolvedValue({ workloadId: 'shop-ab12', removed: true });
    await act(async () => modal().findFooter().findButton('[class*="primary"]').click());
    expect(endpoints.deleteWorkload).toHaveBeenCalledTimes(2);
  });

  test('with no custom workload the empty state offers to create one', async () => {
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload()]));
    const wrapper = await render({ approver: true });
    expect(container.textContent).toContain('No workloads yet');
    expect(container.textContent).toContain('Create a workload to see its dashboard here.');
    expect(container.textContent).toContain('Until then, the All accounts workload covers the default services in every account you can use.');
    expect(container.textContent).not.toContain('Ask an approver to create one.');
    const createButtons = wrapper.findAllButtons().filter((candidate) => candidate.getElement().textContent.trim() === 'Create workload');
    expect(createButtons).toHaveLength(2);
  });

  test('at the limit Create workload is disabled and the page says why', async () => {
    const many = Array.from({ length: 50 }, (_, i) => rawWorkload({ workload_id: `w${i}-0000`.replace(/^/, ''), name: `Workload ${i}` }));
    endpoints.fetchWorkloads.mockResolvedValue(list([rawAllWorkload(), ...many]));
    const wrapper = await render({ approver: true });
    expect(button(wrapper, 'Create workload').isDisabled()).toBe(true);
    expect(container.textContent).toContain('You reached the limit of 50 workloads');
  });

  test('the table has accessible selection labels', async () => {
    const wrapper = await render({ approver: true });
    expect(wrapper.findTable().findRowSelectionArea(2).find('input').getElement().getAttribute('aria-label')).toBe('Select Checkout');
  });
});
