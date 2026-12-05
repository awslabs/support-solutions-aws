// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The chat page with workloads: the workload selector beside the account selector, the accounts
// that the workload decides, the scoping line, and the request that carries the workload.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ChatPage, { scopeOf } from '../ChatPage';
import { retryLast, sendMessage, useChatState } from '../../components/chat/chatStore';
import { useAccountDirectory } from '../../components/accounts/AccountDirectory';
import { useWorkloadDirectory } from '../../components/workloads/WorkloadDirectory';

jest.mock('../../components/chat/chatStore');
jest.mock('../../components/accounts/AccountDirectory', () => ({ useAccountDirectory: jest.fn() }));
jest.mock('../../components/workloads/WorkloadDirectory', () => ({ useWorkloadDirectory: jest.fn() }));
jest.mock('../../components/accounts/AccountSelector', () => ({
  __esModule: true,
  default: ({ disabled }) => <button type="button" data-testid="account-selector" disabled={disabled}>Accounts</button>,
}));
jest.mock('../../components/workloads/WorkloadSelector', () => ({
  __esModule: true,
  default: ({ selectedId, onChange, allLabel, disabled }) => (
    <div data-testid="workload-selector" data-selected={selectedId} data-all-label={allLabel} data-disabled={String(disabled)}>
      <button type="button" data-testid="pick" onClick={() => onChange('payments-a1b2')}>pick</button>
      <button type="button" data-testid="clear" onClick={() => onChange('')}>clear</button>
    </div>
  ),
}));
jest.mock('../../components/chat/Conversation', () => ({
  __esModule: true,
  default: ({ onRetry, onResetSelection }) => (
    <div>
      <button type="button" data-testid="retry" onClick={onRetry}>retry</button>
      <button type="button" data-testid="reset-selection" onClick={onResetSelection}>reset</button>
    </div>
  ),
}));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const WORKLOADS = [
  { workloadId: 'all', name: 'All accounts', virtual: true },
  { workloadId: 'payments-a1b2', name: 'Payments' },
  { workloadId: 'orders-c3d4', name: 'Orders' },
];

let container;
let root;
let setSelectedId;

function directory(patch = {}) {
  useWorkloadDirectory.mockReturnValue({ workloads: WORKLOADS, loading: false, error: '', selectedId: '', setSelectedId, ...patch });
}

async function render(notify = jest.fn()) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<ChatPage notify={notify} />);
  });
  return createWrapper(container);
}

const byTestId = (id) => container.querySelector(`[data-testid="${id}"]`);
const type = async (wrapper, text) => {
  const input = wrapper.findPromptInput();
  await act(async () => {
    input.setTextareaValue(text);
  });
  await act(async () => {
    input.findActionButton().click();
  });
};

