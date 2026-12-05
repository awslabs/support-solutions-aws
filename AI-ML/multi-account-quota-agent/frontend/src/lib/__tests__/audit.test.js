// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  actorName,
  describeAuditEvent,
  formatDurationMs,
  formatLocalTime,
  formatUtcTime,
  isCorrelationId,
  maskAccountIds,
  normalizeAuditEvents,
  outcomeLabel,
  outcomeType,
  parseTimestamp,
  recordJson,
} from '../audit';
import {
  ACCOUNT_EVENT,
  ACCOUNT_ID,
  CHAT_EVENT,
  CORRELATION_ID,
  DENIED_EVENT,
  EVENTS_RESPONSE,
  PIPELINE_EVENT,
  PIPELINE_ID,
  SYSTEM_EVENT,
} from '../../testing/auditFixtures';

const event = (record) => normalizeAuditEvents({ events: [record] })[0];
// Numbers read in the locale of the machine, so the expected text is built the same way.
const n = (value) => value.toLocaleString();

describe('isCorrelationId', () => {
  test('accepts what the server accepts: 8 to 64 letters, digits or hyphens', () => {
    expect(isCorrelationId(CORRELATION_ID)).toBe(true);
    expect(isCorrelationId('abcd1234')).toBe(true);
    expect(isCorrelationId('a'.repeat(64))).toBe(true);
    expect(isCorrelationId('a'.repeat(65))).toBe(false);
    expect(isCorrelationId('short')).toBe(false);
    expect(isCorrelationId('has space 1234')).toBe(false);
    expect(isCorrelationId('')).toBe(false);
    expect(isCorrelationId(undefined)).toBe(false);
    expect(isCorrelationId(12345678)).toBe(false);
  });
});

describe('time', () => {
  test('reads the microsecond stamps the audit writer produces', () => {
    expect(parseTimestamp('2026-10-09T08:15:30.123456Z').toISOString()).toBe('2026-10-09T08:15:30.123Z');
    expect(parseTimestamp('2026-10-09T08:15:30Z').toISOString()).toBe('2026-10-09T08:15:30.000Z');
    expect(parseTimestamp('not a time')).toBeNull();
    expect(parseTimestamp('')).toBeNull();
    expect(parseTimestamp(undefined)).toBeNull();
  });

  test('gives the UTC time for the tooltip and a local time for the cell', () => {
    expect(formatUtcTime('2026-10-09T08:15:30.123456Z')).toBe('2026-10-09 08:15:30 UTC');
    expect(formatUtcTime('garbage')).toBe('');
    expect(formatLocalTime('2026-10-09T08:15:30.123456Z')).toMatch(/2026/);
    expect(formatLocalTime('garbage')).toBe('-');
  });

  test('durations are milliseconds below a second and seconds above it', () => {
    expect(formatDurationMs(320)).toBe('320 ms');
    expect(formatDurationMs(1840)).toBe('1.8 s');
    expect(formatDurationMs(0)).toBe('0 ms');
    expect(formatDurationMs(-1)).toBe('');
    expect(formatDurationMs(undefined)).toBe('');
  });
});

