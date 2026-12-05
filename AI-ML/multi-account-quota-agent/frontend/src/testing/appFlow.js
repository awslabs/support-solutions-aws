// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// A harness for the tests that run the whole console against an API double that answers with the JSON the backend handlers produce.
// Nothing below the network is mocked: App, the router, both directories, every page, lib/endpoints.js and every normalizer run for
// real. The answers are written from the handlers (api/admin.py, api/orgs.py, api/workloads.py, api/model_settings.py, api/chat.py),
// not from the front end's own fixtures, so removing or renaming a route, a provider or a normalizer, or a backend key the
// normalizers read, breaks a test. A test file that uses it declares the jest.mock calls for the parts jsdom cannot lay out (see
// src/__tests__/r2_app_flow.test.js), then calls installAppFlowHooks().
import { fakeJwt, jsonResponse, storeTokens } from './helpers';

export const API = 'https://api.example.com/prod';
export const ORG = 'o-abcdef1234';
export const NEW_ORG = 'o-zyxwvu9876';
export const OU_PROD = 'ou-ab12-11111111';
export const WORKLOAD = 'checkout-0a9f';
export const TOTAL_ACCOUNTS = 1240;
const SCANNED = '2026-10-13T08:00:00Z';

// ---------------------------------------------------------------------------------------------------- backend-shaped answers
const hubAccount = { account_id: 'self', alias: 'This account', regions: ['us-east-1'], status: 'active', last_verified_at: null, is_hub: true };
// api/admin.py _account_summary: six keys, plus the organization keys on a member; an approver also gets last_error.
const memberAccount = (index) => ({
  account_id: String(100000000000 + index),
  alias: `Member ${String(index).padStart(4, '0')}`,
  regions: ['us-east-1'],
  status: index % 10 === 0 ? 'pending_role' : 'active',
  last_verified_at: index % 10 === 0 ? null : '2026-10-13T07:00:00Z',
  is_hub: false,
  source: 'org',
  org_id: ORG,
  ou_id: OU_PROD,
  ou_path: [OU_PROD],
  org_state: 'ACTIVE',
});

// GET /accounts: { accounts, total, next_token? }; the token is opaque (the position of the last row).
function accountsPage(query) {
  const limit = Math.max(1, Math.min(200, Number(query.get('limit') || 100)));
  const start = query.get('next_token') ? Number(atob(query.get('next_token'))) : 0;
  const rows = [];
  for (let position = start; position < Math.min(TOTAL_ACCOUNTS, start + limit); position += 1) rows.push(position === 0 ? hubAccount : memberAccount(position));
  const end = start + rows.length;
  return { accounts: rows, total: TOTAL_ACCOUNTS, ...(end < TOTAL_ACCOUNTS ? { next_token: btoa(String(end)) } : {}) };
}

// GET /accounts/summary
const accountsSummary = {
  total: TOTAL_ACCOUNTS,
  standalone: 1,
  organizations: [
    { org_id: ORG, alias: 'Acme', accounts: TOTAL_ACCOUNTS - 1, by_status: { active: 1100, pending_role: 139, disabled: 0, error: 0 }, ous: [{ ou_id: OU_PROD, name: 'Production', accounts: 900 }] },
  ],
};

// api/orgs.py OrgView, for an organization that was registered and never synced (the API writes status 'never').
const orgView = {
  org_id: ORG,
  alias: 'Acme',
  discovery: { account_id: '111122223333', role_arn: 'arn:aws:iam::111122223333:role/MultiAccountQuotaAgentOrgReaderRole', kind: 'role', is_management_account: true, management_account_id: '111122223333' },
  scope: { include_ou_ids: ['*'], exclude_ou_ids: [], exclude_account_ids: [], include_management_account: false },
  defaults: { regions: ['us-east-1'], allowed_groups: ['platform-team'] },
  rules: [],
  sync: { enabled: true, import_confirmed: false, status: 'never', sync_id: '', phase: '', started_at: '', finished_at: '', last_ok_at: '', dry_run: false, error: '' },
  counts: { listed: 0, in_scope: 0, imported: 0, active: 0, pending_role: 0, disabled: 0, error: 0, departed: 0, departures_held: 0, excluded: 0, ous: 0, groups_widening_held: 0, estimated_queries_per_full_scan: 0 },
  created_at: '2026-10-12T09:00:00Z',
  updated_at: '2026-10-12T09:00:00Z',
};

