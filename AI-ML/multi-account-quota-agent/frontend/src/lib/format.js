// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Shared presentation helpers for the pipeline data contract.
export const PIPELINE_STEPS = ['detect', 'predict', 'diagnose', 'act', 'report'];
export const STEP_LABELS = { detect: 'Detect', predict: 'Predict', diagnose: 'Diagnose', act: 'Act', report: 'Report' };
export const STEP_DESCRIPTIONS = {
  detect: 'Reads quotas and the latest CloudWatch usage, keeps those at or above the threshold.',
  predict: 'Fits a line to 14 days of hourly usage for the highest-utilization quotas.',
  diagnose: 'Looks up recent CloudTrail events to list who is calling the related APIs.',
  act: 'Recommends a higher limit at 80 percent or more. Runs started here only recommend.',
  report: 'Sets the severity and writes the summary.',
};

// The demo preset: every quota above 0 percent for three quick services (only those the catalog offers are selected).
export const DEMO_PRESET = { threshold: 0, services: ['lambda', 'elasticloadbalancing', 'dynamodb'] };
export const DEFAULT_THRESHOLD = 60;

// Quota status (from Detect) and report severity -> Cloudscape StatusIndicator type.
const QUOTA_STATUS_TYPE = { ERROR: 'error', WARN: 'warning', WATCH: 'info', OK: 'success' };
const SEVERITY_TYPE = { CRITICAL: 'error', WARNING: 'warning', HEALTHY: 'success' };
export const quotaStatusType = (status) => QUOTA_STATUS_TYPE[status] || 'pending';
export const severityType = (severity) => SEVERITY_TYPE[severity] || 'pending';

export const formatPct = (n) => (n === null || n === undefined || Number.isNaN(Number(n)) ? '-' : `${Number(n).toFixed(Number(n) % 1 === 0 ? 0 : 1)}%`);
export const formatNumber = (n) => (n === null || n === undefined || Number.isNaN(Number(n)) ? '-' : Number(n).toLocaleString());
export const formatTime = (ts) => (ts ? new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '-');
// "about $0.05 (list-price estimate)". Amounts under half a cent read "under $0.01".
export function formatCostEstimate(usd) {
  if (!Number.isFinite(usd) || usd < 0) return '';
  const amount = usd < 0.005 ? 'under $0.01' : `about $${usd.toFixed(2)}`;
  return `${amount} (list-price estimate)`;
}
export const shortId = (id, n = 8) => (id ? String(id).slice(0, n) : '-');

export function countByStatus(quotas = []) {
  return {
    critical: quotas.filter((q) => q.status === 'ERROR').length,
    warning: quotas.filter((q) => q.status === 'WARN').length,
    watch: quotas.filter((q) => q.status === 'WATCH').length,
    total: quotas.length,
  };
}

export const quotaKey = (q) => `${q.service}:${q.quota_code}`;

// ---------------------------------------------------------------------------
// Text, numbers and sorting
// ---------------------------------------------------------------------------
// The value when it is a string, otherwise an empty string. Backend fields are not guaranteed to have the type the contract names.
export const asText = (value) => (typeof value === 'string' ? value : '');

// Strict: a real, finite number. Use it to decide whether a field was reported at all.
export const isNumber = (value) => typeof value === 'number' && Number.isFinite(value);

// Lenient: numeric strings count too. Null for anything that is not a usable number.
export const numberOrNull = (value) => (value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value)) ? Number(value) : null);

export const plural = (n, one, many = `${one}s`) => (Number(n) === 1 ? one : many);

// Backend prose can contain em and en dashes. Everything the UI shows uses a plain hyphen instead.
export const cleanText = (value) => (value === null || value === undefined ? '' : String(value)).replace(/\s*[\u2013\u2014]\s*/g, ' - ');

// "increase_recommended" becomes "Increase recommended".
export function humanize(value) {
  const text = String(value === null || value === undefined ? '' : value)
    .replace(/_/g, ' ')
    .trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : '-';
}

export function compareValues(a, b) {
  if (a === b) return 0;
  return a < b ? -1 : 1;
}

// Builds a table sortingComparator from a function that picks the value to compare.
export const compareBy = (pick) => (a, b) => compareValues(pick(a), pick(b));
export const compareText = (pick) => (a, b) => String(pick(a) || '').localeCompare(String(pick(b) || ''));

export function formatDateTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '-';
  return date.toLocaleString([], { dateStyle: 'medium', timeStyle: 'medium' });
}

