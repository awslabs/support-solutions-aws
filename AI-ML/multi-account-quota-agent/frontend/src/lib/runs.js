// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pipeline runs stored on the server (GET /pipeline/runs and GET /pipeline/status), turned into the shapes the Runs page uses.
import { asText, numberOrNull } from './format';

const toMillis = (...values) => {
  for (const value of values) {
    const parsed = typeof value === 'number' ? value * (value < 1e12 ? 1000 : 1) : Date.parse(value || '');
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  return null;
};

// A list entry from GET /pipeline/runs. The API answers { runs: [...] } with flat summaries:
// { pipeline_id, correlation_id, status, severity, services, quotas_found, accounts, regions, started_at, completed_at, ts }.
// An audit event of a finished run (its numbers in `details`, the outcome in `outcome`) is still understood.
// summaryOnly marks it as a run whose steps have not been loaded yet.
export function normalizeRunSummary(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const details = raw.details && typeof raw.details === 'object' ? raw.details : raw;
  const pipelineId = asText(details.pipeline_id) || asText(raw.pipeline_id) || asText(raw.resource && raw.resource.pipeline_id);
  if (!pipelineId) return null;
  const ts = toMillis(details.ended_at, details.completed_at, details.started_at, raw.ts);
  const stored = asText(raw.status).toLowerCase();
  const status = stored || (asText(raw.outcome) === 'error' ? 'failed' : 'complete');
  return {
    summaryOnly: true,
    pipeline_id: pipelineId,
    correlation_id: asText(raw.correlation_id),
    status,
    started_at: asText(details.started_at),
    completed_at: asText(details.ended_at) || asText(details.completed_at),
    ts,
    summary: {
      severity: asText(details.severity) || null,
      found: numberOrNull(details.quotas_found),
      services: Array.isArray(details.services) ? details.services.filter((service) => typeof service === 'string') : [],
      accounts: Array.isArray(details.accounts) ? details.accounts.filter((id) => typeof id === 'string') : [],
      regions: Array.isArray(details.regions) ? details.regions.filter((region) => typeof region === 'string') : [],
    },
  };
}

export function normalizeRunList(data) {
  const raw = data && Array.isArray(data.runs) ? data.runs : Array.isArray(data) ? data : data && Array.isArray(data.items) ? data.items : [];
  return raw
    .map(normalizeRunSummary)
    .filter(Boolean)
    .sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
}

function parseData(value) {
  if (value && typeof value === 'object') return value;
  if (typeof value !== 'string') return {};
  try {
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

// GET /pipeline/status answers { pipeline_id, correlation_id?, steps } where steps is either the list of stored records
// (sk "START#<step>", "STEP#<step>", "STEP#META") or an object keyed by step. Either way the result has the shape of a
// POST /pipeline response, so the same tabs can show it.
export function normalizeRunDetail(data, fallbackId = '') {
  const source = data && typeof data === 'object' ? data : {};
  const pipelineId = asText(source.pipeline_id) || fallbackId;
  const run = { pipeline_id: pipelineId, correlation_id: asText(source.correlation_id), config: {}, steps: {}, status: 'running' };

  if (source.steps && !Array.isArray(source.steps) && typeof source.steps === 'object') {
    return { ...source, pipeline_id: pipelineId, config: source.config || {}, steps: source.steps, ts: toMillis(source.completed_at, source.started_at) };
  }

  const records = Array.isArray(source.steps) ? source.steps : [];
  records.forEach((record) => {
    if (!record || typeof record !== 'object') return;
    const [kind, name] = asText(record.sk).split('#');
    const payload = parseData(record.data);
    if (name === 'META') {
      if (kind === 'START') {
        run.config = record.config || payload.config || run.config;
        run.started_at = asText(record.started_at) || run.started_at;
        run.correlation_id = run.correlation_id || asText(record.correlation_id);
      } else if (kind === 'STEP') {
        run.status = asText(record.status) || run.status;
        run.completed_at = asText(record.ended_at) || asText(payload.completed_at) || run.completed_at;
        if (record.status === 'failed') run.error = asText(payload.error) || 'Failed';
        if (payload.config && !Object.keys(run.config).length) run.config = payload.config;
        if (!run.started_at) run.started_at = asText(record.started_at) || asText(payload.started_at);
      }
    } else if (kind === 'STEP' && name) {
      run.steps[name] = record.status === 'failed' && !payload.error && !payload.error_type ? { ...payload, error: 'Failed' } : payload;
    }
  });
  if (run.status === 'running' && run.steps.report) run.status = 'complete';
  run.ts = toMillis(run.completed_at, run.started_at);
  return run;
}

// Merges the runs held in this tab (full results) with the list from the server. A run known to both keeps the full result.
export function mergeRuns(sessionRuns, serverRuns) {
  const known = new Map();
  (Array.isArray(serverRuns) ? serverRuns : []).forEach((run) => known.set(run.pipeline_id, run));
  (Array.isArray(sessionRuns) ? sessionRuns : []).forEach((run) => {
    const server = known.get(run.pipeline_id);
    known.set(run.pipeline_id || `local-${run.ts}`, { ...run, correlation_id: run.correlation_id || (server && server.correlation_id) || '' });
  });
  return [...known.values()].sort((a, b) => (b.ts ?? 0) - (a.ts ?? 0));
}
