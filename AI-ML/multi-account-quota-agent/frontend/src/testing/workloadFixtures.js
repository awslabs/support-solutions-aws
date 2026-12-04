// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// API-shaped answers for the workload tests, built from small overrides so each test states what it changes.
export const ACCOUNT_A = '222222222222';
export const ACCOUNT_B = '333333333333';

export const rawSummary = (overrides = {}) => ({
  health: 'CRITICAL',
  counts: { critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, metric_queries: 120 },
  max_utilization_pct: 96.5,
  closest: { account_id: ACCOUNT_A, service: 'ec2', quota_name: 'Running On-Demand vCPUs', utilization_pct: 96.5 },
  scanned_at: '2026-10-13T08:00:00Z',
  age_seconds: 3600,
  stale: false,
  scope_changed: false,
  coverage: { partial: false, targets_expected: 2, targets_complete: 2, targets_skipped: 0, targets_carried: 0, targets_never_scanned: 0 },
  restricted: false,
  ...overrides,
});

export const rawWorkload = (overrides = {}) => ({
  workload_id: 'checkout-0a9f',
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
  created_by: 'a@example.com',
  updated_at: '2026-10-02T10:00:00Z',
  updated_by: 'a@example.com',
  summary: rawSummary(),
  ...overrides,
});

export const rawAllWorkload = (overrides = {}) =>
  rawWorkload({ workload_id: 'all', name: 'All accounts', description: '', virtual: true, revision: 0, summary: rawSummary({ health: 'HEALTHY', counts: { critical: 0, warning: 0, watch: 4, inspected: 100, trackable: 80, measured: 80, metric_queries: 400 } }), ...overrides });

export const rawList = (overrides = {}) => ({
  workloads: [rawAllWorkload(), rawWorkload()],
  limits: { max_workloads: 50, max_services: 60, max_account_entries: 200, max_regions: 30, max_groups: 20, watch_min: 50, watch_max: 79 },
  scan: { schedule: 'rate(3 hours)', interval_seconds: 10800, last_scan_at: '2026-10-13T08:00:00Z' },
  ...overrides,
});

export const rawRow = (overrides = {}) => ({
  account_id: ACCOUNT_A,
  region: 'us-east-1',
  service: 'ec2',
  quota_name: 'Running On-Demand vCPUs',
  quota_code: 'L-1216C47A',
  current_usage: 96,
  limit: 100,
  utilization_pct: 96,
  status: 'ERROR',
  adjustable: true,
  ...overrides,
});

export const rawEntry = (overrides = {}) => ({
  account_id: ACCOUNT_A,
  alias: 'Production',
  critical: 2,
  warning: 1,
  watch: 0,
  inspected: 20,
  trackable: 15,
  measured: 14,
  queries: 60,
  max_pct: 96,
  errors: 0,
  scanned_at: '2026-10-13T08:00:00Z',
  stale: false,
  ...overrides,
});

export const rawSnapshot = (overrides = {}) => ({
  scan_id: 'scan-1234abcd',
  scanned_at: '2026-10-13T08:00:00Z',
  age_seconds: 3600,
  stale: false,
  mode: 'scheduled',
  config_revision: 3,
  scope_changed: false,
  health: 'CRITICAL',
  counts: { critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, metric_queries: 120 },
  max_utilization_pct: 96,
  coverage: { partial: false, targets_expected: 2, targets_complete: 2, targets_skipped: 0, targets_carried: 0, targets_never_scanned: 0, targets_failed: 0, targets_pending_role: 0, entries_unmatched: 0 },
  cost: { metric_queries_per_scan: 120, scans_per_month: 240, usd_per_month: 0.29, basis: 'modelled' },
  rows: [rawRow(), rawRow({ account_id: ACCOUNT_B, service: 'lambda', quota_name: 'Concurrent executions', quota_code: 'L-B99A9384', utilization_pct: 84, status: 'WARN' })],
  rows_total: 2,
  by_account: [rawEntry(), rawEntry({ account_id: ACCOUNT_B, alias: 'Dev', critical: 0, warning: 2, watch: 5, max_pct: 84 })],
  by_account_total: 2,
  by_service: [
    { service: 'ec2', critical: 2, warning: 0, watch: 1, inspected: 25, trackable: 20, measured: 19, errors: 0, accounts: 2 },
    { service: 'lambda', critical: 0, warning: 3, watch: 4, inspected: 15, trackable: 10, measured: 9, errors: 0, accounts: 2 },
  ],
  errors: [],
  ...overrides,
});

export const rawDashboard = (overrides = {}) => ({
  workload: rawWorkload(),
  view: { full: true, accounts_visible: 2 },
  snapshot: rawSnapshot(),
  trend: [
    { ts: '2026-10-12T08:00:00Z', critical: 1, warning: 3, watch: 5, max_utilization_pct: 91, partial: false },
    { ts: '2026-10-13T08:00:00Z', critical: 2, warning: 3, watch: 5, max_utilization_pct: 96, partial: false },
  ],
  trend_restricted: false,
  scan: { interval_seconds: 10800 },
  ...overrides,
});
