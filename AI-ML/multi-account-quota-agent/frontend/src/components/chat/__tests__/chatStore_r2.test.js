// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// What the second round of features adds to the chat store: a model without a price, a workload scope and the
// selection block of a truncated selection. The older cases stay in chatStore.test.js.
import { resetChat, retryLast, sendMessage } from '../chatStore';
import { HISTORY_KEY, loadHistory, saveHistory } from '../storage';
import { configure, jsonResponse, storeTokens } from '../../../testing/helpers';

const state = () => loadHistory();

async function settle() {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

const bodyOf = (index = 0) => JSON.parse(fetch.mock.calls[index][1].body);

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
  resetChat();
});

describe('a model without a price', () => {
  test('cost_basis price_not_set marks the reply and leaves out the cost', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'Lambda is at 61%.', correlation_id: 'srv-12345678', usage: { cost_usd_estimate: null, cost_basis: 'price_not_set', model_id: 'eu.amazon.nova-pro-v1:0' } }));

    sendMessage('How is Lambda?', jest.fn());
    await settle();

    expect(state()).toEqual([
      { role: 'user', text: 'How is Lambda?' },
      { role: 'agent', text: 'Lambda is at 61%.', correlation_id: 'srv-12345678', price_not_set: true },
    ]);
  });

  test('price_not_set wins over a number that should not be there', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'x', usage: { cost_usd_estimate: 0.05, cost_basis: 'price_not_set' } }));
    sendMessage('hello', jest.fn());
    await settle();

    const [, reply] = state();
    expect(reply.price_not_set).toBe(true);
    expect(reply.cost_usd).toBeUndefined();
  });

  test('a list price keeps the cost and no marker', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'x', usage: { cost_usd_estimate: 0.0258, cost_basis: 'list_price' } }));
    sendMessage('hello', jest.fn());
    await settle();

    const [, reply] = state();
    expect(reply.cost_usd).toBe(0.0258);
    expect(reply.price_not_set).toBeUndefined();
  });

  test('an answer with no usage block has neither a cost nor a marker', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'x' }));
    sendMessage('hello', jest.fn());
    await settle();

    const [, reply] = state();
    expect(reply.cost_usd).toBeUndefined();
    expect(reply.price_not_set).toBeUndefined();
  });

  test('a null estimate without a basis shows nothing', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'x', usage: { cost_usd_estimate: null } }));
    sendMessage('hello', jest.fn());
    await settle();

    const reply = state()[1];
    expect(reply.cost_usd).toBeUndefined();
    expect(reply.price_not_set).toBeUndefined();
  });

  test('the marker survives a reload of the page (it is persisted)', async () => {
    saveHistory([{ role: 'agent', text: 'x', price_not_set: true, cost_usd: 0.5 }]);
    expect(loadHistory()).toEqual([{ role: 'agent', text: 'x', price_not_set: true }]);
    expect(JSON.parse(sessionStorage.getItem(HISTORY_KEY))[0].price_not_set).toBe(true);
  });
});

describe('a workload scope', () => {
  test('the request names the workload and leaves out the accounts', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'ok', correlation_id: 'srv-12345678' }));

    expect(sendMessage('How is the payments workload?', jest.fn(), ['222222222222', 'o-abcde12345'], 'payments-a1b2')).toBe(true);
    await settle();

    const body = bodyOf();
    expect(body.workload_id).toBe('payments-a1b2');
    expect(body.accounts).toBeUndefined();
    expect(body.message).toBe('How is the payments workload?');
  });

  test('without a workload the accounts are sent as before and workload_id is absent', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'ok' }));

    sendMessage('hello', jest.fn(), ['222222222222']);
    await settle();

    expect(bodyOf().accounts).toEqual(['222222222222']);
    expect(bodyOf()).not.toHaveProperty('workload_id');
  });

  test('an empty workload id is no workload', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'ok' }));

    sendMessage('hello', jest.fn(), ['222222222222'], '');
    await settle();

    expect(bodyOf()).not.toHaveProperty('workload_id');
    expect(bodyOf().accounts).toEqual(['222222222222']);
  });

  test('the same session id is used with and without a workload', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'ok' }));

    sendMessage('first', jest.fn(), [], 'payments-a1b2');
    await settle();
    sendMessage('second', jest.fn(), []);
    await settle();

    expect(bodyOf(1).session_id).toBe(bodyOf(0).session_id);
  });

  test('retryLast keeps the workload of the failed attempt', async () => {
    fetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    sendMessage('hello', jest.fn(), ['222222222222'], 'payments-a1b2');
    await settle();
    fetch.mockResolvedValue(jsonResponse({ response: 'hi', correlation_id: 'srv-12345678' }));

    expect(retryLast(jest.fn(), ['222222222222'], 'payments-a1b2')).toBe(true);
    await settle();

    expect(bodyOf(1).workload_id).toBe('payments-a1b2');
    expect(bodyOf(1).accounts).toBeUndefined();
    expect(state().map((message) => message.text)).toEqual(['hello', 'hi']);
  });

  test('a workload that is gone is a readable failure with the reference, and the chat can retry', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'workload_not_found', message: 'Workload not found', correlation_id: 'srv-12345678' }, { status: 404 }));
    const notify = jest.fn();

    sendMessage('hello', notify, [], 'gone-0000');
    await settle();

    const [, answer] = state();
    expect(answer.text).toMatch(/Workload not found/);
    expect(answer.text).toMatch(/Reference: srv-12345678/);
    expect(notify).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' }));
  });
});

