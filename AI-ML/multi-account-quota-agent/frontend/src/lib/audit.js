// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Audit events from GET /audit/events: turning the API answer into rows and describing each event in a few short lines.
// Everything here is a pure function, so it can be tested without React. The record the API returns is already redacted
// (prompts and answers are hashes and lengths, tool arguments are hashes), and it is kept untouched in `record` for the JSON view.
import { accountLabelById, isHubAddress } from './accounts';
import { asText, cleanText, formatDateTime, formatNumber, humanize, isNumber, plural, severityLabel, shortId } from './format';

// The server accepts 8 to 64 letters, digits or hyphens as a correlation id; anything else is answered with HTTP 400.
const CORRELATION_ID = /^[A-Za-z0-9-]{8,64}$/;
export const isCorrelationId = (value) => typeof value === 'string' && CORRELATION_ID.test(value);

const isRecord = (value) => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
const stringList = (value) => (Array.isArray(value) ? value.filter((item) => typeof item === 'string' && item) : []);

// ---------------------------------------------------------------------------
// Time
// ---------------------------------------------------------------------------
// The audit writer stamps events with microseconds ("2026-10-09T08:15:30.123456Z"). Three fractional digits parse everywhere.
export function parseTimestamp(value) {
  if (typeof value !== 'string' || !value) return null;
  const date = new Date(value.replace(/(\.\d{3})\d+(Z|[+-]\d{2}:?\d{2})$/, '$1$2'));
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatLocalTime(value) {
  const date = parseTimestamp(value);
  return date ? formatDateTime(date.toISOString()) : '-';
}

// "2026-10-09 08:15:30 UTC", or an empty string when the stamp cannot be read.
export function formatUtcTime(value) {
  const date = parseTimestamp(value);
  return date ? `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC` : '';
}

export function formatDurationMs(value) {
  if (!isNumber(value) || value < 0) return '';
  return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
}

// ---------------------------------------------------------------------------
// Rows
// ---------------------------------------------------------------------------
// The API answers { queried_correlation_id, events: [...] }, oldest first; a bare array is accepted too.
export function normalizeAuditEvents(data) {
  const raw = data && Array.isArray(data.events) ? data.events : Array.isArray(data) ? data : [];
  return raw
    .filter(isRecord)
    .map((record, index) => ({
      key: asText(record.event_id) || `${asText(record.ts)}-${index}`,
      ts: asText(record.ts),
      action: asText(record.action),
      outcome: asText(record.outcome),
      email: asText(record.actor_email),
      username: asText(record.actor_username),
      sub: asText(record.actor_sub),
      groups: stringList(record.actor_groups),
      sourceIp: asText(record.source_ip),
      record,
    }))
    .sort((a, b) => (a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : 0));
}

// The name to show for whoever acted: the e-mail, else the user name, else the Cognito sub or the system actor.
export const actorName = (event) => event.email || event.username || event.sub || 'Unknown';

// Outcome -> StatusIndicator type. A refusal or a rate limit is a decision of the system, not a failure of it.
const OUTCOME_TYPE = { success: 'success', error: 'error', denied: 'error', refused: 'warning', rate_limited: 'warning' };
export const outcomeType = (outcome) => OUTCOME_TYPE[outcome] || 'info';
export const outcomeLabel = (outcome) => (outcome ? humanize(outcome) : 'Unknown');

// ---------------------------------------------------------------------------
// The "what" summary
// ---------------------------------------------------------------------------
const MAX_TOOLS_SHOWN = 6;

// A 12-digit account id is never shown whole in the summary: it is cut to its last four digits, like the account picker does.
// (An account without an alias is labelled with its id, so the label is masked as well.)
export const maskAccountIds = (text) => String(text).replace(/\b\d{12}\b/g, (id) => `…${id.slice(-4)}`);

function accountText(accountId, alias, accounts) {
  if (isHubAddress(accountId)) return alias || accountLabelById(accounts, accountId);
  const known = accountLabelById(accounts, accountId);
  if (!alias || known.includes(alias)) return known;
  return `${alias} (…${String(accountId).slice(-4)})`;
}

function tokenText(model) {
  const counts = [
    ['input_tokens', 'in', true],
    ['output_tokens', 'out', true],
    ['cache_read_tokens', 'cache read', false],
    ['cache_write_tokens', 'cache write', false],
  ]
    .filter(([key, , always]) => isNumber(model[key]) && (always || model[key] > 0))
    .map(([key, label]) => `${formatNumber(model[key])} ${label}`);
  return counts.length > 0 ? `${counts.join(', ')} tokens` : '';
}

function toolText(tool) {
  const name = asText(tool && tool.name) || 'unnamed tool';
  const status = asText(tool && tool.status);
  const duration = formatDurationMs(tool && tool.duration_ms);
  const notes = [status && status !== 'success' ? status : '', duration].filter(Boolean);
  return notes.length > 0 ? `${name} (${notes.join(', ')})` : name;
}

function chatLines(record) {
  const lines = [];
  const model = isRecord(record.model) ? record.model : null;
  if (model) {
    const modelId = asText(model.model_id);
    const tokens = tokenText(model);
    const first = [modelId ? `Model ${modelId}` : 'Model', tokens].filter(Boolean).join(': ');
    lines.push(first);
  }
  const tools = Array.isArray(record.tools) ? record.tools : [];
  if (tools.length > 0) {
    const shown = tools.slice(0, MAX_TOOLS_SHOWN).map(toolText);
    const more = tools.length - shown.length;
    lines.push(`Tools: ${shown.join(', ')}${more > 0 ? ` and ${more} more` : ''}`);
  }
  const took = formatDurationMs(record.latency_ms);
  if (took) lines.push(`Took ${took}`);
  return lines;
}

function pipelineLines(record) {
  const details = isRecord(record.details) ? record.details : {};
  const resource = isRecord(record.resource) ? record.resource : {};
  const id = asText(details.pipeline_id) || asText(resource.pipeline_id);
  const label = id ? `Pipeline ${shortId(id)}` : 'Pipeline run';
  const step = asText(details.step);
  const status = asText(details.status);
  if (step) return [`${label}, step ${step}${status ? `: ${humanize(status).toLowerCase()}` : ''}`];
  if (record.action === 'pipeline.started') return [`${label} started`];
  const parts = [status ? humanize(status).toLowerCase() : ''];
  if (asText(details.severity)) parts.push(`severity ${severityLabel(details.severity)}`);
  if (isNumber(details.quotas_found)) parts.push(`${formatNumber(details.quotas_found)} ${plural(details.quotas_found, 'quota')} found`);
  return [`${label}: ${parts.filter(Boolean).join(', ') || 'finished'}`];
}

function accountLines(record, accounts) {
  const resource = isRecord(record.resource) ? record.resource : {};
  const details = isRecord(record.details) ? record.details : {};
  const id = asText(resource.account_id);
  if (!id) return [];
  const text = accountText(id, asText(details.alias), accounts);
  if (record.action === 'account.assume_role') {
    const region = asText(resource.region);
    return [`Assumed the read-only role in ${text}${region ? `, ${region}` : ''}`];
  }
  return [/^(Account|This account)/.test(text) ? text : `Account ${text}`];
}

// Other events say the little they have in `details`: the route that was refused, the limit that was reached, how many records were read.
function otherLines(record) {
  const details = isRecord(record.details) ? record.details : {};
  switch (record.action) {
    case 'auth.denied':
      return [asText(details.attempted) ? `Tried ${details.attempted}` : asText(details.reason) ? humanize(details.reason) : ''];
    case 'limits.rate_limited':
      return [
        isNumber(details.used) && isNumber(details.limit)
          ? `Daily ${asText(details.kind) || 'usage'} limit reached (${formatNumber(details.used)} of ${formatNumber(details.limit)})`
          : 'Daily limit reached',
      ];
    case 'audit.read':
      return [
        isNumber(details.returned)
          ? `Read ${formatNumber(details.returned)} ${plural(details.returned, 'record')} of trace ${shortId(details.queried_correlation_id)}`
          : '',
      ];
    case 'chat.session_cleared':
      return ['Conversation deleted on the server'];
    case 'fleet.scan_requested':
      return [asText(details.mode) ? `Fleet scan started (${details.mode})` : 'Fleet scan started'];
    default:
      return [];
  }
}

/**
 * A few short lines saying what an event was about.
 * @param {object} event One entry of normalizeAuditEvents.
 * @param {object[]} [accounts] The account registry, for aliases.
 * @returns {string[]}
 */
export function describeAuditEvent(event, accounts = []) {
  const { record } = event;
  const action = event.action;
  let lines;
  if (action.startsWith('chat.query')) lines = chatLines(record);
  else if (action.startsWith('pipeline.')) lines = pipelineLines(record);
  else if (action.startsWith('account')) lines = accountLines(record, accounts);
  else lines = otherLines(record);

  // Any other event that names an account says which one, masked.
  if (!action.startsWith('account') && isRecord(record.resource) && asText(record.resource.account_id) && !isHubAddress(record.resource.account_id)) {
    lines = [...lines, ...accountLines({ ...record, action: '' }, accounts)];
  }
  const error = cleanText(asText(record.error));
  if (error) lines = [...lines, `Error: ${error}`];
  return lines.filter(Boolean).map(maskAccountIds);
}

export function recordJson(event) {
  return JSON.stringify(event.record, null, 2);
}
