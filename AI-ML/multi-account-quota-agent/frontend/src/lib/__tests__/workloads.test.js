// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The pure helpers of lib/workloads.js: normalizers, snapshot stats, banners, validation and wording.
import { getRunStats } from '../runData';
import {
  DEFAULT_LIMITS,
  accountsText,
  ageText,
  agoText,
  dashboardBanners,
  formValuesFor,
  healthLabel,
  healthRank,
  healthType,
  isAccountSelector,
  lastScanText,
  needsAttention,
  normalizeWorkload,
  normalizeWorkloadDashboard,
  normalizeWorkloadList,
  parseServiceCodes,
  partialCount,
  statsFromSnapshot,
  toMillis,
  validateWorkload,
  workloadBody,
} from '../workloads';
import { rawAllWorkload, rawDashboard, rawList, rawSnapshot, rawSummary, rawWorkload } from '../../testing/workloadFixtures';

describe('normalizeWorkload and normalizeWorkloadList', () => {
  test('maps the API fields and the summary', () => {
    const workload = normalizeWorkload(rawWorkload());
    expect(workload).toMatchObject({
      workloadId: 'checkout-0a9f',
      name: 'Checkout',
      description: 'The checkout path',
      virtual: false,
      services: ['ec2', 'lambda'],
      accounts: ['*'],
      regions: [],
      allowedGroups: [],
      watchThresholdPct: 60,
      scanEnabled: true,
      revision: 3,
      accountsVisible: null,
      accountsAll: false,
    });
    expect(workload.summary).toMatchObject({
      health: 'CRITICAL',
      maxUtilizationPct: 96.5,
      ageSeconds: 3600,
      stale: false,
      scopeChanged: false,
      restricted: false,
      closest: { accountId: '222222222222', service: 'ec2', utilizationPct: 96.5 },
      counts: { critical: 2, warning: 3, watch: 5, inspected: 40, trackable: 30, measured: 28, metricQueries: 120 },
    });
    expect(workload.summary.scannedAt).toBe('2026-10-13T08:00:00.000Z');
    expect(workload.raw.workload_id).toBe('checkout-0a9f');
  });

  test('a viewer gets counts of accounts instead of the list, and no closest quota', () => {
    const workload = normalizeWorkload(rawWorkload({ accounts: [], accounts_visible: 3, accounts_all: false, created_by: undefined, summary: rawSummary({ closest: null, restricted: true }) }));
    expect(workload.accounts).toEqual([]);
    expect(workload.accountsVisible).toBe(3);
    expect(workload.createdBy).toBe('');
    expect(workload.summary.closest).toBeNull();
    expect(workload.summary.restricted).toBe(true);
  });

  test('defaults: a workload without a summary has none, and missing numbers are zero or the documented default', () => {
    const workload = normalizeWorkload({ workload_id: 'a-0001', name: '' });
    expect(workload).toMatchObject({ name: 'a-0001', summary: null, watchThresholdPct: 60, scanEnabled: true, revision: 0, services: [] });
    expect(normalizeWorkload({ workload_id: 'a-0001', scan_enabled: false }).scanEnabled).toBe(false);
    expect(normalizeWorkload({ workload_id: 'a-0001', summary: {} }).summary).toMatchObject({ health: 'NO_DATA', counts: { critical: 0, metricQueries: 0 }, maxUtilizationPct: null });
  });

  test('rejects what has no id', () => {
    [null, undefined, 'x', 3, {}, { workload_id: '  ' }].forEach((raw) => expect(normalizeWorkload(raw)).toBeNull());
  });

  test('the list keeps the order, the limits in camel case with the documented defaults, and the scan block', () => {
    const list = normalizeWorkloadList(rawList());
    expect(list.workloads.map((workload) => workload.workloadId)).toEqual(['all', 'checkout-0a9f']);
    expect(list.limits).toEqual({ maxWorkloads: 50, maxServices: 60, maxAccountEntries: 200, maxRegions: 30, maxGroups: 20, watchMin: 50, watchMax: 79 });
    expect(list.scan).toEqual({
      schedule: 'rate(3 hours)',
      intervalSeconds: 10800,
      lastScanAt: '2026-10-13T08:00:00.000Z',
      lastScanTruncated: null,
      targetsPlanned: null,
      targetsSkipped: null,
      targetsUnreachable: null,
    });
    expect(normalizeWorkloadList(undefined)).toEqual({ workloads: [], limits: DEFAULT_LIMITS, scan: null });
    expect(normalizeWorkloadList({ workloads: [null, { name: 'no id' }, { workload_id: 'a-1234' }], scan: 'x' }).workloads).toHaveLength(1);
  });

  test('an approver gets the numbers of the last full scan', () => {
    const list = normalizeWorkloadList(rawList({ scan: { schedule: 'rate(3 hours)', interval_seconds: 10800, last_scan_at: 1760342400, last_scan_truncated: true, targets_planned: 1000, targets_skipped: 120, targets_unreachable: 2 } }));
    expect(list.scan).toMatchObject({ lastScanTruncated: true, targetsPlanned: 1000, targetsSkipped: 120, targetsUnreachable: 2, lastScanAt: '2025-10-13T08:00:00.000Z' });
  });
});