describe('normalizeAuditEvents', () => {
  test('reads { events } and a bare array, keeps the record as returned and orders by time', () => {
    const rows = normalizeAuditEvents({ events: [PIPELINE_EVENT, CHAT_EVENT] });
    expect(rows.map((row) => row.action)).toEqual(['chat.query', 'pipeline.completed']);
    expect(rows[0]).toMatchObject({
      key: 'evt-chat',
      email: 'asha@example.com',
      groups: ['quota-approvers', 'platform'],
      sourceIp: '203.0.113.7',
      outcome: 'success',
    });
    expect(rows[0].record).toBe(CHAT_EVENT);
    expect(normalizeAuditEvents([CHAT_EVENT])).toHaveLength(1);
  });

  test('tolerates missing and malformed input', () => {
    expect(normalizeAuditEvents(null)).toEqual([]);
    expect(normalizeAuditEvents({})).toEqual([]);
    expect(normalizeAuditEvents({ events: 'nope' })).toEqual([]);
    expect(normalizeAuditEvents({ events: [null, 'x', 4, [], { action: 'chat.query' }] })).toHaveLength(1);
    const [bare] = normalizeAuditEvents({ events: [{ ts: '2026-10-09T08:00:00Z' }] });
    expect(bare).toMatchObject({ action: '', outcome: '', email: '', groups: [], sourceIp: '' });
    expect(bare.key).toContain('2026-10-09T08:00:00Z');
  });

  test('names the actor by e-mail, then user name, then sub or system actor', () => {
    expect(actorName(event(CHAT_EVENT))).toBe('asha@example.com');
    expect(actorName(event({ ...CHAT_EVENT, actor_email: '' }))).toBe('asha');
    expect(actorName(event(SYSTEM_EVENT))).toBe('system:fleet-scan');
    expect(actorName(event({ action: 'x' }))).toBe('Unknown');
  });

  test('outcomes map to indicator types; a refusal is a warning, a denial is an error', () => {
    expect(outcomeType('success')).toBe('success');
    expect(outcomeType('error')).toBe('error');
    expect(outcomeType('denied')).toBe('error');
    expect(outcomeType('refused')).toBe('warning');
    expect(outcomeType('rate_limited')).toBe('warning');
    expect(outcomeType('something_new')).toBe('info');
    expect(outcomeLabel('rate_limited')).toBe('Rate limited');
    expect(outcomeLabel('')).toBe('Unknown');
  });

  test('the JSON view is the record as the API returned it', () => {
    expect(JSON.parse(recordJson(event(CHAT_EVENT)))).toEqual(CHAT_EVENT);
    expect(EVENTS_RESPONSE.events).toHaveLength(3);
  });
});

