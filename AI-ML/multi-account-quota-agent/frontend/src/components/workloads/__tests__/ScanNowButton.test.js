// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Scan now: start the scan, poll the dashboard (every 10 seconds at first, then every 30, for 16 minutes) until the snapshot has the
// scan id of the start, and tell a request that the scanner skipped from a scan that is slow.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ScanNowButton, { FAST_POLLS, MAX_POLLS, POLL_INTERVAL_MS, REFUSAL_CHECKS, SKIPPED_TEXT, SLOW_POLL_INTERVAL_MS, TIMEOUT_TEXT, WAIT_LIMIT_MS } from '../ScanNowButton';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';
import { normalizeWorkloadDashboard } from '../../../lib/workloads';
import { rawDashboard, rawSnapshot } from '../../../testing/workloadFixtures';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const notify = jest.fn();
const onFinished = jest.fn();

const dashboardWith = (scanId) => normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ scan_id: scanId }) }));

async function render(props = {}) {
  await act(async () => {
    root.render(<ScanNowButton workloadId="checkout-0a9f" workloadName="Checkout" notify={notify} onFinished={onFinished} {...props} />);
  });
  return createWrapper(container);
}

const tick = async (ms) => {
  await act(async () => {
    jest.advanceTimersByTime(ms);
  });
};

beforeEach(() => {
  jest.resetAllMocks();
  jest.useFakeTimers();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  jest.useRealTimers();
});

