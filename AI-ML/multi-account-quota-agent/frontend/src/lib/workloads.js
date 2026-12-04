// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pure helpers for workloads: normalizing API data, validating a workload before it is saved, and turning a snapshot into
// the objects the existing dashboard components read. Nothing here touches React.
//
// The normalizers are the contract of lib/endpoints.js: every workload fetcher resolves their output. A workload is a saved
// scope of services, accounts and Regions with its own dashboard.
import { isRegionName } from './accounts';
import { asText, formatDateTime, formatNumber, numberOrNull, plural } from './format';

const objectOrNull = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : null);
const arrayOf = (value) => (Array.isArray(value) ? value : []);
const textList = (value) => arrayOf(value).filter((item) => typeof item === 'string' && item.trim()).map((item) => item.trim());
const count = (value) => {
  const n = numberOrNull(value);
  return n === null ? 0 : n;
};

export const ALL_WORKLOAD_ID = 'all';

// The limits of workloads/models.py. The API sends them with GET /workloads; these values are used until it has.
export const DEFAULT_LIMITS = Object.freeze({
  maxWorkloads: 50,
  maxServices: 60,
  maxAccountEntries: 200,
  maxRegions: 30,
  maxGroups: 20,
  watchMin: 50,
  watchMax: 79,
});
export const DEFAULT_WATCH_PCT = 60;

function normalizeLimits(raw) {
  const data = objectOrNull(raw) || {};
  const pick = (key, fallback) => numberOrNull(data[key]) ?? fallback;
  return {
    maxWorkloads: pick('max_workloads', DEFAULT_LIMITS.maxWorkloads),
    maxServices: pick('max_services', DEFAULT_LIMITS.maxServices),
    maxAccountEntries: pick('max_account_entries', DEFAULT_LIMITS.maxAccountEntries),
    maxRegions: pick('max_regions', DEFAULT_LIMITS.maxRegions),
    maxGroups: pick('max_groups', DEFAULT_LIMITS.maxGroups),
    watchMin: pick('watch_min', DEFAULT_LIMITS.watchMin),
    watchMax: pick('watch_max', DEFAULT_LIMITS.watchMax),
  };
}

// Times arrive as ISO strings or epoch numbers (seconds, or milliseconds when large). Null for anything else.
export function toMillis(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return value > 1e11 ? value : value * 1000;
  if (typeof value === 'string' && value.trim()) {
    const parsed = Date.parse(value);
    return Number.isNaN(parsed) ? null : parsed;
  }
  return null;
}
const isoOrEmpty = (value) => {
  const millis = toMillis(value);
  return millis === null ? '' : new Date(millis).toISOString();
};

// ---------------------------------------------------------------------------
// Health
// ---------------------------------------------------------------------------
export const HEALTH_LABEL = { CRITICAL: 'Critical', WARNING: 'Warning', HEALTHY: 'Healthy', NO_DATA: 'No data' };
const HEALTH_TYPE = { CRITICAL: 'error', WARNING: 'warning', HEALTHY: 'success', NO_DATA: 'pending' };
const HEALTH_RANK = { CRITICAL: 3, WARNING: 2, HEALTHY: 1, NO_DATA: 0 };

export const normalizeHealth = (value) => {
  const health = asText(value).toUpperCase();
  return HEALTH_LABEL[health] ? health : 'NO_DATA';
};
export const healthLabel = (health) => HEALTH_LABEL[normalizeHealth(health)];
export const healthType = (health) => HEALTH_TYPE[normalizeHealth(health)];
export const healthRank = (health) => HEALTH_RANK[normalizeHealth(health)];
export const needsAttention = (summary) => Boolean(summary) && ['CRITICAL', 'WARNING'].includes(summary.health);

// ---------------------------------------------------------------------------
// Summary, workload and list
// ---------------------------------------------------------------------------
const normalizeCounts = (raw) => {
  const data = objectOrNull(raw) || {};
  return {
    critical: count(data.critical),
    warning: count(data.warning),
    watch: count(data.watch),
    inspected: count(data.inspected),
    trackable: count(data.trackable),
    measured: count(data.measured),
    metricQueries: count(data.metric_queries),
  };
};

