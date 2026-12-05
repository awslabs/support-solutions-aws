// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pure helpers for the Pipeline page. Nothing in this file renders React, so every function can be tested on its own.
// Labels, status types and formatting that other pages share live in lib/format.js.
import { describeFailure } from '../../lib/api';
import { asText, cleanText, formatNumber, isNumber, severityType, shortPrincipal } from '../../lib/format';

// Table rows get a stable id so that duplicate quota names can never collide as React keys.
export const withRowIds = (items) => (Array.isArray(items) ? items : []).map((item, index) => ({ ...item, rowId: String(index) }));

// ---------------------------------------------------------------------------
// Run settings
// ---------------------------------------------------------------------------
export const THRESHOLD_ERROR = 'Enter a number from 0 to 100.';
export const SERVICES_ERROR = 'Choose at least one service.';
// A run reads every selected service in every selected account and Region, and the API Gateway limit is 29 seconds.
export const SCAN_SIZE_LIMIT = 60;
export const SCAN_SIZE_WARNING =
  'This run covers many services and accounts and can pass the 29 second API Gateway limit. Choose fewer, or use Scan fleet on the Dashboard, which can keep working in the background.';
export const scanSize = (serviceCount, accountCount) => serviceCount * Math.max(1, accountCount);

export function parseThreshold(text) {
  const trimmed = String(text === null || text === undefined ? '' : text).trim();
  const value = trimmed === '' ? Number.NaN : Number(trimmed);
  if (!Number.isFinite(value) || value < 0 || value > 100) return { value: null, error: THRESHOLD_ERROR };
  return { value, error: null };
}

export const cleanServiceCodes = (services) => (Array.isArray(services) ? services : []).map((service) => String(service).trim()).filter(Boolean);

// ---------------------------------------------------------------------------
// Response handling
// ---------------------------------------------------------------------------
// apiPost resolves for any JSON body, including 4xx/5xx error bodies such as {"error": "..."} and a 200 whose
// pipeline status is "failed" or "timeout". This decides which of those the page treats as a failed request.
export function interpretResponse(status, data, correlationId = '') {
  if (!data || typeof data !== 'object' || status >= 400) {
    return { kind: 'error', message: cleanText(describeFailure(status, data, correlationId)) };
  }
  if (data.status === 'failed') {
    const name = cleanText(asText(data.error));
    const reference = correlationId ? ` Reference: ${correlationId}.` : '';
    return { kind: 'error', message: `The pipeline failed on the server${name ? ` (${name})` : ''}.${reference}` };
  }
  if (!data.steps || typeof data.steps !== 'object') {
    return { kind: 'error', message: 'The response did not contain pipeline results.' };
  }
  return { kind: data.steps.report ? 'complete' : 'partial' };
}

export function notificationTypeFor(severity) {
  if (severity === 'CRITICAL') return 'error';
  if (severity === 'WARNING') return 'warning';
  return 'success';
}

// Alert accepts success | error | warning | info, while severityType can also return "pending".
export function alertTypeFor(severity) {
  const type = severityType(severity);
  return type === 'pending' ? 'info' : type;
}

// ---------------------------------------------------------------------------
// Detected quotas
// ---------------------------------------------------------------------------
export function scannedServicesText(detect, config) {
  const scanned = detect ? detect.services_scanned : undefined;
  if (!isNumber(scanned)) return '-';
  const requested = config && Array.isArray(config.services) ? config.services.length : null;
  return requested !== null && requested !== scanned ? `${scanned} of ${requested}` : formatNumber(scanned);
}

// ---------------------------------------------------------------------------
// Exhaustion predictions
// ---------------------------------------------------------------------------
export function forecastProblem(prediction) {
  if (!prediction || !(prediction.prediction === 'error' || prediction.error_type)) return '';
  return cleanText(asText(prediction.message) || asText(prediction.error_type));
}

export function sensitivityBand(prediction) {
  const low = prediction ? prediction.days_to_exhaustion_p10 : null;
  const high = prediction ? prediction.days_to_exhaustion_p90 : null;
  return isNumber(low) && isNumber(high) ? `${formatNumber(low)} to ${formatNumber(high)} days` : '-';
}

export const formatRSquared = (value) => (isNumber(value) ? value.toFixed(2) : '-');

// ---------------------------------------------------------------------------
// Cause lookup (Diagnose)
// ---------------------------------------------------------------------------
export function topCallersText(principals, max = 3) {
  const list = Array.isArray(principals) ? principals : [];
  if (list.length === 0) return '-';
  const shown = list.slice(0, max).map((entry) => {
    const isObject = entry !== null && typeof entry === 'object';
    const name = shortPrincipal(isObject ? entry.principal : entry);
    const count = isObject && isNumber(entry.count) ? ` (${formatNumber(entry.count)})` : '';
    return `${name}${count}`;
  });
  const extra = list.length - shown.length;
  return extra > 0 ? `${shown.join(', ')} +${extra} more` : shown.join(', ');
}

