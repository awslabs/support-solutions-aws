// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Chat history persistence. The history lives in sessionStorage so it survives a page reload
// or a visit to another page, and goes away when the browser tab is closed.
export const HISTORY_KEY = 'chat_history';
export const MAX_MESSAGES = 100;

const isMessage = (m) => Boolean(m) && (m.role === 'user' || m.role === 'agent') && typeof m.text === 'string';

const isCount = (n) => typeof n === 'number' && Number.isInteger(n) && n >= 0;

// Keeps exactly the persisted shape: { role, text, correlation_id?, cost_usd?, price_not_set?, selection?, code? }.
// `code` marks a failure that the page can offer a remedy for (account_not_found: the selection names accounts that cannot be used).
// `price_not_set` replaces the cost line when the model has no price; `selection` is the { matched, used } of an answer that
// used fewer accounts than the selection matched.
function normalize(m) {
  const message = { role: m.role, text: m.text };
  if (typeof m.correlation_id === 'string' && m.correlation_id) message.correlation_id = m.correlation_id;
  if (m.price_not_set === true) message.price_not_set = true;
  else if (typeof m.cost_usd === 'number' && Number.isFinite(m.cost_usd) && m.cost_usd >= 0) message.cost_usd = m.cost_usd;
  if (m.code === 'account_not_found') message.code = m.code;
  if (m.selection && isCount(m.selection.matched) && isCount(m.selection.used)) {
    message.selection = { matched: m.selection.matched, used: m.selection.used };
  }
  return message;
}

export function loadHistory() {
  try {
    const parsed = JSON.parse(sessionStorage.getItem(HISTORY_KEY) || '[]');
    return Array.isArray(parsed) ? parsed.filter(isMessage).map(normalize).slice(-MAX_MESSAGES) : [];
  } catch {
    return [];
  }
}

export function clearHistory() {
  try {
    sessionStorage.removeItem(HISTORY_KEY);
  } catch {
    /* storage unavailable: nothing to clear */
  }
}

export function saveHistory(messages) {
  if (!messages.length) {
    clearHistory();
    return;
  }
  try {
    sessionStorage.setItem(HISTORY_KEY, JSON.stringify(messages.slice(-MAX_MESSAGES)));
  } catch {
    /* storage unavailable or full: the conversation keeps working in memory */
  }
}
