// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Audit events in the shape GET /audit/events returns them: the stored item without its table keys, as plain JSON.
export const CORRELATION_ID = '3f2b8c1e-9d4a-4e6b-8f10-a1b2c3d4e5f6';
export const PIPELINE_ID = '7c9e6679-7425-40de-944b-e07fc1f90ae7';
export const ACCOUNT_ID = '123456789012';

const ACTOR = {
  actor_sub: '11111111-2222-3333-4444-555555555555',
  actor_username: 'asha',
  actor_email: 'asha@example.com',
  actor_groups: ['quota-approvers', 'platform'],
  source_ip: '203.0.113.7',
  user_agent_hash: 'f1d2d2f924e986ac86fdf7b36c94bcdf',
  request_id: 'req-0001',
  session_id: 'sess-0001',
  schema_version: 2,
  ttl: 1792000000,
};

export const CHAT_EVENT = {
  ...ACTOR,
  event_id: 'evt-chat',
  ts: '2026-10-09T08:15:30.123456Z',
  action: 'chat.query',
  outcome: 'success',
  resource: { session_id: 'sess-0001' },
  details: { accounts: ['self'], regions: ['us-east-1'] },
  model: { model_id: 'us.anthropic.claude-sonnet-4-6', input_tokens: 5200, output_tokens: 410, cache_read_tokens: 4800, cache_write_tokens: 0 },
  tools: [
    { name: 'scan_quotas', args_sha256: 'aa11', duration_ms: 1840, status: 'success' },
    { name: 'forecast', args_sha256: 'bb22', duration_ms: 320, status: 'error' },
  ],
  prompt_sha256: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
  prompt_len: 42,
  response_sha256: '2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae',
  response_len: 900,
  latency_ms: 4200,
};

export const PIPELINE_EVENT = {
  ...ACTOR,
  event_id: 'evt-pipeline',
  ts: '2026-10-09T08:16:02.000000Z',
  action: 'pipeline.completed',
  outcome: 'success',
  resource: { pipeline_id: PIPELINE_ID },
  details: { pipeline_id: PIPELINE_ID, status: 'complete', severity: 'WARNING', quotas_found: 12, services: ['ec2', 'lambda'], accounts: ['self'], regions: ['us-east-1'] },
};

// An account registered without a registry entry the page knows about: the alias comes from the event.
export const ACCOUNT_EVENT = {
  ...ACTOR,
  event_id: 'evt-account',
  ts: '2026-10-09T08:17:45.500000Z',
  action: 'accounts.registered',
  outcome: 'success',
  resource: { account_id: ACCOUNT_ID },
  details: { alias: 'Production', regions: ['us-east-1'], allowed_groups: ['platform'], role_arn: '', verified: true },
};

export const DENIED_EVENT = {
  ...ACTOR,
  event_id: 'evt-denied',
  ts: '2026-10-09T08:18:00.000000Z',
  action: 'auth.denied',
  outcome: 'denied',
  actor_groups: [],
  resource: {},
  details: { attempted: 'accounts.remove' },
};

export const SYSTEM_EVENT = {
  schema_version: 2,
  event_id: 'evt-system',
  ts: '2026-10-09T08:19:00.000000Z',
  action: 'fleet.scan_completed',
  outcome: 'error',
  actor_sub: 'system:fleet-scan',
  actor_username: '',
  actor_email: '',
  actor_groups: [],
  source_ip: '',
  request_id: '',
  session_id: '',
  resource: {},
  details: {},
  error: 'AccessDenied',
};

export const EVENTS_RESPONSE = { queried_correlation_id: CORRELATION_ID, events: [CHAT_EVENT, PIPELINE_EVENT, ACCOUNT_EVENT] };