// A viewer receives a reduced coverage object (partial, targets_expected, targets_carried, targets_never_scanned): missing keys are 0.
function normalizeCoverage(raw) {
  const data = objectOrNull(raw) || {};
  return {
    partial: Boolean(data.partial),
    targetsExpected: count(data.targets_expected),
    targetsComplete: count(data.targets_complete),
    targetsSkipped: count(data.targets_skipped),
    targetsCarried: count(data.targets_carried),
    targetsNeverScanned: count(data.targets_never_scanned),
    targetsFailed: count(data.targets_failed),
    targetsPendingRole: count(data.targets_pending_role),
    targetsNoRegion: count(data.targets_no_region),
    entriesUnmatched: count(data.entries_unmatched),
    unitsTotal: count(data.units_total),
    unitsError: count(data.units_error),
    unitsSkipped: count(data.units_skipped),
    unitsUnreachable: count(data.units_unreachable),
    errors: count(data.errors),
  };
}

// How many accounts a partial scan did not scan: the targets it skipped for lack of time; for a viewer, whose coverage is
// recomputed from their own accounts, the ones that show earlier data or none.
export function partialCount(coverage) {
  if (!coverage) return 0;
  return coverage.targetsSkipped > 0 ? coverage.targetsSkipped : coverage.targetsCarried + coverage.targetsNeverScanned;
}

function normalizeClosest(raw) {
  const data = objectOrNull(raw);
  if (!data) return null;
  return {
    accountId: asText(data.account_id),
    service: asText(data.service),
    quotaName: asText(data.quota_name),
    utilizationPct: numberOrNull(data.utilization_pct),
  };
}

// Summary of the list: { health, counts, max_utilization_pct, closest|null, scanned_at, age_seconds, stale, scope_changed, coverage, restricted }.
export function normalizeSummary(raw) {
  const data = objectOrNull(raw);
  if (!data) return null;
  return {
    health: normalizeHealth(data.health),
    counts: normalizeCounts(data.counts),
    maxUtilizationPct: numberOrNull(data.max_utilization_pct),
    closest: normalizeClosest(data.closest),
    scannedAt: isoOrEmpty(data.scanned_at),
    ageSeconds: numberOrNull(data.age_seconds),
    stale: Boolean(data.stale),
    scopeChanged: Boolean(data.scope_changed),
    coverage: normalizeCoverage(data.coverage),
    restricted: Boolean(data.restricted),
  };
}

// One workload of the API, or null when it has no id. `raw` stays for callers that need a field not mapped here.
export function normalizeWorkload(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const workloadId = asText(raw.workload_id).trim();
  if (!workloadId) return null;
  return {
    workloadId,
    name: asText(raw.name).trim() || workloadId,
    description: asText(raw.description),
    virtual: Boolean(raw.virtual),
    services: textList(raw.services),
    accounts: textList(raw.accounts),
    regions: textList(raw.regions),
    allowedGroups: textList(raw.allowed_groups),
    watchThresholdPct: numberOrNull(raw.watch_threshold_pct) ?? DEFAULT_WATCH_PCT,
    scanEnabled: raw.scan_enabled !== false,
    revision: numberOrNull(raw.revision) ?? 0,
    createdAt: asText(raw.created_at),
    createdBy: asText(raw.created_by),
    updatedAt: asText(raw.updated_at),
    updatedBy: asText(raw.updated_by),
    // Only a viewer gets these two, in place of the account list: how many accounts of the workload they may use, and whether it covers all.
    accountsVisible: numberOrNull(raw.accounts_visible),
    accountsAll: raw.accounts_all === true,
    summary: normalizeSummary(raw.summary),
    raw,
  };
}

