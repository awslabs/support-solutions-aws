// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One function per REST endpoint the console uses. Each resolves normalized data and throws ApiError with a readable message
// (including the correlation id) for any non-2xx answer, so a page only has to show err.message.
import { ApiError, apiDelete, apiGet, apiPost, apiPut, describeFailure } from './api';
import {
  normalizeAccounts,
  normalizeAccountsPage,
  normalizeAccountSummary,
  normalizeOrganization,
  normalizeOrganizations,
  normalizeResolve,
} from './accounts';
import { normalizeAuditEvents } from './audit';
import { normalizeCatalog } from './catalog';
import { asText, numberOrNull } from './format';
import { normalizeModel } from './model';
import { normalizePlugins } from './plugins';
import { normalizeRunDetail, normalizeRunList } from './runs';
import { normalizeWorkload, normalizeWorkloadDashboard, normalizeWorkloadList } from './workloads';

// A refused call throws an ApiError whose `code` is the `error` name of the body (scan_already_requested, revision_conflict ...)
// and whose `details` is the whole body, so a caller can react to a specific refusal, or read the `fields` of a 400.
function succeeded({ status, data, correlationId }) {
  if (status < 200 || status >= 300) {
    const error = new ApiError(describeFailure(status, data, correlationId), status, correlationId, asText(data && data.error));
    error.details = data && typeof data === 'object' ? data : {};
    throw error;
  }
  return { data: data ?? {}, correlationId };
}

export async function fetchAccounts(options) {
  return normalizeAccounts(succeeded(await apiGet('/accounts', options)).data);
}

// The outcome of the access check on an account's spoke role.
export function normalizeVerify(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const status = asText(raw.status).toLowerCase();
  const ok = raw.ok === true || raw.verified === true || ['active', 'ok', 'success'].includes(status);
  const message = asText(raw.message) || asText(raw.error) || asText(raw.last_error) || asText(raw.reason);
  return { ok, message };
}

// The PUT answer carries the one-time external ID, which is never shown again.
export async function registerAccount(accountId, { alias, regions, allowedGroups, roleArn }) {
  const body = { alias, regions, allowed_groups: allowedGroups };
  if (roleArn) body.role_arn = roleArn;
  const { data } = succeeded(await apiPut(`/accounts/${encodeURIComponent(accountId)}`, body));
  return {
    // False when the account was registered before: the call then updated it and returned no external ID or command.
    created: data.created === undefined ? null : Boolean(data.created),
    externalId: asText(data.external_id),
    templateUrl: asText(data.spoke_template_url),
    deployCommand: asText(data.deploy_command),
    roleArn: asText(data.role_arn),
    verify: normalizeVerify(data.verify),
  };
}

export async function verifyAccount(accountId) {
  const { data } = succeeded(await apiPost(`/accounts/${encodeURIComponent(accountId)}/verify`, {}));
  return normalizeVerify(data.verify || data) || { ok: false, message: '' };
}

export async function removeAccount(accountId) {
  succeeded(await apiDelete(`/accounts/${encodeURIComponent(accountId)}`));
}

export async function fetchCatalog(options) {
  return normalizeCatalog(succeeded(await apiGet('/catalog', options)).data);
}

export async function fetchPlugins(options) {
  return normalizePlugins(succeeded(await apiGet('/plugins', options)).data);
}

export async function fetchRunList(limit = 20, options) {
  return normalizeRunList(succeeded(await apiGet(`/pipeline/runs?limit=${limit}`, options)).data);
}

export async function fetchRunDetail(pipelineId, options) {
  const { data, correlationId } = succeeded(await apiGet(`/pipeline/status?pipeline_id=${encodeURIComponent(pipelineId)}`, options));
  return { ...normalizeRunDetail(data, pipelineId), correlation_id: asText(data && data.correlation_id) || correlationId };
}

// The audit events recorded under one correlation id, oldest first. The API answers { queried_correlation_id, events };
// a caller who is not an approver gets only their own events, so an id that belongs to someone else reads as no events.
export async function fetchAuditEvents(correlationId, options) {
  return normalizeAuditEvents(succeeded(await apiGet(`/audit/events?correlation_id=${encodeURIComponent(correlationId)}`, options)).data);
}

// Starts a fleet scan, of every workload (no argument) or of one (`workloadId`). The answer is { correlation_id, ... };
// message/status text is passed through when the API supplies it. The body is {} unless a workload is named.
export async function startFleetScan({ workloadId, signal } = {}) {
  const body = workloadId ? { workload_id: workloadId } : {};
  const { data, correlationId } = succeeded(await apiPost('/fleet/scan', body, { signal }));
  return {
    correlationId: asText(data && data.correlation_id) || correlationId,
    status: asText(data && data.status),
    message: asText(data && data.message),
  };
}

// ---------------------------------------------------------------------------
// Paged accounts, organizations, workloads and the model settings.
// Every function resolves normalized data from lib/accounts.js, lib/workloads.js or lib/model.js, or a small object
// built here for the routes that have no normalizer. Bodies that the console builds are passed through in the API's
// field names (snake case), as registerAccount does for its body.
// ---------------------------------------------------------------------------
const query = (params) => {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
  });
  const text = search.toString();
  return text ? `?${text}` : '';
};

const orgPath = (orgId) => `/organizations/${encodeURIComponent(orgId)}`;
const workloadPath = (workloadId) => `/workloads/${encodeURIComponent(workloadId)}`;
const list = (value) => (Array.isArray(value) ? value : []);

// The API refuses a search text longer than this (HTTP 400), so a longer one is cut here: a name or an id never needs more.
export const MAX_SEARCH_CHARS = 64;

