// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Cognito hosted-UI authorization-code flow with PKCE. Tokens live in localStorage; the ID token is sent as the
// Authorization header and is renewed silently with the refresh token.
import { CONFIG } from './config';
import { randomBytes } from './ids';
import { routeFromHref } from './routes';

const ID_TOKEN = 'id_token';
const ACCESS_TOKEN = 'access_token';
const REFRESH_TOKEN = 'refresh_token';
const TOKEN_EXPIRY = 'token_expiry';
const PKCE_VERIFIER = 'qs_pkce_verifier';
// The random value sent as `state` and read back with the code, and the page the visitor was on when sign-in started.
const OAUTH_STATE = 'qs_oauth_state';
const RETURN_HASH = 'qs_return_hash';

// A token with less time left than this is renewed before it is used.
export const REFRESH_MARGIN_MS = 5 * 60 * 1000;

// code 'expired': the sign-in can no longer be renewed and the user has to sign in again; the tokens are already cleared.
// code 'unreachable': the sign-in service could not be reached or answered with a server error; the tokens are kept.
export class AuthError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'AuthError';
    this.code = code;
  }
}

export function clearTokens() {
  [ID_TOKEN, ACCESS_TOKEN, REFRESH_TOKEN, TOKEN_EXPIRY].forEach((key) => localStorage.removeItem(key));
}

export function setTokens({ idToken, accessToken, refreshToken, expiresIn }) {
  localStorage.setItem(ID_TOKEN, idToken);
  localStorage.setItem(ACCESS_TOKEN, accessToken);
  // A refresh-token grant does not return a new refresh token: keep the one in use.
  if (refreshToken) localStorage.setItem(REFRESH_TOKEN, refreshToken);
  localStorage.setItem(TOKEN_EXPIRY, String(Date.now() + expiresIn * 1000));
}

export function hasStoredSession() {
  return Boolean(localStorage.getItem(ID_TOKEN) || localStorage.getItem(REFRESH_TOKEN));
}

// Milliseconds until the stored ID token expires. Zero when there is no token or its expiry is unreadable.
export function msUntilExpiry() {
  const expiry = parseInt(localStorage.getItem(TOKEN_EXPIRY) || '', 10);
  if (!localStorage.getItem(ID_TOKEN) || !Number.isFinite(expiry)) return 0;
  return Math.max(0, expiry - Date.now());
}

export const isTokenExpired = () => msUntilExpiry() === 0;

export function parseJwt(token) {
  try {
    return JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
  } catch {
    return {};
  }
}

// The Cognito group whose members may register accounts, scan the fleet and request quota increases.
export const APPROVER_GROUP = 'quota-approvers';

// The ID token carries the groups as an array; a string ("a,b" or "[a b]") is accepted too.
export function normalizeGroups(claim) {
  if (Array.isArray(claim)) return claim.map(String).filter(Boolean);
  if (typeof claim !== 'string') return [];
  return claim
    .replace(/^\[|\]$/g, '')
    .split(/[\s,]+/)
    .filter(Boolean);
}

// Who is signed in, read from the stored ID token. Null when there is no readable token.
export function getIdentity() {
  const token = localStorage.getItem(ID_TOKEN);
  const claims = token ? parseJwt(token) : null;
  if (!claims || typeof claims.sub !== 'string' || !claims.sub) return null;
  return {
    sub: claims.sub,
    email: claims.email || claims['cognito:username'] || 'User',
    groups: normalizeGroups(claims['cognito:groups']),
  };
}

export const isApprover = (identity) => Boolean(identity && identity.groups.includes(APPROVER_GROUP));

export function redirectUri() {
  return window.location.origin + '/';
}

const base64Url = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