describe('ScanNowButton', () => {
  test('starts the scan of the workload, says so, and polls every 10 seconds until the new scan id shows', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard.mockResolvedValueOnce(dashboardWith('scan-old')).mockResolvedValueOnce(dashboardWith('scan-new'));
    const wrapper = await render();
    expect(wrapper.findButton().getElement().textContent).toContain('Scan now');

    await act(async () => wrapper.findButton().click());
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(1);
    expect(endpoints.startFleetScan.mock.calls[0][0]).toMatchObject({ workloadId: 'checkout-0a9f' });
    expect(container.textContent).toContain('Scanning Checkout. A scan of a large scope can take up to 15 minutes.');
    expect(endpoints.fetchWorkloadDashboard).not.toHaveBeenCalled();

    await tick(POLL_INTERVAL_MS - 1);
    expect(endpoints.fetchWorkloadDashboard).not.toHaveBeenCalled();
    await tick(1);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchWorkloadDashboard.mock.calls[0][0]).toBe('checkout-0a9f');
    expect(container.textContent).toContain('Scanning Checkout.');
    expect(onFinished).not.toHaveBeenCalled();

    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain('Scan finished. The dashboard shows the new numbers.');
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(onFinished.mock.calls[0][0].snapshot.scanId).toBe('scan-new');
    expect(notify).toHaveBeenCalledWith({ type: 'success', content: 'Scan finished.' });

    // Polling has stopped.
    await tick(POLL_INTERVAL_MS * 5);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(2);
  });

  test('the progress is announced to screen readers and the button is busy while it runs', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    await tick(5000); // the live region announces after a short delay
    // Cloudscape announces through a live region of its own, which sits in the document body.
    const announced = Array.from(document.querySelectorAll('[aria-live]')).map((node) => node.textContent).join(' ');
    expect(announced).toContain('Scanning Checkout.');
    expect(wrapper.findButton().findLoadingIndicator()).not.toBeNull();
  });

  test('a second click while the scan runs does not start another', async () => {
    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    const wrapper = await render();
    await act(async () => {
      wrapper.findButton().click();
      wrapper.findButton().click();
    });
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(1);
  });

  test('a 409 says that a scan was requested a moment ago, and the button works again', async () => {
    const refused = new ApiError('A scan was requested. Reference: abc-12345678.', 409, 'abc-12345678', 'scan_already_requested');
    endpoints.startFleetScan.mockRejectedValueOnce(refused);
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    expect(container.textContent).toContain('A scan of Checkout was requested a moment ago. Wait for it to finish.');
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'warning' }));
    expect(endpoints.fetchWorkloadDashboard).not.toHaveBeenCalled();

    endpoints.startFleetScan.mockReturnValue(new Promise(() => undefined));
    await act(async () => wrapper.findButton().click());
    expect(endpoints.startFleetScan).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain('Scanning Checkout.');
  });

  test('any other refusal shows the server message', async () => {
    endpoints.startFleetScan.mockRejectedValueOnce(new ApiError('Only approvers can scan. Reference: abc-12345678.', 403, 'abc-12345678', 'forbidden'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    expect(container.textContent).toContain('Only approvers can scan. Reference: abc-12345678.');
    expect(notify).toHaveBeenCalledWith({ type: 'error', content: 'Only approvers can scan. Reference: abc-12345678.' });
  });

  test('polls for 16 minutes in all: every 10 seconds for two minutes, then every 30 seconds', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    let elapsed = 0;
    for (let i = 0; i < FAST_POLLS; i += 1) {
      await tick(POLL_INTERVAL_MS);
      elapsed += POLL_INTERVAL_MS;
    }
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(FAST_POLLS);
    // From here on the page asks every 30 seconds.
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(FAST_POLLS);
    await tick(SLOW_POLL_INTERVAL_MS - POLL_INTERVAL_MS);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(FAST_POLLS + 1);
    elapsed += SLOW_POLL_INTERVAL_MS;
    for (let i = FAST_POLLS + 1; i < MAX_POLLS; i += 1) {
      await tick(SLOW_POLL_INTERVAL_MS);
      elapsed += SLOW_POLL_INTERVAL_MS;
    }
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(MAX_POLLS);
    expect(elapsed).toBeGreaterThanOrEqual(WAIT_LIMIT_MS);
    expect(elapsed).toBeLessThan(WAIT_LIMIT_MS + SLOW_POLL_INTERVAL_MS);
  });

  test('a scan that does not show up within the limit ends as a warning that names both possible causes, not as an error', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    for (let i = 0; i < MAX_POLLS; i += 1) {
      await tick(i < FAST_POLLS ? POLL_INTERVAL_MS : SLOW_POLL_INTERVAL_MS);
    }
    expect(container.textContent).toContain(TIMEOUT_TEXT);
    expect(TIMEOUT_TEXT).toContain('Another scan may be running, or the request may have been skipped');
    expect(container.querySelector('[class*="status-warning"], [class*="type-warning"]')).not.toBeNull();
    expect(container.querySelector('[class*="status-error"], [class*="type-error"]')).toBeNull();
    expect(notify).toHaveBeenCalledWith({ type: 'warning', content: 'No new scan result yet.' });
    expect(onFinished).not.toHaveBeenCalled();
    await tick(SLOW_POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(MAX_POLLS);
    expect(wrapper.findButton().getElement().textContent).toContain('Scan now');
  });

  test('a request that the scanner skipped because another scan was running is reported at once as skipped, and polling stops', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchAuditEvents.mockResolvedValue([{ action: 'fleet.scan_requested', outcome: 'success' }, { action: 'fleet.scan_completed', outcome: 'refused' }]);
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    await tick(POLL_INTERVAL_MS);

    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith('scan-new', expect.anything());
    expect(container.textContent).toContain(SKIPPED_TEXT);
    expect(notify).toHaveBeenCalledWith({ type: 'warning', content: SKIPPED_TEXT });
    expect(endpoints.fetchWorkloadDashboard).not.toHaveBeenCalled();
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(1);
    expect(wrapper.findButton().getElement().textContent).toContain('Scan now');
  });

  test('the audit record is read at the first polls only, and a scan that completes there is not mistaken for a skipped one', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchAuditEvents.mockResolvedValue([{ action: 'fleet.scan_completed', outcome: 'success' }]);
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    for (let i = 0; i < REFUSAL_CHECKS + 3; i += 1) await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(REFUSAL_CHECKS);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(REFUSAL_CHECKS + 3);
    expect(container.textContent).not.toContain(SKIPPED_TEXT);
    expect(wrapper.findButton().findLoadingIndicator()).not.toBeNull();
  });

  test('an audit read that fails does not end the wait', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchAuditEvents.mockRejectedValue(new ApiError('Forbidden.', 403, 'abc-12345678', 'forbidden'));
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-new'));
    await render();
    await act(async () => createWrapper(container).findButton().click());
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Scan finished.');
  });

  test('a poll that fails does not end the wait, but a workload that is gone does', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValueOnce(dashboardWith('scan-new'));
    await render();
    await act(async () => createWrapper(container).findButton().click());
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Scanning Checkout.');
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Scan finished.');

    endpoints.fetchWorkloadDashboard.mockReset();
    endpoints.fetchWorkloadDashboard.mockRejectedValueOnce(new ApiError('Workload not found. Reference: abc-12345678.', 404, 'abc-12345678', 'workload_not_found'));
    await act(async () => createWrapper(container).findButton().click());
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Workload not found.');
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(1);
  });

  test('leaving the page stops the polling', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: 'scan-new', status: 'started', message: '' });
    endpoints.fetchWorkloadDashboard.mockResolvedValue(dashboardWith('scan-old'));
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    await tick(POLL_INTERVAL_MS);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(1);
    await act(async () => root.unmount());
    root = createRoot(container);
    await tick(POLL_INTERVAL_MS * 3);
    expect(endpoints.fetchWorkloadDashboard).toHaveBeenCalledTimes(1);
  });

  test('without a scan id in the answer, a snapshot written after the click counts', async () => {
    endpoints.startFleetScan.mockResolvedValue({ correlationId: '', status: 'started', message: '' });
    const fresh = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ scan_id: 'x', scanned_at: new Date(Date.now() + 60000).toISOString() }) }));
    endpoints.fetchWorkloadDashboard.mockResolvedValue(fresh);
    const wrapper = await render();
    await act(async () => wrapper.findButton().click());
    await tick(POLL_INTERVAL_MS);
    expect(container.textContent).toContain('Scan finished.');
  });

  test('can be disabled', async () => {
    const wrapper = await render({ disabled: true });
    expect(wrapper.findButton().isDisabled()).toBe(true);
  });
});