// ---------------------------------------------------------------------------
// Severity and quota status
// ---------------------------------------------------------------------------
const SEVERITY_LABEL = { CRITICAL: 'Critical', WARNING: 'Warning', HEALTHY: 'Healthy' };
const SEVERITY_RANK = { CRITICAL: 3, WARNING: 2, HEALTHY: 1 };
export const severityLabel = (severity) => SEVERITY_LABEL[severity] || (severity ? humanize(severity) : 'Not available');
export const severityRank = (severity) => SEVERITY_RANK[severity] || 0;

// Sorting ascending puts the most severe quota first.
const QUOTA_STATUS_LABEL = { ERROR: 'Critical', WARN: 'Warning', WATCH: 'Watch', OK: 'OK' };
const QUOTA_STATUS_RANK = { ERROR: 0, WARN: 1, WATCH: 2, OK: 3 };
export const quotaStatusLabel = (status) => QUOTA_STATUS_LABEL[status] || (status ? humanize(status) : 'Unknown');
export const quotaStatusRank = (status) => QUOTA_STATUS_RANK[status] ?? 4;

// ---------------------------------------------------------------------------
// Step state (Pipeline steps overview and the Runs steps tab)
// ---------------------------------------------------------------------------
export const stepFailed = (step) => Boolean(step && typeof step === 'object' && (step.error || step.error_type));

// The readable reason a step failed, or an empty string.
export function stepProblem(step) {
  if (!step) return '';
  const error = step.error;
  let detail = '';
  if (asText(step.message)) {
    detail = step.message;
  } else if (typeof error === 'string') {
    detail = error;
  } else if (error && typeof error === 'object') {
    detail = asText(error.message) || asText(error.error_type);
  }
  const type = asText(step.error_type);
  const text = type && detail && detail !== type ? `${type}: ${detail}` : detail || type;
  return cleanText(text);
}

// status is a StatusIndicator type. note is extra text for anything unusual: a failed, skipped or missing step.
export function getStepState(result, key, running) {
  if (running) return { status: 'pending', label: 'Pending' };
  if (!result) return { status: 'not-started', label: 'Not started' };
  const step = result.steps ? result.steps[key] : undefined;
  if (!step) return { status: 'stopped', label: 'Not run', note: 'Not run', noteColor: 'text-status-inactive' };
  if (stepFailed(step)) {
    const problem = stepProblem(step);
    return { status: 'error', label: 'Failed', note: problem ? `Failed: ${problem}` : 'Failed', noteColor: 'text-status-error' };
  }
  if (step.skipped) {
    const reason = cleanText(asText(step.reason));
    return { status: 'stopped', label: 'Skipped', note: reason ? `Skipped: ${reason}` : 'Skipped', noteColor: 'text-status-inactive' };
  }
  return { status: 'success', label: 'Complete' };
}

// A Detect error is an object with service, quota_code, error_type and message.
export function detectErrorText(error) {
  if (typeof error === 'string') return cleanText(error);
  if (!error || typeof error !== 'object') return '';
  const where = [asText(error.service), asText(error.quota_code) ? `(${error.quota_code})` : ''].filter(Boolean).join(' ');
  const what = [asText(error.error_type), cleanText(asText(error.message))].filter(Boolean).join(' - ');
  return [where, what].filter(Boolean).join(': ') || 'Unknown error';
}

// ---------------------------------------------------------------------------
// Exhaustion forecast
// ---------------------------------------------------------------------------
export const URGENT_DAYS = 14;
export const SOON_DAYS = 30;
const FORECAST_FAILURES = ['insufficient_data', 'no_usage_metric', 'error'];

export function forecastUnavailable(prediction) {
  if (!prediction) return true;
  return Boolean(prediction.error_type) || FORECAST_FAILURES.includes(prediction.prediction) || prediction.confidence === 'none';
}

export const formatDays = (days) => (days === 1 ? '1 day' : `${formatNumber(days)} days`);

// null means the fit found no growth, so "Safe" is only right when a forecast exists. A failed forecast is
// "No forecast", and a rising quota that is already at its limit has no positive days left to report.
export function exhaustionIndicator(prediction) {
  const days = prediction ? prediction.days_to_exhaustion : null;
  if (isNumber(days)) {
    let type = 'success';
    if (days < URGENT_DAYS) type = 'error';
    else if (days < SOON_DAYS) type = 'warning';
    return { type, label: formatDays(days) };
  }
  if (forecastUnavailable(prediction)) return { type: 'pending', label: 'No forecast' };
  if (prediction.trend === 'increasing' && isNumber(prediction.utilization_pct) && prediction.utilization_pct >= 100) {
    return { type: 'error', label: 'At limit' };
  }
  return { type: 'success', label: 'Safe' };
}

