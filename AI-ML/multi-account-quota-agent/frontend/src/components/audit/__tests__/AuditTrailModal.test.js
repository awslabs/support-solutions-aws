// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AuditTrailModal from '../AuditTrailModal';
import { ApiError } from '../../../lib/api';
import { normalizeAuditEvents } from '../../../lib/audit';
import * as endpoints from '../../../lib/endpoints';
import { CHAT_EVENT, CORRELATION_ID, EVENTS_RESPONSE } from '../../../testing/auditFixtures';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onDismiss = jest.fn();

async function render(props = {}) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<AuditTrailModal correlationId={CORRELATION_ID} visible onDismiss={onDismiss} {...props} />);
  });
  return createWrapper().findModal();
}

const events = () => normalizeAuditEvents(EVENTS_RESPONSE);
const rowTexts = (modal) => modal.findContent().findTable().findRows().map((row) => row.getElement().textContent);
const buttonWithText = (scope, text) => scope.findAllButtons().find((button) => button.getElement().textContent.includes(text));

beforeEach(() => {
  jest.resetAllMocks();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AuditTrailModal', () => {
  test('asks for the events of the trace ID and shows a loading state while they are on their way', async () => {
    endpoints.fetchAuditEvents.mockReturnValue(new Promise(() => undefined));
    const modal = await render();

    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(1);
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith(CORRELATION_ID, expect.objectContaining({ signal: expect.anything() }));
    expect(modal.findHeader().getElement().textContent).toContain('Audit trail');
    expect(modal.findContent().findTable().findLoadingText().getElement().textContent).toBe('Loading audit records');
    expect(modal.findContent().getElement().textContent).toContain(CORRELATION_ID);
  });

  test('shows one row per event with time, action, outcome, who and a short summary of what happened', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue(events());
    const modal = await render();
    const table = modal.findContent().findTable();
    const rows = rowTexts(modal);

    expect(rows).toHaveLength(3);
    expect(table.findColumnHeaders().map((header) => header.getElement().textContent)).toEqual(['Time', 'Action', 'Outcome', 'Who', 'What']);

    // Chat answer: who (e-mail, groups, source address) and what (model, tokens, tools with durations).
    expect(rows[0]).toContain('chat.query');
    expect(rows[0]).toContain('Success');
    expect(rows[0]).toContain('asha@example.com');
    expect(rows[0]).toContain('Groups: quota-approvers, platform');
    expect(rows[0]).toContain('From 203.0.113.7');
    expect(rows[0]).toContain('Model us.anthropic.claude-sonnet-4-6');
    expect(rows[0]).toContain('410 out');
    expect(rows[0]).toContain('Tools: scan_quotas (1.8 s), forecast (error, 320 ms)');

    expect(rows[1]).toContain('pipeline.completed');
    expect(rows[1]).toContain('Pipeline 7c9e6679: complete, severity Warning, 12 quotas found');

    // The account id is cut to its last four digits.
    expect(rows[2]).toContain('accounts.registered');
    expect(rows[2]).toContain('Account Production (…9012)');
    expect(table.getElement().textContent).not.toContain('123456789012');

    expect(modal.findContent().getElement().textContent).toContain('(3)');
  });

  test('the time cell reads in local time and carries the UTC time as its tooltip', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue(events());
    const modal = await render();
    const time = modal.findContent().findTable().findRows()[0].getElement().querySelector('time');

    expect(time.getAttribute('datetime')).toBe(CHAT_EVENT.ts);
    expect(time.getAttribute('title')).toBe('2026-10-09 08:15:30 UTC');
    expect(time.textContent).toMatch(/2026/);
  });

  test('Show details reveals the redacted JSON record with a copy button, and Hide details removes it', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue(events());
    const modal = await render();
    const firstRow = () => modal.findContent().findTable().findRows()[0];

    expect(firstRow().getElement().querySelector('[role="region"]')).toBeNull();
    const show = buttonWithText(firstRow(), 'Show details');
    expect(show.getElement().getAttribute('aria-expanded')).toBe('false');
    expect(show.getElement().getAttribute('aria-label')).toMatch(/^Show details of chat\.query at /);

    await act(async () => show.click());
    const region = firstRow().getElement().querySelector('[role="region"]');
    expect(region).not.toBeNull();
    expect(region.getAttribute('aria-label')).toBe('Record of chat.query');
    expect(region.textContent).toContain('"action": "chat.query"');
    // Hashes only: the prompt and the answer are not in the record.
    expect(region.textContent).toContain('"prompt_sha256"');
    expect(region.textContent).toContain(CHAT_EVENT.prompt_sha256);
    expect(region.querySelector('button[aria-label="Copy record"]')).not.toBeNull();
    const hide = buttonWithText(firstRow(), 'Hide details');
    expect(hide.getElement().getAttribute('aria-expanded')).toBe('true');
    // Other rows stay closed.
    expect(modal.findContent().findTable().findRows()[1].getElement().querySelector('[role="region"]')).toBeNull();

    await act(async () => hide.click());
    expect(firstRow().getElement().querySelector('[role="region"]')).toBeNull();
  });

  test('says how the records are kept: written once, in the customer table, archived with Object Lock', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue(events());
    const modal = await render();
    const text = modal.findContent().getElement().textContent;

    expect(text).toContain('Records are written once. The application cannot edit or delete them.');
    expect(text).toContain('your own DynamoDB audit table (default retention 400 days)');
    expect(text).toContain('archived to an S3 bucket with Object Lock');
    const about = modal.findContent().findLink();
    expect(about.getElement().textContent).toBe('About');
    expect(about.getElement().getAttribute('href')).toBe('#/about');
  });

  test('no records is an empty state that says they can take a few seconds and who can see what', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue([]);
    const modal = await render();
    const text = modal.findContent().getElement().textContent;

    expect(text).toContain('No audit records found for this ID');
    expect(text).toContain('Records can take a few seconds to appear');
    expect(text).toContain('You can only see your own records unless you are an approver.');
    expect(modal.findContent().findTable().findRows()).toHaveLength(0);
  });

  test.each([401, 403, 404])('HTTP %i explains the access rule and offers no retry', async (status) => {
    endpoints.fetchAuditEvents.mockRejectedValue(new ApiError(`Refused with ${status}. Reference: srv-12345678.`, status, 'srv-12345678'));
    const modal = await render();
    const alert = modal.findContent().findAlert();

    expect(alert.findHeader().getElement().textContent).toBe('You cannot view these audit records');
    expect(alert.findContent().getElement().textContent).toContain('You can only see your own records unless you are an approver.');
    expect(alert.findContent().getElement().textContent).toContain(`Refused with ${status}. Reference: srv-12345678.`);
    expect(alert.findActionSlot()).toBeNull();
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(1);
  });

  test('a server error offers Retry, and Retry asks again and shows the records', async () => {
    endpoints.fetchAuditEvents.mockRejectedValueOnce(new ApiError('Failed to process request. Reference: srv-12345678.', 500, 'srv-12345678'));
    endpoints.fetchAuditEvents.mockResolvedValueOnce(events());
    const modal = await render();
    const alert = modal.findContent().findAlert();

    expect(alert.findHeader().getElement().textContent).toBe('The audit records could not be loaded');
    expect(alert.findContent().getElement().textContent).toContain('Failed to process request. Reference: srv-12345678.');
    expect(modal.findContent().findTable()).toBeNull();

    await act(async () => alert.findActionSlot().findButton().click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(2);
    expect(modal.findContent().findAlert()).toBeNull();
    expect(rowTexts(modal)).toHaveLength(3);
  });

  test('a network failure offers Retry too', async () => {
    endpoints.fetchAuditEvents.mockRejectedValue(new ApiError('The request did not complete.', 0, 'cid-12345678', 'network'));
    const modal = await render();
    const alert = modal.findContent().findAlert();

    expect(alert.findContent().getElement().textContent).toContain('The request did not complete.');
    expect(alert.findActionSlot().findButton().getElement().textContent).toBe('Retry');
  });

  test('an id the API would reject is explained without a request', async () => {
    const modal = await render({ correlationId: 'bad id' });

    expect(endpoints.fetchAuditEvents).not.toHaveBeenCalled();
    expect(modal.findContent().findAlert().getElement().textContent).toContain('A trace ID is 8 to 64 letters, digits or hyphens.');
    expect(modal.findContent().findAlert().findActionSlot()).toBeNull();
  });

  test('Refresh reads the records again', async () => {
    endpoints.fetchAuditEvents.mockResolvedValueOnce([]);
    endpoints.fetchAuditEvents.mockResolvedValueOnce(events());
    const modal = await render();
    expect(rowTexts(modal)).toHaveLength(0);

    const refresh = modal.findContent().findButton('button[aria-label="Refresh audit records"]');
    await act(async () => refresh.click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(2);
    expect(rowTexts(modal)).toHaveLength(3);
  });

  test('Close and the dismiss button both ask to close', async () => {
    endpoints.fetchAuditEvents.mockResolvedValue(events());
    const modal = await render();

    await act(async () => buttonWithText(modal.findFooter(), 'Close').click());
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(modal.findDismissButton().getElement().getAttribute('aria-label')).toBe('Close audit trail');
    await act(async () => modal.findDismissButton().click());
    expect(onDismiss).toHaveBeenCalledTimes(2);
  });

  test('nothing is requested while the dialog is closed', async () => {
    await render({ visible: false });
    expect(endpoints.fetchAuditEvents).not.toHaveBeenCalled();
  });
});
