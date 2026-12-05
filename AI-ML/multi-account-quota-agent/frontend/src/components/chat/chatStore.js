// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Chat state lives outside React so that a request that is still running when the user opens another
// page is not lost: the reply is written to the store (and to sessionStorage) and is there when the
// Chat page is opened again.
import { useSyncExternalStore } from 'react';
import { ApiError, apiPost, describeFailure, friendlyNetworkMessage } from '../../lib/api';
import { asText } from '../../lib/format';
import { clearSessionId, deleteServerSession, getSessionId, rotateSessionId } from '../../lib/session';
import { SELECTION_REFUSED_CODE, isSelectionRefusal, selectionRefusedMessage } from '../../lib/accounts';
import { expandSlashCommand } from './commands';
import { MAX_MESSAGES, loadHistory, saveHistory } from './storage';

// When a request fails, the UI adds an agent message that starts with this prefix and has no correlation_id.
// A reply that carries a correlation_id is never treated as a failure, whatever its text says.
const FAILURE_PREFIX = '**Error:** ';
export const isFailureMessage = (m) => m.role === 'agent' && !m.correlation_id && m.text.startsWith(FAILURE_PREFIX);
export const failureDetail = (m) => m.text.slice(FAILURE_PREFIX.length);

let snapshot = { messages: loadHistory(), loading: false };
const listeners = new Set();

function publish(patch) {
  snapshot = { ...snapshot, ...patch };
  if (patch.messages) saveHistory(snapshot.messages);
  listeners.forEach((listener) => listener());
}

const append = (messages, message) => [...messages, message].slice(-MAX_MESSAGES);

function subscribe(listener) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

const getSnapshot = () => snapshot;

// { messages, loading }. Re-renders the caller whenever either changes.
export function useChatState() {
  return useSyncExternalStore(subscribe, getSnapshot);
}

const isCount = (n) => typeof n === 'number' && Number.isInteger(n) && n >= 0;

// The agent reply is `response`. The estimated cost comes from usage.cost_usd_estimate (a list-price estimate); a model
// without a price answers cost_basis "price_not_set" and a null estimate, and the reply says so instead of showing a cost.
// The `selection` block is present only when the selection matched more accounts than one answer may use (matched > used).
function replyFrom(data, correlationId) {
  let text = asText(data.response);
  if (!text && data.response && typeof data.response === 'object') {
    text = `\`\`\`json\n${JSON.stringify(data.response, null, 2)}\n\`\`\``;
  }
  const reply = { role: 'agent', text: text || 'No response' };
  if (correlationId) reply.correlation_id = correlationId;
  const usage = data.usage && typeof data.usage === 'object' ? data.usage : {};
  if (usage.cost_basis === 'price_not_set') {
    reply.price_not_set = true;
  } else if (typeof usage.cost_usd_estimate === 'number' && Number.isFinite(usage.cost_usd_estimate) && usage.cost_usd_estimate >= 0) {
    reply.cost_usd = usage.cost_usd_estimate;
  }
  const selection = data.selection;
  if (selection && isCount(selection.matched) && isCount(selection.used) && selection.matched > selection.used) {
    reply.selection = { matched: selection.matched, used: selection.used };
  }
  return reply;
}

async function run(message, notify, accounts, workloadId) {
  try {
    const body = { message, session_id: getSessionId() };
    // A workload decides the accounts: the request names the workload and no accounts.
    if (workloadId) body.workload_id = workloadId;
    else if (accounts && accounts.length > 0) body.accounts = accounts;
    const { status, data, correlationId } = await apiPost('/query', body);
    // A selection that names an organization or unit with no usable account is refused with 404: say what that means.
    if (!workloadId && isSelectionRefusal(status, data)) throw new ApiError(selectionRefusedMessage(correlationId), status, correlationId, SELECTION_REFUSED_CODE);
    if (status >= 400) throw new ApiError(describeFailure(status, data, correlationId), status, correlationId);
    publish({ messages: append(snapshot.messages, replyFrom(data, correlationId)), loading: false });
    // Nobody is looking at the Chat page: tell the user the reply is ready.
    if (listeners.size === 0) notify?.({ type: 'info', content: 'A chat response is ready.' });
  } catch (err) {
    const detail = friendlyNetworkMessage(err);
    const failure = { role: 'agent', text: FAILURE_PREFIX + detail };
    // The page offers to reset the selection for this failure.
    if (err instanceof ApiError && err.code === SELECTION_REFUSED_CODE) failure.code = SELECTION_REFUSED_CODE;
    publish({ messages: append(snapshot.messages, failure), loading: false });
    notify?.({ type: 'error', content: detail });
  }
}

// Sends one message. `accounts` is the list of account selectors the user chose (empty means every accessible account).
// `workloadId`, when given, scopes the question to that workload: it is sent as `workload_id` and `accounts` is left out.
// Returns false when nothing was sent (empty text, or a request is already running).
export function sendMessage(text, notify, accounts = [], workloadId = '') {
  const typed = String(text || '').trim();
  if (!typed || snapshot.loading) return false;
  const message = expandSlashCommand(typed);
  publish({ messages: append(snapshot.messages, { role: 'user', text: message }), loading: true });
  run(message, notify, accounts, workloadId);
  return true;
}

// Replaces a failed attempt (the user message plus the error) with a fresh request for the same message.
export function retryLast(notify, accounts = [], workloadId = '') {
  const { messages, loading } = snapshot;
  const last = messages[messages.length - 1];
  const previous = messages[messages.length - 2];
  if (loading || !last || !previous || !isFailureMessage(last) || previous.role !== 'user') return false;
  publish({ messages: messages.slice(0, -2) });
  return sendMessage(previous.text, notify, accounts, workloadId);
}

// Starts a new conversation: deletes the server-side session, clears the messages and rotates the session id.
// The local conversation is cleared even when the server cannot be reached, so the user always gets a clean chat;
// the returned message then says that the stored copy is still there until it expires. Resolves to null on success.
// Ignored while a request is running.
export async function clearChat() {
  if (snapshot.loading) return null;
  const sessionId = getSessionId();
  let problem = null;
  try {
    await deleteServerSession(sessionId);
  } catch (err) {
    problem = friendlyNetworkMessage(err);
  }
  rotateSessionId();
  publish({ messages: [] });
  return problem;
}

// Drops the conversation without telling the server: used at sign-out and when another person signs in on this tab.
export function resetChat() {
  clearSessionId();
  publish({ messages: [], loading: false });
}