// api/workloads.py Workload.public(approver) and the Summary of _summary().
const summary = (health, counts, extra = {}) => ({
  health,
  counts: { critical: 0, warning: 0, watch: 0, inspected: 0, trackable: 0, measured: 0, metric_queries: 0, ...counts },
  max_utilization_pct: 96.5,
  closest: { account_id: '100000000001', service: 'ec2', quota_name: 'Running On-Demand vCPUs', utilization_pct: 96.5 },
  scanned_at: SCANNED,
  age_seconds: 3600,
  stale: false,
  scope_changed: false,
  coverage: { partial: false, targets_expected: 2, targets_complete: 2, targets_skipped: 0, targets_carried: 0, targets_never_scanned: 0 },
  restricted: false,
  ...extra,
});
const workload = (overrides) => ({
  workload_id: WORKLOAD,
  name: 'Checkout',
  description: 'The checkout path',
  services: ['ec2', 'lambda'],
  accounts: ['*'],
  regions: [],
  allowed_groups: [],
  watch_threshold_pct: 60,
  scan_enabled: true,
  revision: 3,
  virtual: false,
  created_at: '2026-10-01T10:00:00Z',
  created_by: 'sub-1',
  updated_at: '2026-10-02T10:00:00Z',
  updated_by: 'sub-1',
  ...overrides,
});
const workloadList = {
  workloads: [
    { ...workload({ workload_id: 'all', name: 'All accounts', description: '', services: ['ec2', 'lambda', 'dynamodb'], virtual: true, revision: 0, created_by: '', updated_by: '' }), summary: summary('HEALTHY', { watch: 4, inspected: 100, trackable: 80, measured: 80 }) },
    { ...workload(), summary: summary('CRITICAL', { critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, metric_queries: 120 }) },
  ],
  limits: { max_workloads: 50, max_services: 60, max_account_entries: 200, max_regions: 30, max_groups: 20, watch_min: 50, watch_max: 79 },
  scan: { schedule: 'rate(3 hours)', interval_seconds: 10800, last_scan_at: SCANNED, last_scan_truncated: false, targets_planned: 1240, targets_skipped: 0, targets_unreachable: 0 },
};

// api/workloads.py dashboard(): { workload, view, snapshot, trend, trend_restricted, scan }.
const dashboardBody = {
  workload: workload(),
  view: { full: true, accounts_visible: 1240 },
  snapshot: {
    scan_id: 'scan-corr-1',
    scanned_at: SCANNED,
    age_seconds: 3600,
    stale: false,
    mode: 'scheduled',
    config_revision: 3,
    scope_changed: false,
    health: 'CRITICAL',
    counts: { critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, metric_queries: 120 },
    max_utilization_pct: 96.5,
    coverage: { partial: false, targets_expected: 2, targets_complete: 2, targets_skipped: 0, targets_carried: 0, targets_never_scanned: 0, targets_failed: 0, targets_pending_role: 0, targets_no_region: 0, entries_unmatched: 0, units_total: 80, units_error: 0, units_skipped: 0, units_unreachable: 0, errors: 0 },
    cost: { metric_queries_per_scan: 120, scans_per_month: 240, usd_per_month: 0.29, basis: 'modelled' },
    rows: [{ account_id: '100000000001', region: 'us-east-1', service: 'ec2', quota_name: 'Running On-Demand vCPUs', quota_code: 'L-1216C47A', current_usage: 96, limit: 100, utilization_pct: 96, status: 'ERROR', adjustable: true, new: true }],
    rows_total: 10,
    by_account: [
      { account_id: '100000000001', alias: 'Member 0001', critical: 2, warning: 1, watch: 0, inspected: 20, trackable: 15, measured: 14, queries: 60, max_pct: 96, errors: 0, scanned_at: SCANNED, stale: false },
      { account_id: 'self', alias: 'This account', critical: 0, warning: 2, watch: 5, inspected: 20, trackable: 15, measured: 14, queries: 60, max_pct: 81, errors: 0, scanned_at: SCANNED, stale: false },
    ],
    by_account_total: 2,
    by_service: [{ service: 'ec2', critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, errors: 0, accounts: 2 }],
    errors: [],
  },
  trend: [{ ts: '2026-10-13T05:00:00Z', critical: 1, warning: 3, watch: 5, max_utilization_pct: 92.1, partial: false }, { ts: SCANNED, critical: 2, warning: 3, watch: 5, max_utilization_pct: 96.5, partial: false }],
  trend_restricted: false,
  scan: { interval_seconds: 10800 },
};

