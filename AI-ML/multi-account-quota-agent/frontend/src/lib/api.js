// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Thin wrapper over fetch for the Multi-Account Quota Agent REST API. It attaches the ID token (renewed silently when it is about to
// expire), sends an X-Correlation-Id with every call and turns every failure into an ApiError with a readable message.
import { CONFIG } from './config';
import { AuthError, getValidIdToken, isTokenExpired, signalSessionExpired } from './auth';
import { formatDateTime } from './format';
import { newId } from './ids';

export class ApiError extends Error {
  constructor(message, status = 0, correlationId = '', code = '') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.correlationId = correlationId;
    this.code = code;
  }
}

const SESSION_EXPIRED_MESSAGE = 'Your session expired. Sign in again.';

const reference = (correlationId) => (correlationId ? ` Reference: ${correlationId}.` : '');

// The server's correlation id: the response body when it has one, otherwise the header (readable only when the API
// exposes it to the browser).
export function serverCorrelationId(res, data) {
  if (data && typeof data.correlation_id === 'string' && data.correlation_id) return data.correlation_id;
  const header = res && res.headers && typeof res.headers.get === 'function' ? res.headers.get('X-Correlation-Id') : '';
  return header || '';
}

// A readable message for an HTTP failure. Error bodies are { error, message, correlation_id }; a 429 carries the daily limit.
export function describeFailure(status, data, correlationId = '') {
  const body = data && typeof data === 'object' ? data : {};
  let text;
  if (body.error === 'daily_limit') {
    const resets = body.resets_at ? ` It resets at ${formatDateTime(body.resets_at)}.` : '';
    const used = Number.isFinite(body.used) && Number.isFinite(body.limit) ? ` (${body.used} of ${body.limit})` : '';
    text = `You have reached your daily usage limit${used}.${resets}`;
  } else if (status === 504 && /timed out/i.test(String(body.message || ''))) {
    // The gateway's own answer ("Endpoint request timed out") to a call that ran past its 29-second limit.
    text = 'The request ran longer than the 29 seconds that API Gateway allows. Try fewer services or a narrower question.';
  } else {
    const detail = [body.message, body.error].find((value) => typeof value === 'string' && value.trim());
    text = detail ? detail.trim() : `The request failed with HTTP ${status}.`;
  }
  return `${/[.!?]$/.test(text) ? text : `${text}.`}${reference(correlationId)}`;
}

// A TypeError from fetch means no response reached the browser: no network, a VPN or proxy in the way, DNS, a blocked request,
// a request the web application firewall dropped, or a laptop that woke from sleep. A call that ran past the 29-second gateway
// limit is not this case: the gateway answers it with a 504 that carries CORS headers and a JSON body, which describeFailure words.
function networkError(correlationId) {
  return new ApiError(
    `The request did not complete. The browser did not get a response from the service. Check your network connection, VPN or proxy and sign-in, then try again.${reference(correlationId)}`,
    0,
    correlationId,
    'network'
  );
}

function expireSession() {
  signalSessionExpired();
  return new ApiError(SESSION_EXPIRED_MESSAGE, 401, '', 'session_expired');
}

async function idTokenFor(options) {
  try {
    return await getValidIdToken(options);
  } catch (err) {
    if (!(err instanceof AuthError)) throw err;
    if (err.code === 'expired') throw expireSession();
    throw new ApiError('The sign-in service could not be reached. Check your connection and try again.', 0, '', 'auth_unreachable');
  }
}

function send(method, path, idToken, correlationId, body, signal) {
  const headers = { Authorization: idToken, 'X-Correlation-Id': correlationId };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  return fetch(`${CONFIG.apiEndpoint}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
}

// Resolves { status, data, correlationId } for any response with a JSON body, and for 204 (data is null).
// Throws ApiError for a response without usable content, a network failure, or a session that cannot be renewed.
//
// The server rejecting the token (HTTP 401) is retried once with a freshly renewed token. A network TypeError is
// retried once as well when the token has expired by then: a 401 that the browser cannot read (one without CORS headers,
// for example) is reported as "Failed to fetch". A TypeError with a token that is still valid is not retried, because the
// request may already have reached the service and run.
export async function apiRequest(method, path, { body, signal } = {}) {
  const correlationId = newId();
  let idToken = await idTokenFor();
  let renewed = false;

  for (;;) {
    let res;
    try {
      res = await send(method, path, idToken, correlationId, body, signal);
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      if (renewed || !isTokenExpired()) throw networkError(correlationId);
      idToken = await idTokenFor({ forceRefresh: true });
      renewed = true;
      continue;
    }
    if (res.status === 401) {
      if (renewed) throw expireSession();
      idToken = await idTokenFor({ forceRefresh: true });
      renewed = true;
      continue;
    }
    let data = null;
    try {
      data = await res.json();
    } catch {
      /* empty or non-JSON body */
    }
    const id = serverCorrelationId(res, data) || correlationId;
    // 204 is the only success that has no body.
    if (data === null && res.status !== 204) {
      throw new ApiError(describeFailure(res.status, null, id), res.status, id);
    }
    return { status: res.status, data, correlationId: id };
  }
}

// Kept for the pages that post a body and read the JSON reply; error statuses are returned, not thrown.
export function apiPost(path, body, { signal } = {}) {
  return apiRequest('POST', path, { body, signal });
}

export function apiGet(path, { signal } = {}) {
  return apiRequest('GET', path, { signal });
}

export function apiPut(path, body, { signal } = {}) {
  return apiRequest('PUT', path, { body, signal });
}

export function apiDelete(path, { signal } = {}) {
  return apiRequest('DELETE', path, { signal });
}

export function friendlyNetworkMessage(err) {
  if (err && err.name === 'AbortError') return 'The request was cancelled.';
  if (err instanceof ApiError) return err.message;
  return 'The request did not complete. Check your connection and try again.';
}
