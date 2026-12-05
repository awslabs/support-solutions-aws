// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// FleetScanButton: what it starts (the scan of the scheduled workloads, with no argument) and the refresh it offers afterwards.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import FleetScanButton from '../FleetScanButton';
import * as endpoints from '../../../lib/endpoints';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();

async function render(props) {
  await act(async () => root.render(<FleetScanButton notify={notify} {...props} />));
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('FleetScanButton', () => {
  test('starts the scan of every scheduled workload, with no argument', async () => {
    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(1);
    expect(endpoints.startFleetScan.mock.calls[0]).toEqual([]);
  });

  test('offers to read the overview again once the scan was started, and the button calls the page', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'corr-12345678', status: 'started', message: '' });
    const onRefresh = jest.fn();
    const wrapper = await render({ onRefresh });
    expect(wrapper.findAllButtons().map((button) => button.getElement().textContent.trim())).not.toContain('Refresh the overview');

    await act(async () => wrapper.findAllButtons().find((button) => button.getElement().textContent.trim() === 'Scan fleet').click());
    const refresh = wrapper.findAllButtons().find((button) => button.getElement().textContent.trim() === 'Refresh the overview');
    expect(refresh).toBeDefined();
    await act(async () => refresh.click());
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });
});