describe('describeAuditEvent', () => {
  test('a chat answer names the model, the tokens and each tool with its duration', () => {
    expect(describeAuditEvent(event(CHAT_EVENT))).toEqual([
      `Model us.anthropic.claude-sonnet-4-6: ${n(5200)} in, 410 out, ${n(4800)} cache read tokens`,
      'Tools: scan_quotas (1.8 s), forecast (error, 320 ms)',
      'Took 4.2 s',
    ]);
  });

  test('a chat answer with cache writes lists them, and a long tool list is cut', () => {
    const tools = Array.from({ length: 9 }, (_, index) => ({ name: `tool_${index}`, duration_ms: 10, status: 'success' }));
    const lines = describeAuditEvent(
      event({ ...CHAT_EVENT, model: { model_id: 'm', input_tokens: 1, output_tokens: 2, cache_read_tokens: 3, cache_write_tokens: 4 }, tools })
    );
    expect(lines[0]).toBe('Model m: 1 in, 2 out, 3 cache read, 4 cache write tokens');
    expect(lines[1]).toContain('tool_5 (10 ms)');
    expect(lines[1]).toContain('and 3 more');
    expect(lines[1]).not.toContain('tool_6');
  });

  test('a failed chat turn shows the error category the writer recorded and no model', () => {
    const lines = describeAuditEvent(event({ ...CHAT_EVENT, outcome: 'error', model: undefined, tools: undefined, latency_ms: undefined, error: 'rate_limit' }));
    expect(lines).toEqual(['Error: rate_limit']);
  });

  test('a pipeline event gives the run, its status, severity and quota count', () => {
    expect(describeAuditEvent(event(PIPELINE_EVENT))).toEqual(['Pipeline 7c9e6679: complete, severity Warning, 12 quotas found']);
    expect(describeAuditEvent(event({ ...PIPELINE_EVENT, action: 'pipeline.started', details: { pipeline_id: PIPELINE_ID, config: {} } }))).toEqual([
      'Pipeline 7c9e6679 started',
    ]);
    expect(describeAuditEvent(event({ ...PIPELINE_EVENT, details: { pipeline_id: PIPELINE_ID, step: 'detect', status: 'complete' } }))).toEqual([
      'Pipeline 7c9e6679, step detect: complete',
    ]);
    expect(describeAuditEvent(event({ ...PIPELINE_EVENT, action: 'pipeline.failed', outcome: 'error', details: { status: 'failed', quotas_found: 1 }, error: 'Timeout' }))).toEqual([
      'Pipeline 7c9e6679: failed, 1 quota found',
      'Error: Timeout',
    ]);
  });

  test('an account event gives the alias and only the last four digits of the id', () => {
    const lines = describeAuditEvent(event(ACCOUNT_EVENT));
    expect(lines).toEqual(['Account Production (…9012)']);
    expect(lines.join(' ')).not.toContain(ACCOUNT_ID);
  });

  test('the alias comes from the account registry when the event has none, and an unknown account is masked', () => {
    const removed = event({ ...ACCOUNT_EVENT, action: 'accounts.removed', details: {} });
    expect(describeAuditEvent(removed, [{ id: ACCOUNT_ID, alias: 'Prod account', isHub: false }])).toEqual(['Account Prod account (…9012)']);
    expect(describeAuditEvent(removed, [])).toEqual(['Account …9012']);
  });

  test('an account that has no alias is labelled with its id, which is masked too', () => {
    const lines = describeAuditEvent(event({ ...ACCOUNT_EVENT, details: {} }), [{ id: ACCOUNT_ID, alias: ACCOUNT_ID, isHub: false }]);
    expect(lines.join(' ')).not.toContain(ACCOUNT_ID);
    expect(lines.join(' ')).toContain('…9012');
  });

  test('assuming a role names the account and the Region; the hub is "This account"', () => {
    const assume = { ...ACCOUNT_EVENT, action: 'account.assume_role', details: {}, resource: { account_id: ACCOUNT_ID, region: 'eu-west-1' } };
    expect(describeAuditEvent(event(assume))).toEqual(['Assumed the read-only role in Account …9012, eu-west-1']);
    expect(describeAuditEvent(event({ ...assume, resource: { account_id: 'self', region: 'eu-west-1' } }))).toEqual([
      'Assumed the read-only role in This account, eu-west-1',
    ]);
  });

  test('any other event that names an account says which one, masked', () => {
    const lines = describeAuditEvent(event({ ...CHAT_EVENT, resource: { session_id: 's', account_id: ACCOUNT_ID } }));
    expect(lines[lines.length - 1]).toBe('Account …9012');
  });

  test('refusals, limits, reads and system events read in plain words', () => {
    expect(describeAuditEvent(event(DENIED_EVENT))).toEqual(['Tried accounts.remove']);
    expect(describeAuditEvent(event({ ...DENIED_EVENT, details: { reason: 'no_identity' } }))).toEqual(['No identity']);
    expect(describeAuditEvent(event({ ...DENIED_EVENT, action: 'limits.rate_limited', outcome: 'rate_limited', details: { kind: 'token', limit: 1500000, used: 1500001 } }))).toEqual([
      `Daily token limit reached (${n(1500001)} of ${n(1500000)})`,
    ]);
    expect(describeAuditEvent(event({ ...DENIED_EVENT, action: 'audit.read', outcome: 'success', details: { queried_correlation_id: CORRELATION_ID, returned: 1 } }))).toEqual([
      'Read 1 record of trace 3f2b8c1e',
    ]);
    expect(describeAuditEvent(event({ ...DENIED_EVENT, action: 'chat.session_cleared', details: {} }))).toEqual(['Conversation deleted on the server']);
    expect(describeAuditEvent(event(SYSTEM_EVENT))).toEqual(['Error: AccessDenied']);
    expect(describeAuditEvent(event({ action: 'quota.increase_requested' }))).toEqual([]);
  });

  test('no summary line carries a whole 12-digit account id', () => {
    expect(maskAccountIds(`Failed for ${ACCOUNT_ID} and 1234567890123456`)).toBe('Failed for …9012 and 1234567890123456');
    const lines = describeAuditEvent(event({ ...SYSTEM_EVENT, error: `Role in ${ACCOUNT_ID} could not be assumed` }));
    expect(lines).toEqual(['Error: Role in …9012 could not be assumed']);
  });

  test('dashes in backend text are plain hyphens', () => {
    expect(describeAuditEvent(event({ ...SYSTEM_EVENT, error: 'One — two – three' }))).toEqual(['Error: One - two - three']);
  });
});