describe('normalizeWorkloadDashboard', () => {
  test('maps the snapshot, the view and the trend', () => {
    const dashboard = normalizeWorkloadDashboard(rawDashboard());
    expect(dashboard.workload.workloadId).toBe('checkout-0a9f');
    expect(dashboard.view).toEqual({ full: true, accountsVisible: 2 });
    expect(dashboard.scanIntervalSeconds).toBe(10800);
    expect(dashboard.trendRestricted).toBe(false);
    expect(dashboard.trend).toEqual([
      { time: Date.parse('2026-10-12T08:00:00Z'), counts: { critical: 1, warning: 3, watch: 5 }, maxUtilizationPct: 91, partial: false },
      { time: Date.parse('2026-10-13T08:00:00Z'), counts: { critical: 2, warning: 3, watch: 5 }, maxUtilizationPct: 96, partial: false },
    ]);
    const { snapshot } = dashboard;
    expect(snapshot).toMatchObject({ scanId: 'scan-1234abcd', health: 'CRITICAL', mode: 'scheduled', configRevision: 3, rowsTotal: 2, byAccountTotal: 2 });
    expect(snapshot.cost).toEqual({ metricQueriesPerScan: 120, scansPerMonth: 240, usdPerMonth: 0.29, basis: 'modelled' });
    expect(snapshot.byAccount[0]).toMatchObject({ accountId: '222222222222', alias: 'Production', critical: 2, maxPct: 96, stale: false });
    expect(snapshot.byService[1]).toMatchObject({ service: 'lambda', warning: 3, accounts: 2 });
    expect(snapshot.rows[0]).toMatchObject({ service: 'ec2', status: 'ERROR', utilization_pct: 96 });
  });

  test('rows keep the API names the quota charts read, and an unknown status reads Watch', () => {
    const { snapshot } = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ rows: [{ service: 'ec2', status: 'ok', utilization_pct: '70' }, null, 'x'] }) }));
    expect(snapshot.rows).toEqual([{ service: 'ec2', status: 'WATCH', utilization_pct: 70 }]);
  });

  test('before the first scan, for a viewer, and for an unreadable snapshot', () => {
    expect(normalizeWorkloadDashboard(rawDashboard({ snapshot: null, trend: null }))).toMatchObject({ snapshot: null, trend: null, snapshotUnreadable: false });
    expect(normalizeWorkloadDashboard(rawDashboard({ snapshot: null, snapshot_unreadable: true })).snapshotUnreadable).toBe(true);
    const viewer = normalizeWorkloadDashboard(
      rawDashboard({ view: { full: false, accounts_visible: 3 }, trend: null, trend_restricted: true, snapshot: rawSnapshot({ by_service: null, cost: null }) })
    );
    expect(viewer.view).toEqual({ full: false, accountsVisible: 3 });
    expect(viewer.trendRestricted).toBe(true);
    expect(viewer.snapshot.byService).toBeNull();
    expect(viewer.snapshot.cost).toBeNull();
  });

  test('malformed input gives the empty shape', () => {
    expect(normalizeWorkloadDashboard(null)).toEqual({
      workload: null,
      view: null,
      snapshot: null,
      snapshotUnreadable: false,
      trend: null,
      trendRestricted: false,
      scanIntervalSeconds: null,
    });
    const odd = normalizeWorkloadDashboard({ trend: [null, { ts: 'x' }, { ts: 1760342400, critical: 1 }], snapshot: { by_account: [null, { alias: 'no id' }] } });
    expect(odd.trend).toHaveLength(1);
    expect(odd.snapshot.byAccount).toEqual([]);
  });

  test('toMillis reads seconds, milliseconds and ISO text', () => {
    expect(toMillis(1760342400)).toBe(1760342400000);
    expect(toMillis(1760342400000)).toBe(1760342400000);
    expect(toMillis('2026-10-13T08:00:00Z')).toBe(Date.parse('2026-10-13T08:00:00Z'));
    expect([toMillis(''), toMillis('nope'), toMillis(null), toMillis(NaN)]).toEqual([null, null, null, null]);
  });
});

