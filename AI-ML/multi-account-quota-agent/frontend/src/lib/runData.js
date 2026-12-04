// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Read-only helpers for the pipeline run data contract, shared by the Dashboard and Runs pages.
// Every accessor tolerates missing data because a step object can carry error or error_type instead of its normal fields.
import {
  PIPELINE_STEPS,
  STEP_LABELS,
  countByStatus,
  formatDateTime,
  formatTime,
  numberOrNull,
  quotaStatusLabel,
  stepFailed,
  stepProblem,
} from './format';

// Fixed order. Charts build their series in this order so a status keeps the same series position, and therefore the
// same color, in every chart on the page.
export const STATUS_GROUPS = [
  { status: 'ERROR', countKey: 'critical', title: quotaStatusLabel('ERROR'), range: '90% and above' },
  { status: 'WARN', countKey: 'warning', title: quotaStatusLabel('WARN'), range: '80% to 89%' },
  { status: 'WATCH', countKey: 'watch', title: quotaStatusLabel('WATCH'), range: 'Below 80%' },
];

// One entry per step that failed or returned nothing. An empty array means every step produced data.
// A step the pipeline skipped on purpose (for example Predict when Detect found no quotas) is not a problem.
export function getStepProblems(run) {
  const steps = (run && run.steps) || {};
  return PIPELINE_STEPS.flatMap((id) => {
    const step = steps[id];
    if (stepFailed(step)) return [{ id, label: STEP_LABELS[id], text: stepProblem(step) || 'The step reported an error.' }];
    if (!step) return [{ id, label: STEP_LABELS[id], text: 'No data was returned.' }];
    return [];
  });
}

function runTimestamp(run) {
  const ts = Number(run && run.ts);
  if (Number.isFinite(ts) && ts > 0) return ts;
  const parsed = Date.parse((run && (run.completed_at || run.started_at)) || '');
  return Number.isNaN(parsed) ? null : parsed;
}

export const runKey = (run) => `${(run && run.pipeline_id) || 'run'}:${(run && run.ts) || ''}`;

export function getRunStats(run) {
  const steps = (run && run.steps) || {};
  const detect = steps.detect;
  const predict = steps.predict;
  const report = steps.report;
  const detectOk = Boolean(detect) && !stepFailed(detect);
  const predictOk = Boolean(predict) && !stepFailed(predict);
  const reportOk = Boolean(report) && !stepFailed(report);
  const quotas = detectOk && Array.isArray(detect.quotas) ? detect.quotas : [];
  // A run listed by the server whose steps are not loaded yet only has its headline numbers.
  const listed = run && run.summaryOnly ? run.summary || {} : null;
  return {
    detectOk,
    predictOk,
    reportOk,
    quotas,
    counts: countByStatus(quotas),
    found: listed ? listed.found ?? null : detectOk ? numberOrNull(detect.quotas_found) ?? quotas.length : null,
    scanned: detectOk ? numberOrNull(detect.services_scanned) : null,
    region: (detectOk && detect.region) || (run && run.config && run.config.region) || '',
    urgent: predictOk ? numberOrNull(predict.urgent_count) ?? 0 : null,
    // The severity is derived from the quotas Detect returned, so it is not shown when Detect failed.
    severity: listed ? listed.severity || null : reportOk && detectOk ? report.severity || null : null,
    time: runTimestamp(run),
  };
}

// Missing or non-numeric utilization sorts last and is left out of charts.
const utilization = (quota) => {
  const value = numberOrNull(quota && quota.utilization_pct);
  return value === null ? -Infinity : value;
};

export const hasUtilization = (quota) => utilization(quota) !== -Infinity;

function compareByUtilizationDesc(a, b) {
  const ua = utilization(a);
  const ub = utilization(b);
  if (ua !== ub) return ub > ua ? 1 : -1;
  return String((a && a.quota_name) || '').localeCompare(String((b && b.quota_name) || ''));
}

export const closestToLimit = (quotas, count) => [...quotas].sort(compareByUtilizationDesc).slice(0, count);

// Table rows need unique keys even if a response repeats a quota or leaves out its code. The index comes from the original
// array, so a row keeps its key when the table is sorted or filtered.
export const withRowKeys = (items, keyOf) => items.map((item, index) => ({ ...item, rowKey: `${keyOf(item)}#${index}` }));

// Time only for a run from today, date and time otherwise.
export function formatRunTime(ts) {
  if (!ts) return '-';
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return '-';
  return date.toDateString() === new Date().toDateString() ? formatTime(ts) : formatDateTime(ts);
}

export function formatDuration(start, end) {
  const ms = Date.parse(end) - Date.parse(start);
  if (!Number.isFinite(ms) || ms < 0) return '-';
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} seconds`;
}