describe('a model that is not available', () => {
  test('the 503 message of the server is shown as the failure, with the reference', async () => {
    fetch.mockResolvedValue(
      jsonResponse(
        { error: 'model_unavailable', message: 'Amazon Bedrock refused the call to eu.anthropic.claude-sonnet-4-6 in eu-west-1.', reason: 'access_denied', correlation_id: 'srv-12345678' },
        { status: 503 }
      )
    );

    sendMessage('hello', jest.fn());
    await settle();

    const [, answer] = state();
    expect(answer.text).toMatch(/Amazon Bedrock refused the call to eu\.anthropic\.claude-sonnet-4-6 in eu-west-1\./);
    expect(answer.text).toMatch(/Reference: srv-12345678/);
  });
});

describe('the selection block', () => {
  test('a truncated selection is kept on the reply', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'ok', correlation_id: 'srv-12345678', selection: { matched: 140, used: 25, truncated: true } }));

    sendMessage('hello', jest.fn(), ['o-abcde12345']);
    await settle();

    expect(state()[1].selection).toEqual({ matched: 140, used: 25 });
  });

  test('a block that does not describe a truncation is ignored', async () => {
    for (const selection of [undefined, null, {}, { matched: 25, used: 25, truncated: false }, { matched: 'x', used: 25 }, { matched: 10, used: 25 }, { matched: -1, used: 0 }]) {
      resetChat();
      fetch.mockResolvedValue(jsonResponse({ response: 'ok', selection }));
      sendMessage('hello', jest.fn());
      await settle();
      expect(state()[1].selection).toBeUndefined();
    }
  });

  test('the selection survives a reload and a malformed stored one is dropped', () => {
    saveHistory([
      { role: 'agent', text: 'a', selection: { matched: 140, used: 25, extra: 1 } },
      { role: 'agent', text: 'b', selection: { matched: '140', used: 25 } },
      { role: 'agent', text: 'c', selection: 'x' },
    ]);

    expect(loadHistory()).toEqual([
      { role: 'agent', text: 'a', selection: { matched: 140, used: 25 } },
      { role: 'agent', text: 'b' },
      { role: 'agent', text: 'c' },
    ]);
  });
});

describe('a selection the API refuses', () => {
  const refusal = () => jsonResponse({ error: 'account_not_found', message: 'One or more selected accounts are not available to you', correlation_id: 'srv-12345678' }, { status: 404 });

  test('404 account_not_found is explained, carries the code, and a retry with every account goes through', async () => {
    fetch.mockResolvedValueOnce(refusal());
    const notify = jest.fn();
    sendMessage('How is Lambda?', notify, ['o-gone123456']);
    await settle();

    const [, failure] = state();
    expect(failure.text).toContain('Part of your account selection cannot be used right now');
    expect(failure.text).toContain('waiting for the Multi-Account Quota Agent role');
    expect(failure.text).toContain('Reference: srv-12345678');
    expect(failure.text).not.toContain('not available to you');
    expect(failure.code).toBe('account_not_found');
    expect(notify).toHaveBeenCalledWith({ type: 'error', content: expect.stringContaining('Part of your account selection') });

    fetch.mockResolvedValueOnce(jsonResponse({ response: 'Fine.', correlation_id: 'srv-87654321' }));
    expect(retryLast(jest.fn(), ['*'])).toBe(true);
    await settle();
    expect(bodyOf(1).accounts).toEqual(['*']);
    expect(state()).toEqual([{ role: 'user', text: 'How is Lambda?' }, { role: 'agent', text: 'Fine.', correlation_id: 'srv-87654321' }]);
  });

  test('a refusal of a workload scoped question is not blamed on the account selection', async () => {
    fetch.mockResolvedValueOnce(refusal());
    sendMessage('How is Lambda?', jest.fn(), [], 'payments-a1b2');
    await settle();

    const [, failure] = state();
    expect(failure.text).not.toContain('Part of your account selection');
    expect(failure.code).toBeUndefined();
  });

  test('other 404s keep the server text and no code', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'workload_not_found', message: 'No such workload' }, { status: 404 }));
    sendMessage('How is Lambda?', jest.fn());
    await settle();

    const [, failure] = state();
    expect(failure.text).toContain('No such workload');
    expect(failure.code).toBeUndefined();
  });
});
