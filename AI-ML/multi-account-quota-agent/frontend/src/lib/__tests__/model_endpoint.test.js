// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The /model fetcher: GET /model, resolving already-normalized data. Kept in its own file so that
// endpoints.test.js keeps a single owner.
import { ApiError } from '../api';
import { fetchModel } from '../endpoints';
import { configure, jsonResponse, storeTokens } from '../../testing/helpers';

beforeEach(() => {
  localStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
});

const OK = {
  status: 'ok',
  model_id: 'eu.anthropic.claude-sonnet-4-6',
  kind: 'profile',
  routing: 'geographic',
  family: 'claude',
  region: 'eu-west-1',
  prompt_caching: true,
  temperature: true,
  thinking_by_default: false,
  max_output_tokens: 1536,
  degraded: [],
  price: { input_usd_per_million: 3.3, output_usd_per_million: 16.5 },
  price_status: 'set',
};

describe('fetchModel', () => {
  test('reads GET /model with the id token and no body', async () => {
    fetch.mockResolvedValue(jsonResponse({ chat: OK, scan: { ...OK, same_as_chat: true } }));

    await fetchModel();

    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('https://api.example.com/prod/model');
    expect(init.method).toBe('GET');
    expect(init.body).toBeUndefined();
    expect(init.headers.Authorization).toBe('id-1');
  });

  test('resolves normalized data: camelCase roles with the price pair and the scan marker', async () => {
    fetch.mockResolvedValue(jsonResponse({ chat: OK, scan: { ...OK, model_id: 'eu.amazon.nova-pro-v1:0', prompt_caching: false, price: null, price_status: 'not_set' } }));

    const model = await fetchModel();

    expect(model.chat).toMatchObject({ status: 'ok', modelId: 'eu.anthropic.claude-sonnet-4-6', routing: 'geographic', priceStatus: 'set', price: { inputUsdPerMillion: 3.3, outputUsdPerMillion: 16.5 } });
    expect(model.scan).toMatchObject({ modelId: 'eu.amazon.nova-pro-v1:0', promptCaching: false, price: null, priceStatus: 'not_set', sameAsChat: false });
  });

  test('an invalid configuration is HTTP 200 with both roles, and resolves rather than rejects', async () => {
    fetch.mockResolvedValue(
      jsonResponse({
        chat: { status: 'invalid', reason: 'not_configured', message: 'No model is configured. Set the ModelId stack parameter.' },
        scan: { status: 'invalid', reason: 'not_configured', message: 'No model is configured. Set the ModelId stack parameter.', same_as_chat: true },
      })
    );

    const model = await fetchModel();

    expect(model.chat).toMatchObject({ status: 'invalid', reason: 'not_configured', message: 'No model is configured. Set the ModelId stack parameter.' });
    expect(model.scan.sameAsChat).toBe(true);
  });

  test('a failed call rejects with the readable message and the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'internal', message: 'Something went wrong', correlation_id: 'srv-12345678' }, { status: 500 }));

    const failure = await fetchModel().catch((err) => err);

    expect(failure).toBeInstanceOf(ApiError);
    expect(failure.message).toMatch(/Something went wrong/);
    expect(failure.message).toMatch(/Reference: srv-12345678/);
  });

  test('passes the abort signal on', async () => {
    fetch.mockResolvedValue(jsonResponse({ chat: OK, scan: OK }));
    const controller = new AbortController();

    await fetchModel({ signal: controller.signal });

    expect(fetch.mock.calls[0][1].signal).toBe(controller.signal);
  });
});
