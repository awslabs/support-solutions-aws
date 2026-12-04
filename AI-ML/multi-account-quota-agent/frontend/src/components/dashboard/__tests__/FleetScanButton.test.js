// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import FleetScanButton, { COMPLETED_TEXT, STARTED_TEXT, STARTING_TEXT } from '../FleetScanButton';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();

async function render() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<FleetScanButton notify={notify} />);
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('FleetScanButton', () => {
  test('starts the scan, says that the dashboards update when it finishes, and reports the reference afterwards', async () => {
    let finish;
    endpoints.startFleetScan.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const wrapper = await render();
    const button = wrapper.findButton();
    expect(button.getElement().textContent).toContain('Scan fleet');

    await act(async () => button.click());
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain(STARTING_TEXT);
    // The 25 seconds belong to a scan that runs inside the request, which a deployed stack never does.
    expect(container.textContent).not.toContain('25 seconds');
    expect(container.textContent).not.toMatch(/Scanning \d/);

    await act(async () => finish({ correlationId: 'corr-12345678', status: 'started', message: '' }));
    expect(container.textContent).toContain(STARTED_TEXT);
    expect(STARTED_TEXT).toContain('The dashboards update when it finishes');
    expect(container.textContent).toContain('Reference: corr-12345678.');
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Fleet scan started.' });
  });

  test('a scan that ran inside the request says that it finished', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: '', status: 'completed', message: '' });
    await render();
    await act(async () => createWrapper(container).findButton().click());
    expect(container.textContent).toContain(COMPLETED_TEXT);
  });

  test('one click starts one scan even when clicked twice before the answer arrives', async () => {
    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    const wrapper = await render();
    await act(async () => {
      wrapper.findButton().click();
      wrapper.findButton().click();
    });
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(1);
    expect(container.textContent).toContain(STARTING_TEXT);
  });

  test('shows the message of the API when it supplies one', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: '', status: 'started', message: 'The scan runs in the background.' });
    await render();
    await act(async () => createWrapper(container).findButton().click());
    expect(container.textContent).toContain('The scan runs in the background. New findings are sent to the configured notifiers.');
    expect(container.textContent).not.toContain('Reference:');
  });

  test('a failure is shown in the page and in a notification, and the button works again', async () => {
    endpoints.startFleetScan.mockRejectedValueOnce(new ApiError('Only approvers can start a fleet scan. Reference: scan-12345678.', 403, 'scan-12345678'));
    endpoints.startFleetScan.mockResolvedValueOnce({ correlationId: 'ok-12345678', status: 'started', message: '' });
    const wrapper = await render();

    await act(async () => wrapper.findButton().click());
    expect(container.textContent).toContain('Only approvers can start a fleet scan.');
    expect(container.textContent).toContain('Reference: scan-12345678');
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' }));

    await act(async () => wrapper.findButton().click());
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain('Reference: ok-12345678.');
    expect(container.textContent).not.toContain('Only approvers');
  });
});