// GET /workloads answers { workloads, limits, scan }; scan is null when the schedule is unknown. An approver also gets the
// numbers of the last full scan (last_scan_truncated and the targets_ counts); a viewer gets none of them, so they are null.
export function normalizeWorkloadList(data) {
  const raw = data && typeof data === 'object' ? data : {};
  const scan = objectOrNull(raw.scan);
  return {
    workloads: arrayOf(raw.workloads).map(normalizeWorkload).filter(Boolean),
    limits: normalizeLimits(raw.limits),
    scan: scan
      ? {
          schedule: asText(scan.schedule),
          intervalSeconds: numberOrNull(scan.interval_seconds),
          lastScanAt: isoOrEmpty(scan.last_scan_at),
          lastScanTruncated: typeof scan.last_scan_truncated === 'boolean' ? scan.last_scan_truncated : null,
          targetsPlanned: numberOrNull(scan.targets_planned),
          targetsSkipped: numberOrNull(scan.targets_skipped),
          targetsUnreachable: numberOrNull(scan.targets_unreachable),
        }
      : null,
  };
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------
const SNAPSHOT_STATUS = ['ERROR', 'WARN', 'WATCH'];

// Rows keep the API field names (service, quota_name, utilization_pct, status ...): they are what the quota charts and tables read.
function normalizeRow(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const status = asText(raw.status).toUpperCase();
  return { ...raw, status: SNAPSHOT_STATUS.includes(status) ? status : 'WATCH', utilization_pct: numberOrNull(raw.utilization_pct) };
}

function normalizeAccountEntry(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const accountId = asText(raw.account_id).trim() || (typeof raw.account_id === 'number' ? String(raw.account_id) : '');
  if (!accountId) return null;
  return {
    accountId,
    alias: asText(raw.alias).trim(),
    critical: count(raw.critical),
    warning: count(raw.warning),
    watch: count(raw.watch),
    inspected: count(raw.inspected),
    trackable: count(raw.trackable),
    measured: count(raw.measured),
    queries: count(raw.queries),
    maxPct: numberOrNull(raw.max_pct),
    errors: count(raw.errors),
    scannedAt: isoOrEmpty(raw.scanned_at),
    stale: Boolean(raw.stale),
  };
}

function normalizeServiceEntry(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const service = asText(raw.service).trim();
  if (!service) return null;
  return {
    service,
    critical: count(raw.critical),
    warning: count(raw.warning),
    watch: count(raw.watch),
    inspected: count(raw.inspected),
    trackable: count(raw.trackable),
    measured: count(raw.measured),
    errors: count(raw.errors),
    accounts: count(raw.accounts),
  };
}

function normalizeCost(raw) {
  const data = objectOrNull(raw);
  if (!data) return null;
  return {
    metricQueriesPerScan: count(data.metric_queries_per_scan),
    scansPerMonth: numberOrNull(data.scans_per_month),
    usdPerMonth: numberOrNull(data.usd_per_month),
    basis: asText(data.basis) || 'modelled',
  };
}

function normalizeSnapshot(raw) {
  const data = objectOrNull(raw);
  if (!data) return null;
  return {
    scanId: asText(data.scan_id),
    scannedAt: isoOrEmpty(data.scanned_at),
    ageSeconds: numberOrNull(data.age_seconds),
    stale: Boolean(data.stale),
    mode: asText(data.mode),
    configRevision: numberOrNull(data.config_revision),
    scopeChanged: Boolean(data.scope_changed),
    health: normalizeHealth(data.health),
    counts: normalizeCounts(data.counts),
    maxUtilizationPct: numberOrNull(data.max_utilization_pct),
    coverage: normalizeCoverage(data.coverage),
    cost: normalizeCost(data.cost),
    rows: arrayOf(data.rows).map(normalizeRow).filter(Boolean),
    rowsTotal: numberOrNull(data.rows_total) ?? arrayOf(data.rows).length,
    byAccount: arrayOf(data.by_account).map(normalizeAccountEntry).filter(Boolean),
    byAccountTotal: numberOrNull(data.by_account_total) ?? arrayOf(data.by_account).length,
    // null for a viewer who cannot use every account of the workload.
    byService: Array.isArray(data.by_service) ? data.by_service.map(normalizeServiceEntry).filter(Boolean) : null,
    errors: arrayOf(data.errors)
      .filter((error) => error && typeof error === 'object')
      .map((error) => ({ accountId: asText(error.account_id), region: asText(error.region), service: asText(error.service), code: asText(error.code), kind: asText(error.kind) })),
  };
}

function normalizeTrend(raw) {
  if (!Array.isArray(raw)) return null;
  return raw
    .map((point) => {
      if (!point || typeof point !== 'object') return null;
      const time = toMillis(point.ts);
      if (time === null) return null;
      return {
        time,
        counts: { critical: count(point.critical), warning: count(point.warning), watch: count(point.watch) },
        maxUtilizationPct: numberOrNull(point.max_utilization_pct),
        partial: Boolean(point.partial),
      };
    })
    .filter(Boolean);
}

// GET /workloads/{id}/dashboard answers { workload, view, snapshot, trend, trend_restricted, scan, snapshot_unreadable? }.
export function normalizeWorkloadDashboard(data) {
  const raw = data && typeof data === 'object' ? data : {};
  const view = objectOrNull(raw.view);
  return {
    workload: normalizeWorkload(raw.workload),
    view: view ? { full: view.full === true, accountsVisible: numberOrNull(view.accounts_visible) ?? 0 } : null,
    snapshot: normalizeSnapshot(raw.snapshot),
    snapshotUnreadable: raw.snapshot_unreadable === true,
    trend: normalizeTrend(raw.trend),
    trendRestricted: Boolean(raw.trend_restricted),
    scanIntervalSeconds: numberOrNull(raw.scan && raw.scan.interval_seconds),
  };
}

const SEVERITY_OF_HEALTH = { CRITICAL: 'CRITICAL', WARNING: 'WARNING', HEALTHY: 'HEALTHY' };

// The object getRunStats (lib/runData.js) returns for a pipeline run, built from a snapshot, so QuotaUtilizationChart,
// StatusDistributionChart and ClosestQuotasTable are reused unchanged. The counts are the snapshot's exact counts, not counts of
// the rows, because the rows are capped.
export function statsFromSnapshot(snapshot) {
  const counts = (snapshot && snapshot.counts) || normalizeCounts(null);
  const ok = Boolean(snapshot);
  return {
    detectOk: ok,
    predictOk: false,
    reportOk: false,
    quotas: ok ? snapshot.rows : [],
    counts: { critical: counts.critical, warning: counts.warning, watch: counts.watch, total: counts.critical + counts.warning + counts.watch },
    found: ok ? counts.critical + counts.warning + counts.watch : null,
    scanned: null,
    region: '',
    urgent: null,
    severity: ok ? SEVERITY_OF_HEALTH[snapshot.health] || null : null,
    time: ok ? toMillis(snapshot.scannedAt) : null,
  };
}

// ---------------------------------------------------------------------------
// Words
// ---------------------------------------------------------------------------
// "5 minutes", "3 hours", "2 days": a duration for a sentence such as "The last scan is {age} old."
export function ageText(seconds) {
  const value = numberOrNull(seconds);
  if (value === null || value < 0) return '';
  if (value < 60) return 'under a minute';
  const unit = (n, name) => `${formatNumber(n)} ${plural(n, name)}`;
  if (value < 3600) return unit(Math.floor(value / 60), 'minute');
  if (value < 86400) return unit(Math.floor(value / 3600), 'hour');
  return unit(Math.floor(value / 86400), 'day');
}

// "5 hours ago", or "Just now" under a minute; empty when the age is not known.
export function agoText(seconds) {
  const age = ageText(seconds);
  if (!age) return '';
  return age === 'under a minute' ? 'Just now' : `${age} ago`;
}

// The age of the scan, the date and time when only the time is known, "No scan yet" before the first scan.
export function lastScanText(summary) {
  if (!summary || !summary.scannedAt) return 'No scan yet';
  return agoText(summary.ageSeconds) || formatDateTime(summary.scannedAt);
}

// What the Accounts column shows. A scanned workload knows how many accounts it covers (for a viewer, how many of their own);
// before the first scan an approver sees the number of entries, a viewer the number of accounts they may use.
export function accountsText(workload) {
  if (!workload) return '-';
  const expected = workload.summary ? workload.summary.coverage.targetsExpected : 0;
  if (expected > 0) return formatNumber(expected);
  if (workload.accountsAll || workload.accounts.includes('*')) return 'All accounts';
  if (workload.accountsVisible !== null) return formatNumber(workload.accountsVisible);
  if (workload.accounts.length > 0) return `${formatNumber(workload.accounts.length)} ${plural(workload.accounts.length, 'entry', 'entries')}`;
  return '-';
}

// ---------------------------------------------------------------------------
// Banners of the workload dashboard, in the order of docs/WORKLOADS.md (section 6)
// ---------------------------------------------------------------------------
// Each banner is { id, type, header?, text } and `text` is the sentence the console shows. `canScan` says whether the reader can
// start a scan, which changes the hint of the first banner.
export function dashboardBanners({ dashboard, canScan = false }) {
  const banners = [];
  if (!dashboard) return banners;
  const { snapshot, view, snapshotUnreadable, scanIntervalSeconds } = dashboard;
  if (!snapshot) {
    if (snapshotUnreadable) {
      banners.push({
        id: 'unreadable',
        type: 'warning',
        header: 'The last scan cannot be shown',
        text: canScan ? 'Choose Scan now or wait for the next scheduled scan.' : 'The next scheduled scan replaces it.',
      });
    } else {
      banners.push({
        id: 'no-scan',
        type: 'info',
        header: 'No scan yet',
        text: canScan ? 'The scheduled scan fills this dashboard. Choose Scan now to start one.' : 'The scheduled scan fills this dashboard.',
      });
    }
    return banners;
  }
  const { counts, coverage } = snapshot;
  if (counts.trackable === 0 && counts.inspected > 0) {
    banners.push({
      id: 'no-usage-data',
      type: 'warning',
      text: `No usage data. None of the ${formatNumber(counts.inspected)} quotas in this workload publish usage data, so Multi-Account Quota Agent cannot tell how close they are to their limits. Some services expose no quota or usage data at all and need a separate solution.`,
    });
  }
  if (counts.inspected === 0) {
    banners.push({
      id: 'no-quotas',
      type: 'warning',
      text: 'No quotas were found. The last scan found no quota for the services, accounts and Regions of this workload, so there is nothing to measure. A service that lists no quotas needs a separate solution; the scan coverage below lists accounts or Regions that could not be read.',
    });
  }
  if (snapshot.stale) {
    const age = ageText(snapshot.ageSeconds);
    const every = ageText(scanIntervalSeconds);
    banners.push({
      id: 'stale',
      type: 'warning',
      text: `The last scan is ${age || 'old'}${age ? ' old' : ''}.${every ? ` Scans normally run every ${every}.` : ''}`,
    });
  }
  if (coverage.partial) {
    const skipped = partialCount(coverage);
    banners.push({
      id: 'partial',
      type: 'warning',
      header: `This scan was partial: ${formatNumber(skipped)} ${plural(skipped, 'account')} ${skipped === 1 ? 'was' : 'were'} not scanned.`,
      text: 'The accounts it skipped show data from an earlier scan, or none. The next scan continues with them.',
    });
  }
  if (snapshot.scopeChanged) {
    banners.push({
      id: 'scope-changed',
      type: 'info',
      text: 'The workload changed after the last scan. The numbers describe the earlier scope. Choose Scan now or wait for the next scheduled scan.',
    });
  }
  if (view && !view.full) {
    banners.push({
      id: 'restricted',
      type: 'info',
      text: `You see ${formatNumber(view.accountsVisible)} of the accounts in this workload. Numbers cover the accounts you can use. The trend over time is shown to people who can use every account in the workload.`,
    });
  }
  if (coverage.targetsPendingRole > 0) {
    const n = coverage.targetsPendingRole;
    banners.push({
      id: 'pending-role',
      type: 'info',
      text: `${formatNumber(n)} ${plural(n, 'account')} ${n === 1 ? 'is' : 'are'} waiting for their spoke role and ${n === 1 ? 'is' : 'are'} not scanned yet.`,
    });
  }
  if (coverage.entriesUnmatched > 0) {
    const n = coverage.entriesUnmatched;
    banners.push({
      id: 'unmatched',
      type: 'info',
      text: `${formatNumber(n)} ${plural(n, 'selector')} in this workload ${n === 1 ? 'matches' : 'match'} no account.`,
    });
  }
  return banners;
}

// ---------------------------------------------------------------------------
// Validation of a workload before it is saved (the server checks again; this only saves a round trip)
// ---------------------------------------------------------------------------
export const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 _.@:/()+-]{0,63}$/;
const SERVICE_CODE = /^[A-Za-z0-9_.-]{1,64}$/;
const GROUP_PATTERN = /^[\w+=,.@-]{1,128}$/;
// Account selectors: the hub, a 12-digit id, all, an organization, an organization unit path.
const SELECTOR = /^(?:self|\*|\d{12}|o-[a-z0-9]{10,32}(?:\/ou-[0-9a-z]{4,32}-[a-z0-9]{8,32})?)$/;
export const isAccountSelector = (value) => typeof value === 'string' && value.length <= 80 && SELECTOR.test(value);
// eslint-disable-next-line no-control-regex
const CONTROL_CHARACTER = /[\u0000-\u001f]/;