beforeEach(() => {
  jest.resetAllMocks();
  setSelectedId = jest.fn();
  useChatState.mockReturnValue({ messages: [], loading: false });
  useAccountDirectory.mockReturnValue({ requestAccounts: ['222222222222'] });
  sendMessage.mockReturnValue(true);
  directory();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('the workload selector in Chat', () => {
  test('is placed beside the account selector with "No workload" as the default label', async () => {
    await render();

    const selector = byTestId('workload-selector');
    expect(selector.getAttribute('data-all-label')).toBe('No workload');
    expect(selector.getAttribute('data-selected')).toBe('');
    expect(byTestId('account-selector')).not.toBeNull();
    // The workload selector comes first, in the same header as the account selector.
    expect(selector.compareDocumentPosition(byTestId('account-selector')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(selector.closest('h1, header, [class*="header"]')).toBe(byTestId('account-selector').closest('h1, header, [class*="header"]'));
  });

  test('choosing a workload stores the choice in the directory; the selector gets the same id back', async () => {
    await render();

    await act(async () => byTestId('pick').click());

    expect(setSelectedId).toHaveBeenCalledWith('payments-a1b2');
  });

  test('an empty value from the selector clears the choice', async () => {
    await render();

    await act(async () => byTestId('pick').click());
    await act(async () => byTestId('clear').click());
    expect(setSelectedId).toHaveBeenLastCalledWith('');
  });

  test('the selector is disabled while an answer is being generated', async () => {
    useChatState.mockReturnValue({ messages: [], loading: true });
    await render();

    expect(byTestId('workload-selector').getAttribute('data-disabled')).toBe('true');
  });
});

describe('with no workload chosen', () => {
  test('the account selector is enabled, there is no helper or scoping line, and the question carries the accounts only', async () => {
    const wrapper = await render();

    expect(byTestId('account-selector').disabled).toBe(false);
    expect(container.textContent).not.toContain('The workload decides the accounts.');
    expect(container.textContent).not.toContain('Scoped to the workload');
    await type(wrapper, 'How is Lambda?');
    expect(sendMessage).toHaveBeenCalledWith('How is Lambda?', expect.any(Function), ['222222222222'], '');
  });
});

describe('with a workload chosen', () => {
  beforeEach(() => directory({ selectedId: 'payments-a1b2' }));

  test('the account selector is disabled with the helper "The workload decides the accounts."', async () => {
    await render();

    expect(byTestId('account-selector').disabled).toBe(true);
    expect(container.textContent).toContain('The workload decides the accounts.');
  });

  test('a line says which workload the questions are scoped to', async () => {
    await render();

    expect(container.textContent).toContain('Scoped to the workload "Payments": answers cover its services, accounts and Regions.');
  });

  test('the question is sent with the workload id', async () => {
    const wrapper = await render();

    await type(wrapper, 'What is closest to its limit?');

    expect(sendMessage).toHaveBeenCalledWith('What is closest to its limit?', expect.any(Function), ['222222222222'], 'payments-a1b2');
  });

  test('Try again repeats the failed question in the same scope', async () => {
    useChatState.mockReturnValue({
      messages: [
        { role: 'user', text: 'hello' },
        { role: 'agent', text: '**Error:** The request did not complete.' },
      ],
      loading: false,
    });
    await render();

    await act(async () => byTestId('retry').click());

    expect(retryLast).toHaveBeenCalledWith(expect.any(Function), ['222222222222'], 'payments-a1b2');
  });

  test('Use all accessible accounts resets the selection and repeats the refused question over every account', async () => {
    const setSelection = jest.fn();
    useAccountDirectory.mockReturnValue({ requestAccounts: ['o-gone123456'], setSelection });
    directory({ selectedId: '' });
    useChatState.mockReturnValue({
      messages: [
        { role: 'user', text: 'hello' },
        { role: 'agent', text: '**Error:** Part of your account selection cannot be used right now.', code: 'account_not_found' },
      ],
      loading: false,
    });
    await render();

    await act(async () => byTestId('reset-selection').click());

    expect(setSelection).toHaveBeenCalledWith(['*']);
    expect(retryLast).toHaveBeenCalledWith(expect.any(Function), ['*'], '');
  });

  test('the account selector is disabled by the workload even when no answer is running', async () => {
    useChatState.mockReturnValue({ messages: [{ role: 'user', text: 'hi' }], loading: false });
    await render();

    expect(byTestId('account-selector').disabled).toBe(true);
  });
});

describe('a stored choice that no longer matches a workload', () => {
  test('is ignored once the list has loaded: nothing is scoped and nothing is sent', async () => {
    directory({ selectedId: 'deleted-0000' });
    const wrapper = await render();

    expect(byTestId('workload-selector').getAttribute('data-selected')).toBe('');
    expect(byTestId('account-selector').disabled).toBe(false);
    expect(container.textContent).not.toContain('Scoped to the workload');
    await type(wrapper, 'hello');
    expect(sendMessage).toHaveBeenCalledWith('hello', expect.any(Function), ['222222222222'], '');
  });

  test('is trusted while the list loads, using the id as the name', async () => {
    directory({ selectedId: 'payments-a1b2', workloads: [], loading: true });
    const wrapper = await render();

    expect(container.textContent).toContain('Scoped to the workload "payments-a1b2"');
    await type(wrapper, 'hello');
    expect(sendMessage).toHaveBeenCalledWith('hello', expect.any(Function), ['222222222222'], 'payments-a1b2');
  });

  test('is trusted when the list could not be loaded', async () => {
    directory({ selectedId: 'payments-a1b2', workloads: [], error: 'The request did not complete.' });
    await render();

    expect(byTestId('workload-selector').getAttribute('data-selected')).toBe('payments-a1b2');
  });
});

describe('scopeOf', () => {
  test('scopeOf matches workloads by workloadId or workload_id and falls back to the id as the name', () => {
    expect(scopeOf({ workloads: [{ workload_id: 'a-1234', name: 'A' }], selectedId: 'a-1234' })).toEqual({ id: 'a-1234', name: 'A' });
    expect(scopeOf({ workloads: [{ workloadId: 'a-1234' }], selectedId: 'a-1234' })).toEqual({ id: 'a-1234', name: 'a-1234' });
    expect(scopeOf({ workloads: undefined, selectedId: '' })).toEqual({ id: '', name: '' });
    expect(scopeOf({ workloads: [], selectedId: 'a-1234' })).toEqual({ id: '', name: '' });
  });
});