// api/model_settings.py get_model(): the default model, the scan model the same as chat.
const modelRole = { status: 'ok', model_id: 'global.anthropic.claude-sonnet-4-6', kind: 'profile', routing: 'global', family: 'claude', region: 'us-east-1', prompt_caching: true, temperature: true, thinking_by_default: false, max_output_tokens: 1536, degraded: [], price: { input_usd_per_million: 3.0, output_usd_per_million: 15.0 }, price_status: 'set' };
const modelBody = { chat: modelRole, scan: { ...modelRole, prompt_caching: false, same_as_chat: true } };

// api/chat.py query() with the selection block of a selection that matched more accounts than one answer may use.
const queryBody = { response: 'Checkout is closest to its vCPU limit.', session_id: 'session-123456', usage: { input_tokens: 3559, output_tokens: 510, cache_read_tokens: 12206, cache_write_tokens: 1017, model_id: 'global.anthropic.claude-sonnet-4-6', cost_usd_estimate: 0.0258, cost_basis: 'list_price' }, selection: { matched: 140, used: 25, truncated: true } };

// ---------------------------------------------------------------------------------------------------- the API double
let unhandled;
let consoleErrors;
// `state.scanGate` resolves the answer of POST /fleet/scan, so the text of a running scan can be read; `state.requests` is what the API double saw.
export const state = { requests: [], scanGate: null };

function respond(url, init = {}) {
  const parsed = new URL(url, 'https://app.example.com');
  const method = (init.method || 'GET').toUpperCase();
  if (parsed.pathname === '/config.json') return jsonResponse({ apiEndpoint: API, cognito: { domain: 'https://auth.example.com', clientId: 'client-1' } });
  const path = parsed.pathname.replace('/prod', '');
  const body = init.body ? JSON.parse(init.body) : undefined;
  state.requests.push({ method, path, query: parsed.searchParams, body });
  const key = `${method} ${path}`;
  const ok = (data) => jsonResponse({ correlation_id: 'corr-12345678', ...data });
  if (key === 'GET /accounts') return ok(accountsPage(parsed.searchParams));
  if (key === 'GET /accounts/summary') return ok(accountsSummary);
  if (key === 'GET /organizations') return ok({ organizations: [orgView], limit: 10, enabled: true });
  if (key === 'GET /workloads') return ok(workloadList);
  if (key === `GET /workloads/${WORKLOAD}/dashboard`) return ok(dashboardBody);
  if (key === 'GET /model') return ok(modelBody);
  if (key === 'POST /workloads') return jsonResponse({ correlation_id: 'corr-12345678', workload: workload({ ...body, workload_id: 'payments-7c1d', revision: 1, virtual: false, created_by: 'sub-1', updated_by: 'sub-1' }), warnings: [{ code: 'unknown_service_code', service_code: 'ec2', message: 'ec2 is not a service code that Service Quotas lists in this Region. It is saved; the scan reports an error for it if it does not exist.' }] }, { status: 201 });
  if (key === 'POST /accounts/resolve') return ok({ account_ids: ['self'], matched: TOTAL_ACCOUNTS, truncated: false });
  if (key === 'GET /workloads/payments-7c1d/dashboard') return ok({ ...dashboardBody, workload: workload({ workload_id: 'payments-7c1d', name: 'Payments' }), snapshot: null, trend: null });
  if (key === 'POST /query') return ok(queryBody);
  if (key === 'POST /fleet/scan' && state.scanGate) return state.scanGate.then(() => jsonResponse({ correlation_id: 'scan-corr-2', status: 'started', mode: 'async', workload_id: null }, { status: 202 }));
  if (key === 'POST /fleet/scan') return jsonResponse({ correlation_id: 'scan-corr-2', status: 'started', mode: 'async', workload_id: body && body.workload_id ? body.workload_id : null }, { status: 202 });
  if (key === `GET /organizations/${ORG}/ous`) return ok({ ous: [{ ou_id: OU_PROD, name: 'Production', parent_id: 'r-ab12', path: [OU_PROD], accounts: 900 }] });
  if (key === 'GET /plugins') return ok({ plugins: [] });
  if (key === 'GET /pipeline/runs') return ok({ runs: [] });
  if (key === 'GET /catalog') return ok({ services: [{ service_code: 'ec2', service_name: 'Amazon EC2' }], default_service_codes: ['ec2'], default_regions: ['us-east-1'] });
  unhandled.push(key);
  return jsonResponse({ error: 'not_found', message: 'No such route in the test double' }, { status: 404 });
}