const reserved = (name) => name.trim().toLowerCase() === 'all accounts';

// values = { name, description, services, accounts, regions, allowedGroups, watchThresholdPct }; others = names of the other
// custom workloads. Returns { ok, fields } where fields maps an API field name to a message (all errors collected).
// For the `all` workload only the watch level is checked.
export function validateWorkload(values, { limits = DEFAULT_LIMITS, otherNames = [], virtual = false } = {}) {
  const fields = {};
  const data = values || {};
  const watch = typeof data.watchThresholdPct === 'string' && data.watchThresholdPct.trim() !== '' ? Number(data.watchThresholdPct) : data.watchThresholdPct;
  if (typeof watch === 'boolean' || !Number.isInteger(watch) || watch < limits.watchMin || watch > limits.watchMax) {
    fields.watch_threshold_pct = `Enter a whole number from ${limits.watchMin} to ${limits.watchMax}.`;
  }
  if (virtual) return { ok: Object.keys(fields).length === 0, fields };

  const name = asText(data.name).trim();
  if (!name) fields.name = 'Enter a name.';
  else if (!NAME_PATTERN.test(name)) fields.name = 'Use 1 to 64 characters: letters, digits, spaces and _ . @ : / ( ) + -. Start with a letter or digit.';
  else if (reserved(name)) fields.name = 'This name is used by the built-in workload. Choose another name.';
  else if (otherNames.some((other) => asText(other).trim().toLowerCase() === name.toLowerCase())) fields.name = 'Another workload has this name.';

  const description = asText(data.description);
  if (description.length > 300) fields.description = 'Use at most 300 characters.';
  else if (CONTROL_CHARACTER.test(description)) fields.description = 'Remove the line breaks and control characters.';

  const services = arrayOf(data.services);
  const badService = services.find((code) => !SERVICE_CODE.test(code));
  if (services.length === 0) fields.services = 'Choose at least one service.';
  else if (services.length > limits.maxServices) fields.services = `Choose at most ${limits.maxServices} services.`;
  else if (badService !== undefined) fields.services = `"${badService}" is not a valid service code. Use letters, digits, dots, hyphens and underscores.`;

  const accounts = arrayOf(data.accounts);
  const badAccount = accounts.find((entry) => !isAccountSelector(entry));
  if (accounts.length === 0) fields.accounts = 'Choose which accounts the workload covers.';
  else if (accounts.length > limits.maxAccountEntries) fields.accounts = `Use at most ${limits.maxAccountEntries} entries.`;
  else if (badAccount !== undefined) fields.accounts = `"${badAccount}" is not an account ID, an organization ID (o-...) or an OU path (o-.../ou-...).`;

  const regions = arrayOf(data.regions);
  const badRegion = regions.find((region) => !isRegionName(region));
  if (regions.length > limits.maxRegions) fields.regions = `Use at most ${limits.maxRegions} Regions.`;
  else if (badRegion !== undefined) fields.regions = `"${badRegion}" is not a Region name such as us-east-1.`;

  const groups = arrayOf(data.allowedGroups);
  const badGroup = groups.find((group) => !GROUP_PATTERN.test(group));
  if (groups.length > limits.maxGroups) fields.allowed_groups = `Use at most ${limits.maxGroups} groups.`;
  else if (badGroup !== undefined) fields.allowed_groups = `"${badGroup}" is not a valid group name.`;

  return { ok: Object.keys(fields).length === 0, fields };
}