describe('statsFromSnapshot', () => {
  test('has every key getRunStats returns, so the dashboard components read it unchanged', () => {
    const { snapshot } = normalizeWorkloadDashboard(rawDashboard());
    const stats = statsFromSnapshot(snapshot);
    expect(Object.keys(stats).sort()).toEqual(Object.keys(getRunStats(null)).sort());
    expect(stats).toMatchObject({ detectOk: true, found: 10, severity: 'CRITICAL', time: Date.parse('2026-10-13T08:00:00Z') });
    expect(stats.counts).toEqual({ critical: 2, warning: 3, watch: 5, total: 10 });
    expect(stats.quotas).toBe(snapshot.rows);
  });

  test('the counts are the snapshot counts, not the counts of the capped rows', () => {
    const { snapshot } = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ counts: { critical: 900, warning: 50, watch: 50 }, rows_total: 1000 }) }));
    expect(statsFromSnapshot(snapshot).counts.critical).toBe(900);
    expect(statsFromSnapshot(snapshot).quotas).toHaveLength(2);
  });

  test('without a snapshot nothing was detected', () => {
    expect(statsFromSnapshot(null)).toMatchObject({ detectOk: false, quotas: [], found: null, severity: null, time: null });
  });

  test('no data and healthy have no severity of their own', () => {
    const none = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ health: 'NO_DATA' }) })).snapshot;
    expect(statsFromSnapshot(none).severity).toBeNull();
    const healthy = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ health: 'HEALTHY' }) })).snapshot;
    expect(statsFromSnapshot(healthy).severity).toBe('HEALTHY');
  });
});

describe('health', () => {
  test('labels, indicator types and ranking', () => {
    expect(['CRITICAL', 'WARNING', 'HEALTHY', 'NO_DATA'].map(healthLabel)).toEqual(['Critical', 'Warning', 'Healthy', 'No data']);
    expect(['CRITICAL', 'WARNING', 'HEALTHY', 'NO_DATA'].map(healthType)).toEqual(['error', 'warning', 'success', 'pending']);
    expect(['CRITICAL', 'WARNING', 'HEALTHY', 'NO_DATA'].map(healthRank)).toEqual([3, 2, 1, 0]);
    expect(healthLabel('whatever')).toBe('No data');
    expect(healthLabel('critical')).toBe('Critical');
  });

  test('only Critical and Warning need attention', () => {
    expect(needsAttention({ health: 'CRITICAL' })).toBe(true);
    expect(needsAttention({ health: 'WARNING' })).toBe(true);
    expect(needsAttention({ health: 'HEALTHY' })).toBe(false);
    expect(needsAttention({ health: 'NO_DATA' })).toBe(false);
    expect(needsAttention(null)).toBe(false);
  });
});

