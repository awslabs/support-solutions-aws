// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AuditTrailButton from '../AuditTrailButton';
import ChatMessage from '../../chat/ChatMessage';
import PipelineResults from '../../pipeline/PipelineResults';
import RunDetails from '../../runs/RunDetails';
import * as endpoints from '../../../lib/endpoints';
import { normalizeAuditEvents } from '../../../lib/audit';
import { CORRELATION_ID, EVENTS_RESPONSE, PIPELINE_ID } from '../../../testing/auditFixtures';

jest.mock('../../../lib/endpoints');
// The Markdown renderer is an ES module that Jest does not transform; the reply text is all these tests need.
jest.mock('../../chat/MarkdownContent', () => ({ __esModule: true, default: ({ text }) => <div>{text}</div> }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

async function render(element) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(element);
  });
  return createWrapper(container);
}

const auditButtons = (scope = container) => [...scope.querySelectorAll('button')].filter((button) => button.textContent === 'View audit trail');

beforeEach(() => {
  jest.resetAllMocks();
  endpoints.fetchAuditEvents.mockResolvedValue(normalizeAuditEvents(EVENTS_RESPONSE));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('AuditTrailButton', () => {
  test('is a labelled button that reads nothing until it is used, then opens the audit trail of its trace', async () => {
    await render(<AuditTrailButton correlationId={CORRELATION_ID} />);
    const [button] = auditButtons();

    expect(button.getAttribute('aria-label')).toBe('View audit trail for trace 3f2b8c1e');
    expect(endpoints.fetchAuditEvents).not.toHaveBeenCalled();
    expect(createWrapper().findModal()).toBeNull();

    await act(async () => button.click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith(CORRELATION_ID, expect.anything());
    const modal = createWrapper().findModal();
    expect(modal.findHeader().getElement().textContent).toContain('Audit trail');
    expect(modal.findContent().findTable().findRows()).toHaveLength(3);
  });

  test('reads the records again each time the dialog is opened', async () => {
    await render(<AuditTrailButton correlationId={CORRELATION_ID} />);
    await act(async () => auditButtons()[0].click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(1);

    await act(async () => createWrapper().findModal().findDismissButton().click());
    await act(async () => auditButtons()[0].click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledTimes(2);
  });

  test('can be reached and used from the keyboard: it is a native button', async () => {
    await render(<AuditTrailButton correlationId={CORRELATION_ID} variant="normal" />);
    const [button] = auditButtons();
    expect(button.tagName).toBe('BUTTON');
    expect(button.disabled).toBe(false);
    button.focus();
    expect(document.activeElement).toBe(button);
  });

  test.each([undefined, null, '', 'short', 'not a valid id', 42])('renders nothing for the trace ID %p', async (id) => {
    await render(<AuditTrailButton correlationId={id} />);
    expect(container.innerHTML).toBe('');
  });
});

describe('where the button is offered', () => {
  test('a chat answer shows it beside the trace ID and the copy action', async () => {
    await render(<ChatMessage message={{ role: 'assistant', text: 'You are at 85 percent.', correlation_id: CORRELATION_ID }} index={1} canRetry={false} onRetry={() => undefined} />);
    const trace = container.querySelector('.trace');

    expect(trace.textContent).toContain('trace: 3f2b8c1e');
    expect(trace.querySelector('button[aria-label="Copy trace ID"]')).not.toBeNull();
    const [button] = auditButtons(trace);
    expect(button).toBeDefined();
    expect(button.getAttribute('aria-label')).toBe('View audit trail for trace 3f2b8c1e');
    // It comes after the copy action.
    expect(trace.querySelector('button[aria-label="Copy trace ID"]').compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await act(async () => button.click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith(CORRELATION_ID, expect.anything());
  });

  test('a chat answer without a trace ID has no button', async () => {
    await render(<ChatMessage message={{ role: 'assistant', text: 'Hello' }} index={1} canRetry={false} onRetry={() => undefined} />);
    expect(container.querySelector('.trace')).toBeNull();
    expect(auditButtons()).toHaveLength(0);
  });

  test('a user message and a failed request have no button', async () => {
    await render(<ChatMessage message={{ role: 'user', text: 'How close am I?', correlation_id: CORRELATION_ID }} index={0} canRetry={false} onRetry={() => undefined} />);
    expect(auditButtons()).toHaveLength(0);
  });

  test('the pipeline results header offers the trail of the run, also when the run stopped early', async () => {
    const result = { pipeline_id: PIPELINE_ID, correlation_id: CORRELATION_ID, status: 'timeout', config: {}, steps: {} };
    await render(<PipelineResults result={result} accounts={[]} />);
    const header = container.querySelector('h2');

    expect(header.textContent).toContain('Results');
    expect(auditButtons()).toHaveLength(1);
    await act(async () => auditButtons()[0].click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith(CORRELATION_ID, expect.anything());
  });

  test('a pipeline result without a trace ID shows no header and no button', async () => {
    await render(<PipelineResults result={{ pipeline_id: PIPELINE_ID, status: 'timeout', config: {}, steps: {} }} accounts={[]} />);
    expect(auditButtons()).toHaveLength(0);
    expect(container.querySelector('h2')).toBeNull();
  });

  test('the Runs details header offers the trail of the selected run', async () => {
    const run = { pipeline_id: PIPELINE_ID, correlation_id: CORRELATION_ID, status: 'complete', started_at: '2026-10-09T08:00:00Z', config: {}, steps: {} };
    await render(<RunDetails run={run} />);

    expect(container.querySelector('h2').textContent).toContain('Run details');
    expect(auditButtons()).toHaveLength(1);
    await act(async () => auditButtons()[0].click());
    expect(endpoints.fetchAuditEvents).toHaveBeenCalledWith(CORRELATION_ID, expect.anything());
  });

  test('a run that has no trace ID (an old run kept in the browser) has no button', async () => {
    await render(<RunDetails run={{ pipeline_id: PIPELINE_ID, status: 'complete', config: {}, steps: {} }} />);
    expect(auditButtons()).toHaveLength(0);
  });
});
