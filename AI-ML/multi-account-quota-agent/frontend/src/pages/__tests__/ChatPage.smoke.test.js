// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The chat page with its real children and no workload provider above it (the default, empty workload directory): it shows no
// workload line and sends a question without a workload_id.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import ChatPage from '../ChatPage';
import { resetChat } from '../../components/chat/chatStore';
import { configure, jsonResponse, storeTokens } from '../../testing/helpers';

// react-markdown is an ES module that this jest setup does not transform.
jest.mock('../../components/chat/MarkdownContent', () => ({ __esModule: true, default: ({ text }) => <div>{text}</div> }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
  resetChat();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

test('renders the welcome, no workload line, and sends a question without workload_id', async () => {
  fetch.mockResolvedValue(jsonResponse({ response: 'All quiet.', correlation_id: 'srv-12345678', usage: { cost_usd_estimate: null, cost_basis: 'price_not_set' } }));
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<ChatPage notify={jest.fn()} />));
  const wrapper = createWrapper(container);

  expect(container.textContent).toContain('Welcome to');
  expect(container.textContent).not.toContain('Scoped to the workload');
  expect(container.textContent).not.toContain('The workload decides the accounts.');

  const input = wrapper.findPromptInput();
  await act(async () => input.setTextareaValue('How is Lambda?'));
  await act(async () => input.findActionButton().click());
  await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));

  const body = JSON.parse(fetch.mock.calls[0][1].body);
  expect(body.message).toBe('How is Lambda?');
  expect(body).not.toHaveProperty('workload_id');
  expect(container.textContent).toContain('All quiet.');
  expect(container.textContent).toContain('Cost estimate: price not set');
});