describe('words', () => {
  test('ageText', () => {
    expect([0, 59, 60, 300, 3599, 3600, 10800, 86399, 86400, 172800].map(ageText)).toEqual([
      'under a minute', 'under a minute', '1 minute', '5 minutes', '59 minutes', '1 hour', '3 hours', '23 hours', '1 day', '2 days',
    ]);
    expect([null, undefined, 'x', -5].map(ageText)).toEqual(['', '', '', '']);
  });

  test('agoText and lastScanText', () => {
    expect(agoText(7200)).toBe('2 hours ago');
    expect(agoText(10)).toBe('Just now');
    expect(agoText(null)).toBe('');
    expect(lastScanText(null)).toBe('No scan yet');
    expect(lastScanText({ scannedAt: '' })).toBe('No scan yet');
    expect(lastScanText({ scannedAt: '2026-10-13T08:00:00Z', ageSeconds: 600 })).toBe('10 minutes ago');
    expect(lastScanText({ scannedAt: '2026-10-13T08:00:00Z', ageSeconds: null })).not.toBe('No scan yet');
  });

  test('accountsText prefers what the scan covered, then what the reader may know', () => {
    const base = normalizeWorkload(rawWorkload());
    expect(accountsText(base)).toBe('2');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null })))).toBe('All accounts');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null, accounts: ['self', '222222222222'] })))).toBe('2 entries');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null, accounts: ['self'] })))).toBe('1 entry');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null, accounts: [], accounts_visible: 4 })))).toBe('4');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null, accounts: [], accounts_all: true })))).toBe('All accounts');
    expect(accountsText(normalizeWorkload(rawWorkload({ summary: null, accounts: [] })))).toBe('-');
    expect(accountsText(null)).toBe('-');
  });

  test('partialCount: skipped for lack of time, or for a viewer carried plus never scanned', () => {
    expect(partialCount({ targetsSkipped: 7, targetsCarried: 3, targetsNeverScanned: 1 })).toBe(7);
    expect(partialCount({ targetsSkipped: 0, targetsCarried: 3, targetsNeverScanned: 1 })).toBe(4);
    expect(partialCount(null)).toBe(0);
  });
});

