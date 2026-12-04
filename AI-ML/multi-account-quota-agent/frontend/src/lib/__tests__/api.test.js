// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { ApiError, apiDelete, apiGet, apiPost, describeFailure, friendlyNetworkMessage } from '../api';
import { hasStoredSession, onSessionExpired } from '../auth';
import { configure, jsonResponse, storeTokens, tokenResponse } from '../../testing/helpers';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

beforeEach(() => {
  localStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
});

describe('apiRequest', () => {
  test('sends the ID token and a fresh correlation id on every call', async () => {
    fetch.mockResolvedValue(jsonResponse({ ok: true }));

    await apiGet('/accounts');
    await apiGet('/accounts');

    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('https://api.example.com/prod/accounts');
    expect(init.headers.Authorization).toBe('id-1');
    expect(init.headers['X-Correlation-Id']).toMatch(UUID);
    expect(init.headers['Content-Type']).toBeUndefined();
    expect(fetch.mock.calls[1][1].headers['X-Correlation-Id']).not.toBe(init.headers['X-Correlation-Id']);
  });

  test('posts a JSON body and surfaces the correlation id from the response body', async () => {
    fetch.mockResolvedValue(jsonResponse({ response: 'hi', correlation_id: 'srv-12345678' }));

    const result = await apiPost('/query', { message: 'hello' });

    const init = fetch.mock.calls[0][1];
    expect(init.method).toBe('POST');
    expect(init.headers['Content-Type']).toBe('application/json');
    expect(JSON.parse(init.body)).toEqual({ message: 'hello' });
    expect(result).toEqual({ status: 200, data: { response: 'hi', correlation_id: 'srv-12345678' }, correlationId: 'srv-12345678' });
  });

  test('falls back to the response header, then to the id the client sent', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ a: 1 }, { headers: { 'X-Correlation-Id': 'hdr-12345678' } }));
    expect((await apiGet('/x')).correlationId).toBe('hdr-12345678');

    fetch.mockResolvedValueOnce(jsonResponse({ a: 1 }));
    const result = await apiGet('/x');
    expect(result.correlationId).toBe(fetch.mock.calls[1][1].headers['X-Correlation-Id']);
  });

  test('resolves 204 with null data', async () => {
    fetch.mockResolvedValue(jsonResponse(undefined, { status: 204 }));
    await expect(apiDelete('/session/abc')).resolves.toMatchObject({ status: 204, data: null });
    expect(fetch.mock.calls[0][1].method).toBe('DELETE');
  });

  test('returns an error status with its JSON body instead of throwing', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'daily_limit', limit: 200, used: 200 }, { status: 429 }));
    await expect(apiPost('/query', {})).resolves.toMatchObject({ status: 429, data: { error: 'daily_limit' } });
  });

  test('throws a readable ApiError for a failure without a JSON body', async () => {
    fetch.mockResolvedValue(jsonResponse(undefined, { status: 502 }));
    const error = await apiGet('/x').catch((err) => err);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(502);
    expect(error.message).toMatch(/HTTP 502/);
  });

  test('on 401 renews the token once and retries with it', async () => {
    fetch
      .mockResolvedValueOnce(jsonResponse({ message: 'Unauthorized' }, { status: 401 }))
      .mockResolvedValueOnce(tokenResponse())
      .mockResolvedValueOnce(jsonResponse({ ok: true }));

    const result = await apiGet('/accounts');

    expect(result.data).toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[1][0]).toBe('https://auth.example.com/oauth2/token');
    expect(fetch.mock.calls[2][1].headers.Authorization).toBe('id-2');
    // The retry is the same logical call, so it keeps the correlation id.
    expect(fetch.mock.calls[2][1].headers['X-Correlation-Id']).toBe(fetch.mock.calls[0][1].headers['X-Correlation-Id']);
  });

  test('a second 401 ends the session: tokens cleared, listeners told, readable message', async () => {
    const expired = jest.fn();
    const off = onSessionExpired(expired);
    fetch
      .mockResolvedValueOnce(jsonResponse({}, { status: 401 }))
      .mockResolvedValueOnce(tokenResponse())
      .mockResolvedValueOnce(jsonResponse({}, { status: 401 }));

    const error = await apiGet('/accounts').catch((err) => err);
    off();

    expect(error).toMatchObject({ name: 'ApiError', status: 401, code: 'session_expired', message: 'Your session expired. Sign in again.' });
    expect(expired).toHaveBeenCalledTimes(1);
    expect(hasStoredSession()).toBe(false);
  });

  test('a failed renewal ends the session without sending the request again', async () => {
    const expired = jest.fn();
    const off = onSessionExpired(expired);
    fetch.mockResolvedValueOnce(jsonResponse({}, { status: 401 })).mockResolvedValueOnce(jsonResponse({ error: 'invalid_grant' }, { status: 400 }));

    const error = await apiGet('/accounts').catch((err) => err);
    off();

    expect(error.code).toBe('session_expired');
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(expired).toHaveBeenCalled();
  });

  test('a network TypeError with an expired token renews and retries (a 401 the browser could not read)', async () => {
    storeTokens({ expiresInMs: 10 * 60 * 1000 }); // valid, so the first attempt is sent; it expires "during" the call
    fetch.mockImplementationOnce(async () => {
      localStorage.setItem('token_expiry', String(Date.now() - 1000));
      throw new TypeError('Failed to fetch');
    });
    fetch.mockResolvedValueOnce(tokenResponse()).mockResolvedValueOnce(jsonResponse({ ok: 1 }));

    const result = await apiGet('/accounts');

    expect(result.data).toEqual({ ok: 1 });
    expect(fetch.mock.calls[2][1].headers.Authorization).toBe('id-2');
  });

  test('a network TypeError with a valid token is not retried and never reads "Failed to fetch"', async () => {
    fetch.mockRejectedValue(new TypeError('Failed to fetch'));

    const error = await apiPost('/pipeline', {}).catch((err) => err);

    expect(fetch).toHaveBeenCalledTimes(1);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 0, code: 'network' });
    expect(error.message).not.toMatch(/Failed to fetch/);
    expect(error.message).toMatch(/^The request did not complete\. The browser did not get a response from the service\./);
    expect(error.message).not.toMatch(/29 seconds/); // a call past the gateway limit comes back as a 504 body, not as a network failure
    expect(error.message).toContain(`Reference: ${fetch.mock.calls[0][1].headers['X-Correlation-Id']}`);
  });

  test('rethrows an abort so callers can tell cancellation from failure', async () => {
    const abort = Object.assign(new Error('aborted'), { name: 'AbortError' });
    fetch.mockRejectedValue(abort);
    await expect(apiGet('/x')).rejects.toBe(abort);
    expect(friendlyNetworkMessage(abort)).toBe('The request was cancelled.');
  });

  test('stops with a readable message when the sign-in service cannot be reached for a missing session', async () => {
    localStorage.clear();
    const error = await apiGet('/x').catch((err) => err);
    expect(error).toMatchObject({ code: 'session_expired' });
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe('describeFailure', () => {
  test('uses the message of the standard error body and appends the reference', () => {
    expect(describeFailure(500, { error: 'internal', message: 'Pipeline execution failed', correlation_id: 'x' }, 'abc-12345678')).toBe(
      'Pipeline execution failed. Reference: abc-12345678.'
    );
  });

  test('explains a daily limit with the counts and the reset time', () => {
    const text = describeFailure(429, { error: 'daily_limit', limit: 200, used: 200, resets_at: '2026-10-10T00:00:00Z' }, 'abc-12345678');
    expect(text).toMatch(/daily usage limit \(200 of 200\)/);
    expect(text).toMatch(/It resets at/);
    expect(text).toMatch(/Reference: abc-12345678\.$/);
  });

  test('words the gateway timeout (504) as the 29-second limit and keeps the reference', () => {
    const body = { error: 'service_error', message: 'Endpoint request timed out', correlation_id: 'req-12345678' };
    expect(describeFailure(504, body, 'req-12345678')).toBe(
      'The request ran longer than the 29 seconds that API Gateway allows. Try fewer services or a narrower question. Reference: req-12345678.'
    );
  });

  test('a 504 or a timed-out text that is not the gateway timeout keeps its own words', () => {
    expect(describeFailure(504, { message: 'Network error communicating with endpoint' }, 'abc-12345678')).toBe(
      'Network error communicating with endpoint. Reference: abc-12345678.'
    );
    expect(describeFailure(500, { message: 'Bedrock call timed out' }, '')).toBe('Bedrock call timed out.');
  });

  test('says which HTTP status failed when the body has nothing readable', () => {
    expect(describeFailure(503, null)).toBe('The request failed with HTTP 503.');
    expect(describeFailure(500, {}, '')).toBe('The request failed with HTTP 500.');
  });
});
