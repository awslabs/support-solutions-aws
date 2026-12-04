// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  AuthError,
  REFRESH_MARGIN_MS,
  clearTokens,
  discardLoginAttempt,
  exchangeCode,
  getIdentity,
  getValidIdToken,
  hasStoredSession,
  isApprover,
  isTokenExpired,
  login,
  normalizeGroups,
  onSessionExpired,
  signalSessionExpired,
  takeReturnHash,
} from '../auth';
import { configure, fakeJwt, jsonResponse, storeTokens, tokenResponse } from '../../testing/helpers';

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  configure();
  global.fetch = jest.fn();
});

describe('getValidIdToken', () => {
  test('returns the stored token without a network call while more than five minutes remain', async () => {
    storeTokens({ expiresInMs: REFRESH_MARGIN_MS + 60 * 1000 });
    await expect(getValidIdToken()).resolves.toBe('id-1');
    expect(fetch).not.toHaveBeenCalled();
  });

  test('refreshes through the Cognito token endpoint when fewer than five minutes remain', async () => {
    storeTokens({ expiresInMs: REFRESH_MARGIN_MS - 1000 });
    fetch.mockResolvedValueOnce(tokenResponse());

    await expect(getValidIdToken()).resolves.toBe('id-2');

    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('https://auth.example.com/oauth2/token');
    expect(init.method).toBe('POST');
    const body = new URLSearchParams(init.body);
    expect(body.get('grant_type')).toBe('refresh_token');
    expect(body.get('client_id')).toBe('client-1');
    expect(body.get('refresh_token')).toBe('refresh-1');
    expect(localStorage.getItem('id_token')).toBe('id-2');
    expect(localStorage.getItem('access_token')).toBe('access-2');
    // A refresh grant returns no new refresh token: the one in use is kept.
    expect(localStorage.getItem('refresh_token')).toBe('refresh-1');
    expect(isTokenExpired()).toBe(false);
  });

  test('stores a rotated refresh token when Cognito returns one', async () => {
    storeTokens({ expiresInMs: 1000 });
    fetch.mockResolvedValueOnce(tokenResponse({ refresh_token: 'refresh-2' }));
    await getValidIdToken();
    expect(localStorage.getItem('refresh_token')).toBe('refresh-2');
  });

  test('forceRefresh renews a token that still looks valid', async () => {
    storeTokens({ expiresInMs: 3600 * 1000 });
    fetch.mockResolvedValueOnce(tokenResponse());
    await expect(getValidIdToken({ forceRefresh: true })).resolves.toBe('id-2');
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('clears the tokens and throws expired when Cognito rejects the refresh token', async () => {
    storeTokens({ expiresInMs: 1000 });
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'invalid_grant' }, { status: 400 }));

    await expect(getValidIdToken()).rejects.toMatchObject({ name: 'AuthError', code: 'expired' });
    expect(hasStoredSession()).toBe(false);
    expect(localStorage.getItem('refresh_token')).toBeNull();
  });

  test('treats a 200 answer without tokens as an expired session', async () => {
    storeTokens({ expiresInMs: 1000 });
    fetch.mockResolvedValueOnce(jsonResponse({}));
    await expect(getValidIdToken()).rejects.toMatchObject({ code: 'expired' });
    expect(hasStoredSession()).toBe(false);
  });

  test('keeps the session and the current token when the sign-in service is unreachable', async () => {
    storeTokens({ expiresInMs: REFRESH_MARGIN_MS - 1000 });
    fetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));

    await expect(getValidIdToken()).resolves.toBe('id-1');
    expect(hasStoredSession()).toBe(true);
  });

  test('keeps the session when Cognito answers with a server error', async () => {
    storeTokens({ expiresInMs: REFRESH_MARGIN_MS - 1000 });
    fetch.mockResolvedValueOnce(jsonResponse({}, { status: 503 }));
    await expect(getValidIdToken()).resolves.toBe('id-1');
    expect(hasStoredSession()).toBe(true);
  });

  test('reports unreachable, without clearing tokens, when the token has already expired', async () => {
    storeTokens({ expiresInMs: -1000 });
    fetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(getValidIdToken()).rejects.toMatchObject({ code: 'unreachable' });
    expect(hasStoredSession()).toBe(true);
  });

  test('throws expired when the token ran out and there is no refresh token', async () => {
    storeTokens({ refreshToken: null, expiresInMs: -1000 });
    await expect(getValidIdToken()).rejects.toBeInstanceOf(AuthError);
    expect(hasStoredSession()).toBe(false);
  });

  test('uses a token without a refresh token until it runs out', async () => {
    storeTokens({ refreshToken: null, expiresInMs: 60 * 1000 });
    await expect(getValidIdToken()).resolves.toBe('id-1');
  });

  test('concurrent callers share one refresh request', async () => {
    storeTokens({ expiresInMs: 1000 });
    fetch.mockResolvedValue(tokenResponse());
    const results = await Promise.all([getValidIdToken(), getValidIdToken(), getValidIdToken()]);
    expect(results).toEqual(['id-2', 'id-2', 'id-2']);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});