describe('dashboardBanners', () => {
  const dash = (snapshot, extra = {}) => normalizeWorkloadDashboard(rawDashboard({ snapshot, ...extra }));
  const ids = (dashboard, canScan = true) => dashboardBanners({ dashboard, canScan }).map((banner) => banner.id);
  const text = (dashboard, id) => dashboardBanners({ dashboard, canScan: true }).find((banner) => banner.id === id);

  test('a healthy, fresh, complete snapshot has none', () => {
    expect(ids(dash(rawSnapshot()))).toEqual([]);
    expect(dashboardBanners({ dashboard: null })).toEqual([]);
  });

  test('no scan yet, with the hint for approvers and for everyone else', () => {
    expect(dashboardBanners({ dashboard: dash(null), canScan: true })[0]).toMatchObject({ id: 'no-scan', header: 'No scan yet', type: 'info' });
    expect(dashboardBanners({ dashboard: dash(null), canScan: true })[0].text).toContain('Choose Scan now');
    expect(dashboardBanners({ dashboard: dash(null), canScan: false })[0].text).not.toContain('Scan now');
    expect(ids(dash(null))).toEqual(['no-scan']);
  });

  test('an unreadable snapshot is said so', () => {
    expect(ids(dash(null, { snapshot_unreadable: true }))).toEqual(['unreadable']);
  });

  test('no usage data, with the exact sentence', () => {
    const dashboard = dash(rawSnapshot({ health: 'NO_DATA', counts: { critical: 0, warning: 0, watch: 0, inspected: 37, trackable: 0, measured: 0 } }));
    expect(ids(dashboard)).toEqual(['no-usage-data']);
    expect(text(dashboard, 'no-usage-data').text).toBe(
      'No usage data. None of the 37 quotas in this workload publish usage data, so Multi-Account Quota Agent cannot tell how close they are to their limits. Some services expose no quota or usage data at all and need a separate solution.'
    );
  });

  test('a workload with nothing inspected says that no quotas were found, and does not claim missing usage data', () => {
    const dashboard = dash(rawSnapshot({ health: 'NO_DATA', counts: { critical: 0, warning: 0, watch: 0, inspected: 0, trackable: 0, measured: 0 } }));
    expect(ids(dashboard)).toEqual(['no-quotas']);
    expect(text(dashboard, 'no-quotas')).toMatchObject({ type: 'warning' });
    expect(text(dashboard, 'no-quotas').text).toContain('No quotas were found. The last scan found no quota for the services, accounts and Regions of this workload');
    expect(text(dashboard, 'no-quotas').text).toContain('needs a separate solution');
    expect(ids(dash(rawSnapshot()))).not.toContain('no-quotas');
  });

  test('stale: the age and the interval', () => {
    const dashboard = dash(rawSnapshot({ stale: true, age_seconds: 18000 }));
    expect(text(dashboard, 'stale').text).toBe('The last scan is 5 hours old. Scans normally run every 3 hours.');
    const noInterval = normalizeWorkloadDashboard(rawDashboard({ snapshot: rawSnapshot({ stale: true, age_seconds: 18000 }), scan: { interval_seconds: null } }));
    expect(text(noInterval, 'stale').text).toBe('The last scan is 5 hours old.');
  });

  test('partial: the count and the explanation', () => {
    const dashboard = dash(rawSnapshot({ coverage: { partial: true, targets_expected: 100, targets_skipped: 12 } }));
    expect(text(dashboard, 'partial')).toMatchObject({
      type: 'warning',
      header: 'This scan was partial: 12 accounts were not scanned.',
      text: 'The accounts it skipped show data from an earlier scan, or none. The next scan continues with them.',
    });
    expect(text(dash(rawSnapshot({ coverage: { partial: true, targets_skipped: 1 } })), 'partial').header).toBe('This scan was partial: 1 account was not scanned.');
  });

  test('scope changed', () => {
    expect(text(dash(rawSnapshot({ scope_changed: true })), 'scope-changed').text).toBe(
      'The workload changed after the last scan. The numbers describe the earlier scope. Choose Scan now or wait for the next scheduled scan.'
    );
  });

  test('restricted view names the accounts the viewer may use and never a total', () => {
    const dashboard = dash(rawSnapshot(), { view: { full: false, accounts_visible: 3 } });
    expect(text(dashboard, 'restricted').text).toBe(
      'You see 3 of the accounts in this workload. Numbers cover the accounts you can use. The trend over time is shown to people who can use every account in the workload.'
    );
  });

  test('accounts waiting for their role, and selectors without a match', () => {
    const dashboard = dash(rawSnapshot({ coverage: { targets_pending_role: 4, entries_unmatched: 2 } }));
    expect(ids(dashboard)).toEqual(['pending-role', 'unmatched']);
    expect(text(dashboard, 'pending-role').text).toBe('4 accounts are waiting for their spoke role and are not scanned yet.');
    expect(text(dashboard, 'unmatched').text).toBe('2 selectors in this workload match no account.');
    expect(text(dash(rawSnapshot({ coverage: { targets_pending_role: 1, entries_unmatched: 1 } })), 'pending-role').text).toBe('1 account is waiting for their spoke role and is not scanned yet.');
  });

  test('all of them come in the order of docs/WORKLOADS.md', () => {
    const dashboard = dash(
      rawSnapshot({
        stale: true,
        age_seconds: 90000,
        scope_changed: true,
        counts: { inspected: 10, trackable: 0 },
        coverage: { partial: true, targets_skipped: 2, targets_pending_role: 1, entries_unmatched: 1 },
      }),
      { view: { full: false, accounts_visible: 1 } }
    );
    expect(ids(dashboard)).toEqual(['no-usage-data', 'stale', 'partial', 'scope-changed', 'restricted', 'pending-role', 'unmatched']);
  });
});