// One page of GET /accounts. `limit` is clamped to 1-200 by the server; `nextToken` comes from the previous page.
export async function fetchAccountsPage({ limit, nextToken, q, orgId, ouId, status, source, signal } = {}) {
  const search = typeof q === 'string' ? q.slice(0, MAX_SEARCH_CHARS) : q;
  const path = `/accounts${query({ limit, next_token: nextToken, q: search, org_id: orgId, ou_id: ouId, status, source })}`;
  return normalizeAccountsPage(succeeded(await apiGet(path, { signal })).data);
}

export async function fetchAccountSummary(options) {
  return normalizeAccountSummary(succeeded(await apiGet('/accounts/summary', options)).data);
}

// Expands selectors (account ids, self, *, an organization id, an OU path) into account ids without listing accounts.
export async function resolveSelectors(selectors, limit, options) {
  const body = { selectors: list(selectors) };
  if (limit !== undefined) body.limit = limit;
  return normalizeResolve(succeeded(await apiPost('/accounts/resolve', body, options)).data);
}

export async function fetchOrganizations(options) {
  return normalizeOrganizations(succeeded(await apiGet('/organizations', options)).data);
}

export async function fetchOrganization(orgId, options) {
  return normalizeOrganization(succeeded(await apiGet(orgPath(orgId), options)).data.organization);
}

// PUT replaces the whole configuration. The answer carries the one-time external ID when this call created the organization.
export async function registerOrganization(orgId, body, options) {
  const { data } = succeeded(await apiPut(orgPath(orgId), body, options));
  const onboarding = (data && data.onboarding) || {};
  return {
    organization: normalizeOrganization(data.organization),
    created: Boolean(data.created),
    externalId: asText(data.external_id),
    onboarding: {
      templateFile: asText(onboarding.template_file),
      templateUrl: asText(onboarding.template_url),
      deployCommand: asText(onboarding.deploy_command),
      readerOnlyCommand: asText(onboarding.reader_only_command),
      managementAccountSpokeCommand: asText(onboarding.management_account_spoke_command),
    },
    verify: normalizeVerify(data.verify),
    syncRecommended: Boolean(data.sync_recommended),
  };
}

// `members` is 'disable' (the default on the server) or 'remove'.
export async function removeOrganization(orgId, members, options) {
  const { data } = succeeded(await apiDelete(`${orgPath(orgId)}${query({ members })}`, options));
  return {
    orgId: asText(data.org_id) || orgId,
    removed: data.removed === true,
    members: asText(data.members),
    membersAffected: numberOrNull(data.members_affected) ?? 0,
    externalIdRetained: Boolean(data.external_id_retained),
  };
}

export async function fetchOus(orgId, options) {
  const { data } = succeeded(await apiGet(`${orgPath(orgId)}/ous`, options));
  return list(data.ous)
    .filter((ou) => ou && asText(ou.ou_id))
    .map((ou) => ({
      ouId: asText(ou.ou_id),
      name: asText(ou.name) || asText(ou.ou_id),
      parentId: asText(ou.parent_id),
      path: list(ou.path).filter((id) => typeof id === 'string'),
      accounts: numberOrNull(ou.accounts) ?? 0,
    }));
}

// opts = { verify, confirmDepartures, confirmGroupWidening, import }; only the keys that are given are sent.
export async function startOrgSync(orgId, opts = {}, options) {
  const body = {};
  if (opts.verify !== undefined) body.verify = opts.verify;
  if (opts.confirmDepartures !== undefined) body.confirm_departures = opts.confirmDepartures;
  if (opts.confirmGroupWidening !== undefined) body.confirm_group_widening = opts.confirmGroupWidening;
  if (opts.import !== undefined) body.import = opts.import;
  const { data } = succeeded(await apiPost(`${orgPath(orgId)}/sync`, body, options));
  return { syncId: asText(data.sync_id), status: asText(data.status), organization: normalizeOrganization(data.organization) };
}

export async function verifyOrganization(orgId, options) {
  const { data } = succeeded(await apiPost(`${orgPath(orgId)}/verify`, {}, options));
  return { verify: normalizeVerify(data.verify), organization: normalizeOrganization(data.organization) };
}

export async function fetchWorkloads(options) {
  return normalizeWorkloadList(succeeded(await apiGet('/workloads', options)).data);
}

export async function fetchWorkloadDashboard(workloadId, { trendDays, signal } = {}) {
  const path = `${workloadPath(workloadId)}/dashboard${query({ trend_days: trendDays })}`;
  return normalizeWorkloadDashboard(succeeded(await apiGet(path, { signal })).data);
}

// Workload bodies use the API field names: name, description, services, accounts, regions, allowed_groups,
// watch_threshold_pct, scan_enabled, and revision on an update. The answers carry warnings for the approver.
const workloadResult = (data) => ({
  workload: normalizeWorkload(data.workload),
  warnings: list(data.warnings).filter((warning) => warning && typeof warning === 'object'),
});

export async function createWorkload(body, options) {
  return workloadResult(succeeded(await apiPost('/workloads', body, options)).data);
}

export async function updateWorkload(workloadId, body, options) {
  return workloadResult(succeeded(await apiPut(workloadPath(workloadId), body, options)).data);
}

export async function deleteWorkload(workloadId, options) {
  const { data } = succeeded(await apiDelete(workloadPath(workloadId), options));
  return { workloadId: asText(data.workload_id) || workloadId, removed: data.removed === true };
}

// The models this deployment calls (chat and the scan summary), also for an invalid configuration.
export async function fetchModel(options) {
  return normalizeModel(succeeded(await apiGet('/model', options)).data);
}
