// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The chat session id. It is stable for the browser tab (sessionStorage), sent with every question and used to delete the
// server-side conversation. The signed-in user's sub is stored beside it so that a different person signing in on the
// same tab never inherits the previous person's chat or session.
import { ApiError, apiDelete, describeFailure } from './api';
import { newId } from './ids';

export const SESSION_ID_KEY = 'qs_session_id';
const SESSION_OWNER_KEY = 'qs_session_owner';

// Used only when sessionStorage is unavailable (for example blocked by the browser): the id then lasts for the page load.
let memoryId = null;

export function rotateSessionId() {
  memoryId = newId();
  try {
    sessionStorage.setItem(SESSION_ID_KEY, memoryId);
  } catch {
    /* storage unavailable: the id stays in memory */
  }
  return memoryId;
}

export function getSessionId() {
  try {
    const stored = sessionStorage.getItem(SESSION_ID_KEY);
    if (stored) return stored;
  } catch {
    if (memoryId) return memoryId;
  }
  return rotateSessionId();
}

export function clearSessionId() {
  memoryId = null;
  try {
    sessionStorage.removeItem(SESSION_ID_KEY);
    sessionStorage.removeItem(SESSION_OWNER_KEY);
  } catch {
    /* storage unavailable: nothing to clear */
  }
}

// Records who owns the tab's chat. Returns true when it belonged to someone else, in which case the caller must drop it.
export function adoptSessionOwner(sub) {
  try {
    const previous = sessionStorage.getItem(SESSION_OWNER_KEY);
    if (previous !== sub) sessionStorage.setItem(SESSION_OWNER_KEY, sub);
    return previous !== sub;
  } catch {
    return false;
  }
}

// Deletes the server-side conversation. A session the server does not know (404) counts as deleted.
export async function deleteServerSession(sessionId, { signal } = {}) {
  const { status, data, correlationId } = await apiDelete(`/session/${encodeURIComponent(sessionId)}`, { signal });
  if ((status >= 200 && status < 300) || status === 404) return;
  throw new ApiError(describeFailure(status, data, correlationId), status, correlationId);
}