export const daysSortValue = (prediction) => (prediction && isNumber(prediction.days_to_exhaustion) ? prediction.days_to_exhaustion : Number.POSITIVE_INFINITY);

export function trendLabel(prediction) {
  const raw = prediction ? prediction.trend || prediction.prediction : '';
  if (!raw) return '-';
  if (raw === 'error') return 'Forecast error';
  if (raw === 'stable_or_decreasing') return 'Stable or decreasing';
  return humanize(raw);
}

export const confidenceLabel = (confidence) => (confidence ? humanize(confidence) : '-');

// ---------------------------------------------------------------------------
// Cause lookup (Diagnose)
// ---------------------------------------------------------------------------
// CloudTrail usernames are already short. If a full ARN arrives, keep the part after the resource type:
// arn:aws:sts::123456789012:assumed-role/deploy-role/ci becomes deploy-role/ci.
export function shortPrincipal(principal) {
  const text = String(principal === null || principal === undefined ? '' : principal).trim();
  if (!text) return 'unknown';
  if (!text.startsWith('arn:')) return text;
  const resource = text.split(':').slice(5).join(':');
  const parts = resource.split('/');
  return (parts.length > 1 ? parts.slice(1).join('/') : resource) || text;
}

// The backend still writes "No recent API activity" when every CloudTrail lookup failed, so failed lookups are called out.
// Returns null when none failed, otherwise { summary, detail } with the error types in detail (empty when unknown).
export function lookupProblem(diagnosis) {
  const errors = diagnosis && Array.isArray(diagnosis.errors) ? diagnosis.errors : [];
  if (errors.length === 0) return null;
  const types = [...new Set(errors.map((error) => (error && typeof error === 'object' ? asText(error.error_type) : '')).filter(Boolean))];
  return { summary: `${errors.length} CloudTrail ${plural(errors.length, 'lookup')} failed`, detail: types.join(', ') };
}

// related_events holds at most 8 calls, while top_principals counts every call found for the five busiest callers.
// The larger of the two is the best available total of the calls behind one quota.
export function relatedCallCount(diagnosis) {
  if (!diagnosis) return 0;
  const listed = Array.isArray(diagnosis.related_events) ? diagnosis.related_events.length : 0;
  const counted = Array.isArray(diagnosis.top_principals)
    ? diagnosis.top_principals.reduce((sum, entry) => sum + (entry && isNumber(entry.count) ? entry.count : 0), 0)
    : 0;
  return Math.max(listed, counted);
}

// The pipeline writes { event_name, user, time } for each call. The names in the right-hand column are accepted too.
export const eventUser = (event) => asText(event && (event.user || event.username));
export const eventTime = (event) => (event && (event.time || event.event_time)) || '';

// ---------------------------------------------------------------------------
// Recommended actions (Act)
// ---------------------------------------------------------------------------
// The backend names come first (manual_review_needed, increase_failed); the shorter names are accepted too.
const ACTION_STATUS_TYPE = {
  increase_recommended: 'info',
  increase_requested: 'success',
  already_pending: 'pending',
  manual_review_needed: 'warning',
  manual_review: 'warning',
  increase_failed: 'error',
  failed: 'error',
};
const MANUAL_REVIEW_ACTIONS = ['manual_review_needed', 'manual_review'];

export const actionStatusType = (action) => ACTION_STATUS_TYPE[action] || 'info';
export const actionLabel = (action) => humanize(action);

export function actionDetails(item) {
  if (!item) return '-';
  if (isNumber(item.recommended_limit)) {
    const suggestion = `Suggested limit ${formatNumber(item.recommended_limit)}`;
    return isNumber(item.current_limit) ? `${suggestion} (current ${formatNumber(item.current_limit)})` : suggestion;
  }
  if (isNumber(item.requested_limit)) return `Requested limit ${formatNumber(item.requested_limit)}`;
  const text = asText(item.reason) || asText(item.error);
  return text ? cleanText(text) : '-';
}

export function actionSummary(act) {
  const actions = act && Array.isArray(act.actions) ? act.actions : [];
  const count = (value) => (isNumber(value) ? value : 0);
  const manual = actions.filter((item) => item && MANUAL_REVIEW_ACTIONS.includes(item.action)).length;
  return [
    `${count(act && act.actions_recommended)} recommended`,
    `${count(act && act.actions_skipped_pending)} already pending`,
    `${manual} manual review`,
    `${count(act && act.actions_failed)} failed`,
    `${count(act && act.actions_taken)} requested`,
  ].join(', ');
}