// A new module registry per test: the boot of the app is cached per module instance, and the sign-in state is part of it.
function freshApp() {
  jest.resetModules();
  const { act } = require('react');
  const { createRoot } = require('react-dom/client');
  const React = require('react');
  const createWrapper = require('@cloudscape-design/components/test-utils/dom').default;
  const App = require('../App').default;
  return { act, createRoot, React, createWrapper, App };
}

let container;
let root;
export const tools = {};

export async function open(hash, { signedIn = true, stored = {} } = {}) {
  localStorage.clear();
  Object.entries(stored).forEach(([key, value]) => localStorage.setItem(key, value));
  if (signedIn) storeTokens({ idToken: fakeJwt({ sub: 'u-1', email: 'a@example.com', 'cognito:groups': ['quota-approvers'] }) });
  window.history.replaceState(null, '', `/${hash}`);
  Object.assign(tools, freshApp());
  container = document.createElement('div');
  document.body.appendChild(container);
  root = tools.createRoot(container);
  await tools.act(async () => root.render(tools.React.createElement(tools.App)));
  await settle();
  return tools.createWrapper(container);
}

// Lets the boot promise, the directories and the page loads finish.
export async function settle(rounds = 4) {
  for (let i = 0; i < rounds; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await tools.act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

export const text = () => container.textContent;
export const buttonByText = (wrapper, label) => wrapper.findAllButtons().find((button) => button.getElement().textContent.trim() === label);
export const linkByText = (wrapper, label) => wrapper.findAllLinks().find((link) => link.getElement().textContent.trim() === label);
export const callsTo = (key) => state.requests.filter((request) => `${request.method} ${request.path}` === key);

// Every text input, text area and select of the page has a name a screen reader can read.
export function unlabelled(scope = container) {
  return Array.from(scope.querySelectorAll('input, textarea, select'))
    .filter((field) => !['hidden', 'submit', 'button'].includes(field.getAttribute('type')))
    .filter((field) => {
      if (field.getAttribute('aria-label') || field.getAttribute('aria-labelledby')) return false;
      if (field.id && scope.querySelector(`label[for="${field.id}"]`)) return false;
      return !field.closest('label');
    })
    .map((field) => `${field.tagName.toLowerCase()}${field.id ? `#${field.id}` : ''}[${field.getAttribute('type') || ''}]`);
}

// Registers the set-up and tear-down of the walk in the test file that calls it. A console error is a failure.
export function installAppFlowHooks() {
  beforeAll(() => {
    global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
    window.scrollTo = jest.fn();
  });

  beforeEach(() => {
    state.requests = [];
    state.scanGate = null;
    unhandled = [];
    consoleErrors = [];
    jest.spyOn(console, 'error').mockImplementation((...args) => consoleErrors.push(args.map(String).join(' ')));
    global.fetch = jest.fn(async (url, init) => respond(url, init));
  });

  afterEach(async () => {
    if (root) await tools.act(async () => root.unmount());
    if (container) container.remove();
    root = null;
    container = null;
    document.body.innerHTML = '';
    // A console error is a failure: React warnings, act() warnings and failed renders all arrive here.
    expect(consoleErrors).toEqual([]);
    expect(unhandled).toEqual([]);
  });
}