// Text typed or pasted into the service field: codes separated by spaces, commas or line breaks, without duplicates.
export function parseServiceCodes(text) {
  const codes = [...new Set(String(text || '').split(/[\s,;]+/).map((code) => code.trim()).filter(Boolean))];
  return { codes, invalid: codes.filter((code) => !SERVICE_CODE.test(code)) };
}

// The body of POST and PUT /workloads, in the API field names. `revision` is added for an update by the caller.
export function workloadBody(values, { virtual = false } = {}) {
  const watch = Number(values.watchThresholdPct);
  if (virtual) return { scan_enabled: Boolean(values.scanEnabled), watch_threshold_pct: watch };
  return {
    name: asText(values.name).trim(),
    description: asText(values.description).trim(),
    services: arrayOf(values.services),
    accounts: arrayOf(values.accounts),
    regions: arrayOf(values.regions),
    allowed_groups: arrayOf(values.allowedGroups),
    watch_threshold_pct: watch,
    scan_enabled: Boolean(values.scanEnabled),
  };
}

// The values a form starts from for an existing workload, or for a new one.
export function formValuesFor(workload) {
  // A new workload covers every account the user can scan until another scope is chosen.
  if (!workload) return { name: '', description: '', services: [], accounts: ['*'], regions: [], allowedGroups: [], watchThresholdPct: String(DEFAULT_WATCH_PCT), scanEnabled: true };
  return {
    name: workload.name,
    description: workload.description,
    services: [...workload.services],
    accounts: [...workload.accounts],
    regions: [...workload.regions],
    allowedGroups: [...workload.allowedGroups],
    watchThresholdPct: String(workload.watchThresholdPct),
    scanEnabled: workload.scanEnabled,
  };
}
