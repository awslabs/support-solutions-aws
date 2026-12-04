// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// A truncated selection in Chat: the newest answer's `selection` block shows the dismissible notice above the
// conversation, and the same answer does not repeat the sentence under its text.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ChatPage from '../ChatPage';
import { useChatState } from '../../components/chat/chatStore';
import { useAccountDirectory } from '../../components/accounts/AccountDirectory';
import { useWorkloadDirectory } from '../../components/workloads/WorkloadDirectory';

jest.mock('../../components/chat/chatStore');
jest.mock('../../components/accounts/AccountDirectory', () => ({ useAccountDirectory: jest.fn() }));
jest.mock('../../components/workloads/WorkloadDirectory', () => ({ useWorkloadDirectory: jest.fn() }));
jest.mock('../../components/accounts/AccountSelector', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/workloads/WorkloadSelector', () => ({ __esModule: true, default: () => null }));
jest.mock('../../components/chat/MarkdownContent', () => ({ __esModule: true, default: ({ text }) => <div>{text}</div> }));
jest.mock('../../components/audit/AuditTrailButton', () => ({ __esModule: true, default: () => null }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const NOTICE = 'Your selection matches 140 accounts. Interactive questions and runs use the first 25. Choose an organizational unit, or create a workload for scheduled coverage.';
const NOTE = 'This answer uses the first 25.';

let container;
let root;

async function render(messages) {
  useChatState.mockReturnValue({ messages, loading: false });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<ChatPage notify={jest.fn()} />);
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  useAccountDirectory.mockReturnValue({ requestAccounts: ['*'], selectionNote: null });
  useWorkloadDirectory.mockReturnValue({ workloads: [], loading: false, error: '', selectedId: '', setSelectedId: jest.fn() });
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('the truncated selection in Chat', () => {
  test('the newest answer with a selection block shows the notice once, and the answer does not repeat it', async () => {
    await render([
      { role: 'user', text: 'overview' },
      { role: 'agent', text: 'Here is the overview.', correlation_id: 'srv-12345678', selection: { matched: 140, used: 25 } },
    ]);

    const text = container.textContent;
    expect(text).toContain(NOTICE);
    expect(text.split('Your selection matches 140 accounts').length - 1).toBe(1);
    expect(text).not.toContain(NOTE);
  });

  test('the notice can be dismissed and then the answer stays free of the sentence', async () => {
    const wrapper = await render([{ role: 'agent', text: 'Here is the overview.', correlation_id: 'srv-12345678', selection: { matched: 140, used: 25 } }]);

    await act(async () => wrapper.findAlert().findDismissButton().click());

    expect(container.textContent).not.toContain(NOTICE);
  });

  test('an answer without a selection block, and an older answer, show no notice at the top', async () => {
    await render([
      { role: 'agent', text: 'old', correlation_id: 'srv-1', selection: { matched: 140, used: 25 } },
      { role: 'user', text: 'again' },
      { role: 'agent', text: 'new answer', correlation_id: 'srv-2' },
    ]);

    expect(container.textContent).not.toContain(NOTICE);
    // The older answer keeps its own note under its text.
    expect(container.textContent).toContain(NOTE);
  });
});
