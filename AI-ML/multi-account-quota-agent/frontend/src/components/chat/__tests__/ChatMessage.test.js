// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// What a reply shows under its text: the cost line, "price not set", and the selection note.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import ChatMessage, { PRICE_NOT_SET_TEXT, selectionNote } from '../ChatMessage';

// react-markdown is an ES module that this jest setup does not transform: the text is enough here.
jest.mock('../MarkdownContent', () => ({ __esModule: true, default: ({ text }) => <div data-testid="markdown">{text}</div> }));
jest.mock('../../audit/AuditTrailButton', () => ({ __esModule: true, default: ({ correlationId }) => <span>{`audit ${correlationId}`}</span> }));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

async function render(message) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<ChatMessage message={message} index={1} canRetry={false} onRetry={() => undefined} />);
  });
  return container.textContent;
}

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('the cost line of an answer', () => {
  test('a list price shows the estimate', async () => {
    const text = await render({ role: 'agent', text: 'Lambda is at 61%.', correlation_id: 'srv-12345678', cost_usd: 0.0258 });

    expect(text).toContain('about $0.03 (list-price estimate)');
    expect(text).not.toContain('price not set');
  });

  test('a model without a price shows "Cost estimate: price not set" instead of the cost line', async () => {
    const text = await render({ role: 'agent', text: 'Lambda is at 61%.', correlation_id: 'srv-12345678', price_not_set: true });

    expect(PRICE_NOT_SET_TEXT).toBe('Cost estimate: price not set');
    expect(text).toContain('Cost estimate: price not set');
    expect(text).not.toContain('list-price estimate');
    expect(text).not.toContain('$');
  });

  test('the marker wins when a cost is also present', async () => {
    const text = await render({ role: 'agent', text: 'x', price_not_set: true, cost_usd: 0.5 });

    expect(text).toContain('Cost estimate: price not set');
    expect(text).not.toContain('$0.50');
  });

  test('an answer with neither shows no cost line at all', async () => {
    const text = await render({ role: 'agent', text: 'x', correlation_id: 'srv-12345678' });

    expect(text).not.toContain('Cost estimate');
    expect(text).not.toContain('list-price estimate');
  });
});

describe('the selection note', () => {
  test('an answer that used fewer accounts than were selected says how many were matched and used', async () => {
    const text = await render({ role: 'agent', text: 'Here is the overview.', selection: { matched: 140, used: 25 } });

    expect(text).toContain('Here is the overview.');
    expect(text).toContain('Your selection matches 140 accounts. This answer uses the first 25. Choose an organizational unit to narrow it, or create a workload for scheduled coverage.');
  });

  test('an answer without a selection block has no note', async () => {
    const text = await render({ role: 'agent', text: 'Here is the overview.' });

    expect(text).not.toContain('Your selection matches');
  });

  test('the note is plain text: no dash, no emoji, no exclamation mark', () => {
    const note = selectionNote({ matched: 140, used: 25 });

    expect(note).not.toMatch(/[\u2013\u2014!]/);
    expect(note).not.toMatch(/\p{Extended_Pictographic}/u);
  });

  test('a user message and a failure are not changed', async () => {
    expect(await render({ role: 'user', text: 'hello' })).toContain('hello');
    await act(async () => root.unmount());
    container.remove();
    expect(await render({ role: 'agent', text: '**Error:** The request did not complete.' })).toContain('Could not get a response');
  });
});

describe('a failure caused by an unusable account selection', () => {
  const failure = { role: 'agent', text: '**Error:** Part of your account selection cannot be used right now.', code: 'account_not_found' };

  async function renderFailure(message, props) {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<ChatMessage message={message} index={1} canRetry onRetry={props.onRetry} onResetSelection={props.onResetSelection} />);
    });
    return Array.from(container.querySelectorAll('button')).map((button) => button.textContent.trim());
  }

  test('the newest failure offers to use every accessible account instead of a plain retry', async () => {
    const onRetry = jest.fn();
    const onResetSelection = jest.fn();
    const buttons = await renderFailure(failure, { onRetry, onResetSelection });

    expect(buttons).toEqual(['Use all accessible accounts and try again']);
    await act(async () => container.querySelector('button').click());
    expect(onResetSelection).toHaveBeenCalledTimes(1);
    expect(onRetry).not.toHaveBeenCalled();
  });

  test('any other failure keeps Try again', async () => {
    const buttons = await renderFailure({ role: 'agent', text: '**Error:** The request failed.' }, { onRetry: jest.fn(), onResetSelection: jest.fn() });
    expect(buttons).toEqual(['Try again']);
  });
});