describe('exchangeCode', () => {
  const startSignIn = () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
  };

  test('sends the PKCE verifier stored at sign-in and saves all three tokens', async () => {
    startSignIn();
    fetch.mockResolvedValueOnce(tokenResponse({ refresh_token: 'refresh-9' }));

    await expect(exchangeCode('code-1', 'state-abc')).resolves.toMatchObject({ id_token: 'id-2' });

    const body = new URLSearchParams(fetch.mock.calls[0][1].body);
    expect(body.get('grant_type')).toBe('authorization_code');
    expect(body.get('code')).toBe('code-1');
    expect(body.get('code_verifier')).toBe('verifier-123');
    expect(localStorage.getItem('refresh_token')).toBe('refresh-9');
    expect(sessionStorage.getItem('qs_pkce_verifier')).toBeNull();
    expect(sessionStorage.getItem('qs_oauth_state')).toBeNull();
  });

  test('returns null when Cognito refuses the code', async () => {
    startSignIn();
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'invalid_grant' }, { status: 400 }));
    await expect(exchangeCode('bad', 'state-abc')).resolves.toBeNull();
    expect(hasStoredSession()).toBe(false);
  });

  test.each([
    ['no sign-in was started in this tab', () => undefined, 'state-abc'],
    ['no verifier is stored', () => sessionStorage.setItem('qs_oauth_state', 'state-abc'), 'state-abc'],
    ['no state is stored', () => sessionStorage.setItem('qs_pkce_verifier', 'verifier-123'), 'state-abc'],
    ['the code came back without a state', startSignIn, null],
    ['the state is not the one that was sent', startSignIn, 'state-abd'],
    ['the state is longer than the one that was sent', startSignIn, 'state-abcd'],
  ])('does not redeem a code when %s, and forgets the stored attempt', async (_, prepare, returned) => {
    localStorage.clear();
    prepare();
    await expect(exchangeCode('code-1', returned)).resolves.toBeNull();
    expect(fetch).not.toHaveBeenCalled();
    expect(hasStoredSession()).toBe(false);
    expect(sessionStorage.getItem('qs_pkce_verifier')).toBeNull();
    expect(sessionStorage.getItem('qs_oauth_state')).toBeNull();
  });
});

