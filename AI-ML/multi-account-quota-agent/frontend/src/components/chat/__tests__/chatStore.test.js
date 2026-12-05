// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { clearChat, isFailureMessage, resetChat, retryLast, sendMessage } from '../chatStore';
import { loadHistory } from '../storage';
import { configure, jsonResponse, storeTokens } from '../../../testing/helpers';

const SESSION_ID = /^[A-Za-z0-9-]{8,100}$/;

// The store is module-level state; read it through its persisted copy.
const state = () => loadHistory();

async function settle() {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
  resetChat();
});

describe('sendMessage', () => {
  test('posts the stable session id and the chosen accounts, and keeps the trace id and cost of the answer', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'Lambda is at 61%.', session_id: 's', correlation_id: 'srv-12345678', usage: { cost_usd_estimate: 0.0512 } }));

    expect(sendMessage('How is Lambda?', jest.fn(), ['222222222222'])).toBe(true);
    await settle();

    const body = JSON.parse(fetch.mock.calls[0][1].body);
    expect(body.message).toBe('How is Lambda?');
    expect(body.session_id).toMatch(SESSION_ID);
    expect(body.accounts).toEqual(['222222222222']);
    expect(state()).toEqual([
      { role: 'user', text: 'How is Lambda?' },
      { role: 'agent', text: 'Lambda is at 61%.', correlation_id: 'srv-12345678', cost_usd: 0.0512 },
    ]);

    fetch.mockResolvedValue(jsonResponse({ response: 'again', correlation_id: 'srv-87654321' }));
    sendMessage('And EC2?', jest.fn());
    await settle();
    expect(JSON.parse(fetch.mock.calls[1][1].body).session_id).toBe(body.session_id);
    expect(JSON.parse(fetch.mock.calls[1][1].body).accounts).toBeUndefined();
  });

  test('ignores empty text and a second message while one is running', async () => {
    let finish;
    fetch.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    expect(sendMessage('   ', jest.fn())).toBe(false);
    expect(sendMessage('first', jest.fn())).toBe(true);
    expect(sendMessage('second', jest.fn())).toBe(false);
    finish(jsonResponse({ response: 'done' }));
    await settle();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('a daily limit answer becomes a failure message with the reset time and the reference, and notifies', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'daily_limit', limit: 200, used: 200, resets_at: '2026-10-10T00:00:00Z', correlation_id: 'srv-12345678' }, { status: 429 }));
    const notify = jest.fn();

    sendMessage('hello', notify);
    await settle();

    const [, answer] = state();
    expect(isFailureMessage(answer)).toBe(true);
    expect(answer.text).toMatch(/daily usage limit \(200 of 200\)/);
    expect(answer.text).toMatch(/Reference: srv-12345678/);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' }));
  });

  test('a network failure reads as a sentence, never as a bare "Failed to fetch"', async () => {
    fetch.mockRejectedValue(new TypeError('Failed to fetch'));
    sendMessage('hello', jest.fn());
    await settle();
    const [, answer] = state();
    expect(isFailureMessage(answer)).toBe(true);
    expect(answer.text).not.toMatch(/Failed to fetch/);
    expect(answer.text).toMatch(/Reference: /);
  });

  test('retryLast replaces the failed attempt with a new request for the same message', async () => {
    fetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    sendMessage('hello', jest.fn());
    await settle();
    fetch.mockResolvedValue(jsonResponse({ response: 'hi', correlation_id: 'srv-12345678' }));

    expect(retryLast(jest.fn(), ['222222222222'])).toBe(true);
    await settle();

    expect(state().map((message) => message.text)).toEqual(['hello', 'hi']);
    expect(JSON.parse(fetch.mock.calls[1][1].body).accounts).toEqual(['222222222222']);
  });
});

describe('clearChat', () => {
  test('deletes the server session, empties the chat and rotates the session id', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ response: 'hi', correlation_id: 'srv-12345678' }));
    sendMessage('hello', jest.fn());
    await settle();
    const oldId = JSON.parse(fetch.mock.calls[0][1].body).session_id;

    fetch.mockResolvedValueOnce(jsonResponse(undefined, { status: 204 }));
    await expect(clearChat()).resolves.toBeNull();

    expect(fetch.mock.calls[1][0]).toBe(`https://api.example.com/prod/session/${oldId}`);
    expect(fetch.mock.calls[1][1].method).toBe('DELETE');
    expect(state()).toEqual([]);
    fetch.mockResolvedValueOnce(jsonResponse({ response: 'fresh' }));
    sendMessage('new', jest.fn());
    await settle();
    expect(JSON.parse(fetch.mock.calls[2][1].body).session_id).not.toBe(oldId);
  });

  test('still clears the chat when the server cannot delete the session, and returns the reason', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ response: 'hi' }));
    sendMessage('hello', jest.fn());
    await settle();

    fetch.mockResolvedValueOnce(jsonResponse({ error: 'internal', message: 'Could not delete the session' }, { status: 500 }));
    const problem = await clearChat();

    expect(problem).toMatch(/Could not delete the session/);
    expect(state()).toEqual([]);
  });

  test('is ignored while a request is running', async () => {
    let finish;
    fetch.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    sendMessage('hello', jest.fn());
    await expect(clearChat()).resolves.toBeNull();
    expect(fetch).toHaveBeenCalledTimes(1);
    finish(jsonResponse({ response: 'done' }));
    await settle();
  });
});