async function pkceChallenge(verifier) {
  const digest = await window.crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

// Forgets a sign-in that was started in this tab (it finished, failed or was abandoned).
export function discardLoginAttempt() {
  [PKCE_VERIFIER, OAUTH_STATE, RETURN_HASH].forEach((key) => sessionStorage.removeItem(key));
}

export async function login() {
  const { domain, clientId } = CONFIG.cognito;
  if (!domain || !clientId) throw new Error('Cognito is not configured in /config.json');
  const verifier = base64Url(randomBytes(32));
  const state = base64Url(randomBytes(16));
  sessionStorage.setItem(PKCE_VERIFIER, verifier);
  sessionStorage.setItem(OAUTH_STATE, state);
  // Cognito sends the visitor back to the root of the site, so the page they came for (a shared link to a workload, the page
  // an expired session was on) is kept here and restored after sign-in. Only a hash that the console itself would write is kept.
  const hash = window.location.hash;
  if (routeFromHref(hash) && hash.length <= 120) sessionStorage.setItem(RETURN_HASH, hash);
  else sessionStorage.removeItem(RETURN_HASH);
  const query = new URLSearchParams({
    client_id: clientId,
    response_type: 'code',
    scope: 'openid profile email',
    redirect_uri: redirectUri(),
    state,
    code_challenge: await pkceChallenge(verifier),
    code_challenge_method: 'S256',
  });
  window.location.href = `${domain}/login?${query}`;
}

// The page the visitor was on when sign-in started, once, or '' when there is none. Read after a sign-in that completed.
export function takeReturnHash() {
  const hash = sessionStorage.getItem(RETURN_HASH) || '';
  sessionStorage.removeItem(RETURN_HASH);
  return routeFromHref(hash) && hash.length <= 120 ? hash : '';
}

// Ends the Cognito session too. The caller clears the chat and session ids it owns before calling this.
export function logout() {
  clearTokens();
  discardLoginAttempt();
  const { domain, clientId } = CONFIG.cognito;
  if (!domain || !clientId) {
    window.location.href = '/';
    return;
  }
  window.location.href = `${domain}/logout?client_id=${clientId}&logout_uri=${encodeURIComponent(redirectUri())}`;
}

function tokenRequest(params) {
  const { domain, clientId } = CONFIG.cognito;
  return fetch(`${domain}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ client_id: clientId, ...params }).toString(),
  });
}

// Compares two strings without stopping at the first difference.
function sameText(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}

// Resolves the token response, or null when the code is not the answer to a sign-in started in this tab or Cognito refused it.
// A code is redeemed only with the PKCE verifier and the `state` that login() stored in this tab and the `state` that came back
// with it. Without that check anyone could send a visitor a link with a code from the attacker's own sign-in (login CSRF) and the
// console would sign the visitor in as the attacker, because Cognito asks for a verifier only when the authorization request
// carried a challenge.
export async function exchangeCode(code, state) {
  const verifier = sessionStorage.getItem(PKCE_VERIFIER);
  const expected = sessionStorage.getItem(OAUTH_STATE);
  sessionStorage.removeItem(PKCE_VERIFIER);
  sessionStorage.removeItem(OAUTH_STATE);
  if (!code || !verifier || !expected || !sameText(state, expected)) return null;
  const res = await tokenRequest({ grant_type: 'authorization_code', code, redirect_uri: redirectUri(), code_verifier: verifier });
  if (!res.ok) return null;
  const data = await res.json();
  setTokens({ idToken: data.id_token, accessToken: data.access_token, refreshToken: data.refresh_token, expiresIn: data.expires_in });
  return data;
}

// Exchanges the refresh token for new ID and access tokens.
async function refreshTokens(refreshToken) {
  const { domain, clientId } = CONFIG.cognito;
  if (!domain || !clientId) {
    clearTokens();
    throw new AuthError('expired', 'Cognito is not configured, so the sign-in cannot be renewed.');
  }
  let res;
  try {
    res = await tokenRequest({ grant_type: 'refresh_token', refresh_token: refreshToken });
  } catch {
    throw new AuthError('unreachable', 'The sign-in service could not be reached.');
  }
  // A 4xx answer means the refresh token is expired, revoked or malformed. Anything else may pass on its own.
  if (res.status >= 500 || res.status === 429) throw new AuthError('unreachable', `The sign-in service answered HTTP ${res.status}.`);
  let data = null;
  if (res.ok) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  }
  if (!data || !data.id_token || !data.access_token) {
    clearTokens();
    throw new AuthError('expired', 'The sign-in could not be renewed.');
  }
  setTokens({ idToken: data.id_token, accessToken: data.access_token, refreshToken: data.refresh_token, expiresIn: data.expires_in });
  return data.id_token;
}

// Concurrent callers share one refresh request: the refresh token is reusable, but there is no reason to spend it twice.
let refreshInFlight = null;

function renew(refreshToken) {
  if (!refreshInFlight) {
    refreshInFlight = refreshTokens(refreshToken).finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

// Returns an ID token that is valid for at least the next five minutes, renewing it first when needed.
// forceRefresh renews even a token that looks valid, for the case where the server has rejected it.
// Throws AuthError.
export async function getValidIdToken({ forceRefresh = false } = {}) {
  const idToken = localStorage.getItem(ID_TOKEN);
  const remaining = msUntilExpiry();
  if (idToken && !forceRefresh && remaining > REFRESH_MARGIN_MS) return idToken;

  const refreshToken = localStorage.getItem(REFRESH_TOKEN);
  if (!refreshToken) {
    // Nothing to renew with: use the token until it runs out, unless the server has already refused it.
    if (idToken && !forceRefresh && remaining > 0) return idToken;
    clearTokens();
    throw new AuthError('expired', 'The sign-in has expired.');
  }
  try {
    return await renew(refreshToken);
  } catch (err) {
    // A transient failure must not sign the user out while the current token still works.
    if (err.code === 'unreachable' && idToken && !forceRefresh && remaining > 0) return idToken;
    throw err;
  }
}

// Sign-in state changes that did not come from the user: the API layer reports an unrecoverable session here and the
// app swaps to the sign-in page.
const expiryListeners = new Set();

export function onSessionExpired(listener) {
  expiryListeners.add(listener);
  return () => {
    expiryListeners.delete(listener);
  };
}

export function signalSessionExpired() {
  clearTokens();
  expiryListeners.forEach((listener) => listener());
}