describe('login', () => {
  const realLocation = window.location;
  let assigned;

  beforeEach(() => {
    assigned = '';
    delete window.location;
    window.location = {
      origin: 'https://console.example.com',
      hash: '',
      set href(value) {
        assigned = value;
      },
      get href() {
        return assigned;
      },
    };
  });

  afterEach(() => {
    window.location = realLocation;
  });

  test('sends a random state and the PKCE challenge, and keeps the verifier and the state for the return', async () => {
    await login();

    const url = new URL(assigned);
    expect(url.origin + url.pathname).toBe('https://auth.example.com/login');
    const state = url.searchParams.get('state');
    expect(state).toMatch(/^[A-Za-z0-9_-]{16,}$/);
    expect(url.searchParams.get('code_challenge_method')).toBe('S256');
    expect(url.searchParams.get('code_challenge')).toMatch(/^[A-Za-z0-9_-]{40,}$/);
    expect(url.searchParams.get('redirect_uri')).toBe('https://console.example.com/');
    expect(sessionStorage.getItem('qs_oauth_state')).toBe(state);
    expect(sessionStorage.getItem('qs_pkce_verifier')).toMatch(/^[A-Za-z0-9_-]{40,}$/);

    await login();
    expect(new URL(assigned).searchParams.get('state')).not.toBe(state);
  });

  test('keeps the page the visitor is on, when it is a console route, to return to it', async () => {
    window.location.hash = '#/workloads/checkout-0a9f';
    await login();
    expect(takeReturnHash()).toBe('#/workloads/checkout-0a9f');
    expect(takeReturnHash()).toBe('');
  });

  test.each(['', '#/nowhere', '#/workloads/../x', `#/workloads/${'a'.repeat(200)}-0a9f`, '#access_token=x'])('does not keep %p', async (hash) => {
    sessionStorage.setItem('qs_return_hash', '#/accounts');
    window.location.hash = hash;
    await login();
    expect(takeReturnHash()).toBe('');
  });

  test('refuses to start without Cognito settings', async () => {
    const { CONFIG } = require('../config');
    const saved = CONFIG.cognito;
    CONFIG.cognito = { domain: '', clientId: '' };
    await expect(login()).rejects.toThrow('Cognito is not configured');
    CONFIG.cognito = saved;
  });

  test('discardLoginAttempt forgets the verifier, the state and the page', async () => {
    window.location.hash = '#/accounts';
    await login();
    discardLoginAttempt();
    expect(sessionStorage.getItem('qs_pkce_verifier')).toBeNull();
    expect(sessionStorage.getItem('qs_oauth_state')).toBeNull();
    expect(takeReturnHash()).toBe('');
  });
});

describe('identity', () => {
  test('normalizeGroups accepts an array, a bracketed string and a comma list', () => {
    expect(normalizeGroups(['a', 'b'])).toEqual(['a', 'b']);
    expect(normalizeGroups('[quota-approvers quota-viewers]')).toEqual(['quota-approvers', 'quota-viewers']);
    expect(normalizeGroups('a,b')).toEqual(['a', 'b']);
    expect(normalizeGroups(undefined)).toEqual([]);
  });

  test('getIdentity reads sub, email and groups from the ID token', () => {
    storeTokens({ idToken: fakeJwt({ sub: 'u-1', email: 'ana@example.com', 'cognito:groups': ['quota-approvers'] }) });
    const identity = getIdentity();
    expect(identity).toEqual({ sub: 'u-1', email: 'ana@example.com', groups: ['quota-approvers'] });
    expect(isApprover(identity)).toBe(true);
  });

  test('getIdentity is null for a missing or unreadable token, and viewers are not approvers', () => {
    expect(getIdentity()).toBeNull();
    storeTokens({ idToken: 'not-a-jwt' });
    expect(getIdentity()).toBeNull();
    storeTokens({ idToken: fakeJwt({ sub: 'u-2', 'cognito:username': 'bo' }) });
    expect(isApprover(getIdentity())).toBe(false);
    expect(getIdentity().email).toBe('bo');
  });
});

describe('session expiry signal', () => {
  test('clears the tokens and notifies listeners until they unsubscribe', () => {
    storeTokens();
    const listener = jest.fn();
    const off = onSessionExpired(listener);
    signalSessionExpired();
    expect(listener).toHaveBeenCalledTimes(1);
    expect(hasStoredSession()).toBe(false);
    off();
    signalSessionExpired();
    expect(listener).toHaveBeenCalledTimes(1);
    clearTokens();
  });
});
