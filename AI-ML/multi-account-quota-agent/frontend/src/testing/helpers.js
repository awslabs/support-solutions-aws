// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Shared fixtures for the lib tests.
import { act } from 'react';
import { CONFIG } from '../lib/config';

export function fakeJwt(claims) {
  const encode = (value) => btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${encode({ alg: 'none' })}.${encode(claims)}.signature`;
}

export function configure() {
  CONFIG.apiEndpoint = 'https://api.example.com/prod';
  CONFIG.cognito = { domain: 'https://auth.example.com', clientId: 'client-1' };
}

// Stores tokens the way setTokens does; expiresInMs may be negative for an expired token.
export function storeTokens({ idToken = 'id-1', accessToken = 'access-1', refreshToken = 'refresh-1', expiresInMs = 3600 * 1000 } = {}) {
  localStorage.setItem('id_token', idToken);
  localStorage.setItem('access_token', accessToken);
  if (refreshToken) localStorage.setItem('refresh_token', refreshToken);
  localStorage.setItem('token_expiry', String(Date.now() + expiresInMs));
}

export function jsonResponse(body, { status = 200, headers = {} } = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (name) => headers[name] || headers[name.toLowerCase()] || null },
    json: async () => {
      if (body === undefined) throw new SyntaxError('Unexpected end of JSON input');
      return body;
    },
  };
}

export const tokenResponse = (overrides = {}) => jsonResponse({ id_token: 'id-2', access_token: 'access-2', expires_in: 3600, ...overrides });

// Runs `assertion` until it stops throwing: every `interval` ms, inside act so that React flushes what the wait lets happen, for at most
// `timeout` ms. When the time is up it runs the assertion once more, so the failure is the real one. It replaces a fixed wait, which fails
// when the machine is busy and the timer it waits for runs late.
export async function waitFor(assertion, { timeout = 3000, interval = 10 } = {}) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try {
      assertion();
      return;
    } catch (error) {
      // not yet: wait one interval and look again
    }
    // eslint-disable-next-line no-await-in-loop
    await act(async () => new Promise((resolve) => setTimeout(resolve, interval)));
  }
  assertion();
}