describe('validateWorkload', () => {
  const valid = () => ({ name: 'Checkout', description: '', services: ['ec2'], accounts: ['*'], regions: [], allowedGroups: [], watchThresholdPct: '60' });
  const check = (patch, options) => validateWorkload({ ...valid(), ...patch }, options);

  test('a valid workload has no field errors', () => {
    expect(check({})).toEqual({ ok: true, fields: {} });
    expect(check({ accounts: ['self', '222222222222', 'o-abcde12345', 'o-abcde12345/ou-ab12-11111111'], regions: ['us-east-1'], allowedGroups: ['platform-team'], watchThresholdPct: 79 }).ok).toBe(true);
  });

  test('name: required, pattern, reserved, unique case-insensitively', () => {
    expect(check({ name: '  ' }).fields.name).toBe('Enter a name.');
    expect(check({ name: '-bad' }).fields.name).toMatch(/Start with a letter or digit/);
    expect(check({ name: 'a'.repeat(65) }).fields.name).toMatch(/1 to 64/);
    expect(check({ name: 'All Accounts' }).fields.name).toMatch(/built-in/);
    expect(check({ name: 'checkout' }, { otherNames: ['Checkout'] }).fields.name).toBe('Another workload has this name.');
    expect(check({ name: 'a'.repeat(64) }).ok).toBe(true);
    expect(check({ name: 'Pay (EU) + dev@x:1/2' }).ok).toBe(true);
  });

  test('description: 300 characters and no control characters', () => {
    expect(check({ description: 'x'.repeat(300) }).ok).toBe(true);
    expect(check({ description: 'x'.repeat(301) }).fields.description).toBeTruthy();
    expect(check({ description: 'two\nlines' }).fields.description).toBeTruthy();
  });

  test('services: 1 to 60 well-formed codes', () => {
    expect(check({ services: [] }).fields.services).toBe('Choose at least one service.');
    expect(check({ services: Array.from({ length: 60 }, (_, i) => `s${i}`) }).ok).toBe(true);
    expect(check({ services: Array.from({ length: 61 }, (_, i) => `s${i}`) }).fields.services).toMatch(/at most 60/);
    expect(check({ services: ['ec2', 'bad code'] }).fields.services).toMatch(/"bad code" is not a valid service code/);
  });

  test('accounts: 1 to 200 selectors in the grammar', () => {
    expect(check({ accounts: [] }).fields.accounts).toBeTruthy();
    expect(check({ accounts: Array.from({ length: 200 }, () => '*') }).ok).toBe(true);
    expect(check({ accounts: Array.from({ length: 201 }, () => '*') }).fields.accounts).toMatch(/at most 200/);
    ['r-ab12', 'ou-ab12-11111111', 'O-ABCDE12345', '12345', 'o-abc', 'o-abcde12345/ou-ab', 'my account'].forEach((entry) =>
      expect(check({ accounts: [entry] }).fields.accounts).toMatch(/is not an account ID/)
    );
  });

  test('regions: 30 at most, valid names', () => {
    expect(check({ regions: Array.from({ length: 30 }, () => 'us-east-1') }).ok).toBe(true);
    expect(check({ regions: Array.from({ length: 31 }, () => 'us-east-1') }).fields.regions).toMatch(/at most 30/);
    expect(check({ regions: ['mars-1'] }).fields.regions).toMatch(/not a Region name/);
  });

  test('groups: 20 at most, valid names', () => {
    expect(check({ allowedGroups: Array.from({ length: 20 }, (_, i) => `g${i}`) }).ok).toBe(true);
    expect(check({ allowedGroups: Array.from({ length: 21 }, (_, i) => `g${i}`) }).fields.allowed_groups).toMatch(/at most 20/);
    expect(check({ allowedGroups: ['bad group'] }).fields.allowed_groups).toMatch(/not a valid group name/);
  });

  test('watch level: a whole number from 50 to 79, never a boolean', () => {
    [49, 80, '49.5', 'abc', '', true, null].forEach((watchThresholdPct) => expect(check({ watchThresholdPct }).fields.watch_threshold_pct).toMatch(/whole number from 50 to 79/));
    [50, 79, '65'].forEach((watchThresholdPct) => expect(check({ watchThresholdPct }).ok).toBe(true));
  });

  test('all errors are collected, and the built-in workload checks the watch level alone', () => {
    const result = check({ name: '', services: [], accounts: [], watchThresholdPct: '10' });
    expect(Object.keys(result.fields).sort()).toEqual(['accounts', 'name', 'services', 'watch_threshold_pct']);
    expect(validateWorkload({ watchThresholdPct: '60' }, { virtual: true }).ok).toBe(true);
    expect(validateWorkload({ watchThresholdPct: '10' }, { virtual: true }).fields).toEqual({ watch_threshold_pct: expect.any(String) });
  });

  test('the limits come from the API when it sends them', () => {
    const limits = { ...DEFAULT_LIMITS, maxServices: 2, watchMax: 70 };
    expect(check({ services: ['a', 'b', 'c'] }, { limits }).fields.services).toMatch(/at most 2/);
    expect(check({ watchThresholdPct: '75' }, { limits }).fields.watch_threshold_pct).toMatch(/50 to 70/);
  });

  test('isAccountSelector', () => {
    expect(['self', '*', '222222222222', 'o-abcde12345', 'o-abcde12345/ou-ab12-11111111'].every(isAccountSelector)).toBe(true);
    expect(['', ' *', 'o-abcde12345/', null, 5].some(isAccountSelector)).toBe(false);
    expect(isAccountSelector(`o-${'a'.repeat(10)}/ou-${'a'.repeat(32)}-${'b'.repeat(32)}`)).toBe(false); // longer than 80 characters
  });
});

describe('parseServiceCodes, workloadBody and formValuesFor', () => {
  test('codes split on spaces, commas and lines, without duplicates, and invalid ones are reported', () => {
    expect(parseServiceCodes('ec2, lambda\nec2  s3;rds')).toEqual({ codes: ['ec2', 'lambda', 's3', 'rds'], invalid: [] });
    expect(parseServiceCodes('ec2 bad$code')).toEqual({ codes: ['ec2', 'bad$code'], invalid: ['bad$code'] });
    expect(parseServiceCodes('')).toEqual({ codes: [], invalid: [] });
    expect(parseServiceCodes(undefined)).toEqual({ codes: [], invalid: [] });
  });

  test('the body uses the API field names, and the built-in workload sends two fields', () => {
    const values = { name: ' Checkout ', description: ' d ', services: ['ec2'], accounts: ['*'], regions: ['us-east-1'], allowedGroups: ['g'], watchThresholdPct: '65', scanEnabled: false };
    expect(workloadBody(values)).toEqual({
      name: 'Checkout',
      description: 'd',
      services: ['ec2'],
      accounts: ['*'],
      regions: ['us-east-1'],
      allowed_groups: ['g'],
      watch_threshold_pct: 65,
      scan_enabled: false,
    });
    expect(workloadBody(values, { virtual: true })).toEqual({ scan_enabled: false, watch_threshold_pct: 65 });
  });

  test('a form starts empty for a new workload and from the workload for an edit', () => {
    expect(formValuesFor(null)).toEqual({ name: '', description: '', services: [], accounts: ['*'], regions: [], allowedGroups: [], watchThresholdPct: '60', scanEnabled: true });
    const values = formValuesFor(normalizeWorkload(rawWorkload({ regions: ['us-east-1'], allowed_groups: ['g'], scan_enabled: false })));
    expect(values).toMatchObject({ name: 'Checkout', services: ['ec2', 'lambda'], accounts: ['*'], regions: ['us-east-1'], allowedGroups: ['g'], watchThresholdPct: '60', scanEnabled: false });
    expect(normalizeWorkload(rawAllWorkload()).virtual).toBe(true);
  });
});
