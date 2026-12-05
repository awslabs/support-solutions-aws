// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Pure helpers for the account registry: normalizing API data, the per-user account selection and grouping results by account.
// Nothing here touches React, so each function can be tested on its own.
import { asText, isNumber, numberOrNull, quotaKey } from './format';

const ACCOUNT_ID = /^\d{12}$/;
export const isAccountId = (value) => typeof value === 'string' && ACCOUNT_ID.test(value);

// Organization ids and OU paths, as the selection grammar of the API writes them: an organization is
// o-<10 to 32 lower-case letters or digits>, an OU is addressed inside its organization as o-.../ou-....
export const ORG_ID = /^o-[a-z0-9]{10,32}$/;
export const OU_ID = /^ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}$/;
export const ROOT_ID = /^r-[0-9a-z]{4,32}$/;
export const OU_PATH = /^o-[a-z0-9]{10,32}\/ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}$/;
export const isOrgId = (value) => typeof value === 'string' && ORG_ID.test(value);
export const isOuId = (value) => typeof value === 'string' && OU_ID.test(value);
export const isOuPath = (value) => typeof value === 'string' && OU_PATH.test(value);

// The account the stack runs in is addressed as 'self' (an empty id means the same). It has no 12-digit id of its own in the
// registry; a registered account that happens to share the stack's account id is a different thing (it is reached through
// its role) and keeps its 12-digit id.
export const HUB_ID = 'self';
export const HUB_ALIAS = 'This account';
export const isHubAddress = (value) => value === '' || value === HUB_ID;
// Ids that can be selected and sent to the API: a 12-digit account id or the hub address.
export const isSelectableId = (value) => isAccountId(value) || value === HUB_ID;

// What a request may name: every accessible account, the hub, one account, an organization or an OU path. The API accepts at
// most MAX_SELECTORS of them and 80 characters each.
export const SELECT_ALL = '*';
export const MAX_SELECTORS = 25;
export const MAX_SELECTOR_LENGTH = 80;
export const isSelector = (value) =>
  typeof value === 'string' && value.length <= MAX_SELECTOR_LENGTH && (value === SELECT_ALL || isSelectableId(value) || isOrgId(value) || isOuPath(value));

// Registry values the API reports for an account. A member of an organization is pending_role until its role has been seen.
export const ACCOUNT_STATUSES = ['active', 'pending_role', 'disabled', 'error'];
export const STATUS_LABELS = { active: 'Active', pending_role: 'Pending role', disabled: 'Disabled', error: 'Error' };
export const statusLabel = (status) => STATUS_LABELS[status] || STATUS_LABELS.active;

const list = (value) => (Array.isArray(value) ? value.filter((item) => typeof item === 'string' && item.trim()).map((item) => item.trim()) : []);

// One account as the UI uses it, or null when the entry has no usable id. The hub account (the one the stack runs in) is flagged.
// Members of an organization carry source 'org' and their organization, OU path and state; accounts registered by hand carry none of them.
export function normalizeAccount(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const given = asText(raw.account_id).trim() || (isNumber(raw.account_id) ? String(raw.account_id) : '');
  const addressesHub = given === HUB_ID || (given === '' && typeof raw.account_id === 'string');
  const id = addressesHub ? HUB_ID : given;
  if (!isSelectableId(id)) return null;
  const status = asText(raw.status).toLowerCase();
  return {
    id,
    alias: asText(raw.alias).trim() || (raw.is_hub || id === HUB_ID ? HUB_ALIAS : id),
    regions: list(raw.regions),
    allowedGroups: list(raw.allowed_groups),
    status: ACCOUNT_STATUSES.includes(status) ? status : 'active',
    lastVerifiedAt: asText(raw.last_verified_at),
    lastError: asText(raw.last_error),
    isHub: Boolean(raw.is_hub) || id === HUB_ID,
    source: asText(raw.source),
    orgId: asText(raw.org_id),
    ouId: asText(raw.ou_id),
    ouPath: list(raw.ou_path),
    orgState: asText(raw.org_state),
  };
}

// An account that an organization manages: it cannot be removed by hand while the organization lists it.
export const isOrgMember = (account) => Boolean(account) && account.source === 'org';

const normalizeEntries = (data) => {
  const raw = Array.isArray(data) ? data : data && Array.isArray(data.accounts) ? data.accounts : [];
  const seen = new Set();
  const accounts = [];
  raw.forEach((entry) => {
    const account = normalizeAccount(entry);
    if (!account || seen.has(account.id)) return;
    seen.add(account.id);
    accounts.push(account);
  });
  return accounts;
};

// The API answers { accounts: [...] }; a bare array is accepted too. The hub account sorts first, then by alias.
export function normalizeAccounts(data) {
  return normalizeEntries(data).sort((a, b) => Number(b.isHub) - Number(a.isHub) || a.alias.localeCompare(b.alias));
}

// ---------------------------------------------------------------------------
// Looking accounts up: a registry given as an array (a page, a sample) or as a Map from id to account. A Map keeps a lookup
// per quota constant when a run reports hundreds of accounts, so the consumers that group results build one (accountIndex).
// ---------------------------------------------------------------------------
const hubCache = new WeakMap();

export function accountIndex(accounts) {
  if (accounts instanceof Map) return accounts;
  return new Map((Array.isArray(accounts) ? accounts : []).map((account) => [account.id, account]));
}

const findAccount = (accounts, id) => {
  if (accounts instanceof Map) return accounts.get(id);
  return (Array.isArray(accounts) ? accounts : []).find((candidate) => candidate.id === id);
};

const findHub = (accounts) => {
  if (!(accounts instanceof Map)) return (Array.isArray(accounts) ? accounts : []).find((account) => account.isHub);
  if (accounts.has(HUB_ID)) return accounts.get(HUB_ID);
  if (!hubCache.has(accounts) || hubCache.get(accounts).size !== accounts.size) {
    const hub = [...accounts.values()].find((account) => account.isHub);
    hubCache.set(accounts, { size: accounts.size, hub });
  }
  return hubCache.get(accounts).hub;
};

// "Production (…4321)": the alias with the last four digits, which is also how the model is told about accounts.
// The hub account has no digits to show and reads "This account".
export function accountLabel(account) {
  if (!account) return '';
  return account.id === HUB_ID ? account.alias : `${account.alias} (…${account.id.slice(-4)})`;
}

export function accountLabelById(accounts, id) {
  const key = isHubAddress(id) ? HUB_ID : id;
  const account = findAccount(accounts, key);
  if (account) return accountLabel(account);
  return key === HUB_ID ? HUB_ALIAS : `Account …${String(id).slice(-4)}`;
}

// ---------------------------------------------------------------------------
// Selection: remembered per user. 'all' follows the accessible accounts, so a newly registered account is included.
// A selection is a list of selectors (an account id, self, an organization id or an OU path) that the API expands;
// the console never expands one itself, because at 1,000 accounts it only holds a sample of the list.
// ---------------------------------------------------------------------------
const selectionKey = (sub) => `qs_accounts_${sub}`;

export const ALL_ACCOUNTS = Object.freeze({ mode: 'all', selectors: Object.freeze([]) });

// The selectors a request carries: '*' for every accessible account, otherwise the chosen ones.
export function requestSelectors(selection) {
  if (selection && selection.mode === 'some' && Array.isArray(selection.selectors) && selection.selectors.length > 0) return [...selection.selectors];
  return [SELECT_ALL];
}

// A choice that names everything, or nothing, is the default again, so it is stored as 'all'.
export function selectionFromSelectors(selectors) {
  const chosen = [...new Set((Array.isArray(selectors) ? selectors : []).filter(isSelector))];
  if (chosen.length === 0 || chosen.includes(SELECT_ALL)) return ALL_ACCOUNTS;
  return { mode: 'some', selectors: chosen.slice(0, MAX_SELECTORS) };
}

// Reads the stored choice. The earlier form { mode: 'some', ids: [...] } is accepted, so nobody loses a saved selection.
export function loadSelection(sub, storage = window.localStorage) {
  try {
    const parsed = JSON.parse(storage.getItem(selectionKey(sub)) || 'null');
    if (parsed && parsed.mode === 'some') {
      const stored = Array.isArray(parsed.selectors) ? parsed.selectors : Array.isArray(parsed.ids) ? parsed.ids : [];
      return selectionFromSelectors(stored);
    }
  } catch {
    /* unreadable or unavailable storage: use the default */
  }
  return ALL_ACCOUNTS;
}

export function saveSelection(sub, selection, storage = window.localStorage) {
  try {
    if (selection.mode === 'some') storage.setItem(selectionKey(sub), JSON.stringify({ mode: 'some', selectors: selection.selectors }));
    else storage.removeItem(selectionKey(sub));
  } catch {
    /* storage unavailable or full: the choice then lasts until reload */
  }
}

// The account ids that a selection names directly, checked against a list of accounts (a page or a sample). Organization and OU
// selectors are not expanded here; ask the API (resolveSelectors) for that. If no chosen id is left, everything in the list is meant.
export function resolveSelection(selection, accounts) {
  const known = (Array.isArray(accounts) ? accounts : [...accounts.values()]).map((account) => account.id);
  if (selection.mode !== 'some') return known;
  const kept = selection.selectors.filter((selector) => known.includes(selector));
  return kept.length > 0 ? kept : known;
}

// The API expands an organization or an organizational unit to its active accounts and the ones with an access error. Accounts that
// wait for their role or are disabled are never part of an expansion, so an organization that has only those cannot be selected:
// a question or run that names it is refused with HTTP 404 account_not_found.
export const organizationUsable = (org) => Boolean(org) && org.byStatus.active + org.byStatus.error > 0;
export const ORGANIZATION_WAITING_REASON = 'None of its accounts can be used yet: they are waiting for the Multi-Account Quota Agent role, or are disabled.';

// Splits selectors into the ones that can still match an account and the ones that cannot, judged by the account summary: an
// organization or unit of an organization that the summary does not list, or that has no usable account. An account id, self and
// the wildcard are always kept (an account is judged by the API, which says why a single account cannot be used).
export function splitSelectors(selectors, summary) {
  const organizations = new Map((summary && Array.isArray(summary.organizations) ? summary.organizations : []).map((org) => [org.orgId, org]));
  const kept = [];
  const removed = [];
  (Array.isArray(selectors) ? selectors : []).forEach((selector) => {
    const orgId = isOrgId(selector) ? selector : isOuPath(selector) ? selector.split('/')[0] : '';
    if (!orgId || organizationUsable(organizations.get(orgId))) kept.push(selector);
    else removed.push(selector);
  });
  return { kept, removed };
}

// A request that names accounts is refused with 404 and the code account_not_found when a selector matches no account the caller
// can use. The first form reads an answer (status and body), the second the ApiError that lib/endpoints.js throws for one.
export const SELECTION_REFUSED_CODE = 'account_not_found';
export const isSelectionRefusal = (status, data) => status === 404 && Boolean(data) && typeof data === 'object' && data.error === SELECTION_REFUSED_CODE;
export const isSelectionRefusalError = (err) => Boolean(err) && err.status === 404 && err.code === SELECTION_REFUSED_CODE;
export const SELECTION_REFUSED_TEXT =
  'Part of your account selection cannot be used right now. An organization or organizational unit in it may have no account that is ready (they are waiting for the Multi-Account Quota Agent role or are disabled), or it may have been removed.';
export const USE_ALL_ACCOUNTS_TEXT = 'Use all accessible accounts';
export const selectionRefusedMessage = (correlationId = '') => `${SELECTION_REFUSED_TEXT}${correlationId ? ` Reference: ${correlationId}.` : ''}`;

// The text of one selector for a token or a summary: the organization alias, "alias / OU name", the account label.
// `summary` is the normalized GET /accounts/summary, `lookup` returns an account for an id (or null while it is unknown).
export function selectorLabel(selector, { summary, lookup } = {}) {
  if (selector === SELECT_ALL) return 'All accessible accounts';
  if (selector === HUB_ID) return HUB_ALIAS;
  const organizations = summary && Array.isArray(summary.organizations) ? summary.organizations : [];
  if (isAccountId(selector)) {
    const account = lookup ? lookup(selector) : null;
    return account ? accountLabel(account) : `Account …${selector.slice(-4)}`;
  }
  if (isOrgId(selector)) {
    const org = organizations.find((candidate) => candidate.orgId === selector);
    return org ? org.alias : selector;
  }
  if (isOuPath(selector)) {
    const [orgId, ouId] = selector.split('/');
    const org = organizations.find((candidate) => candidate.orgId === orgId);
    const ou = org ? org.ous.find((candidate) => candidate.ouId === ouId) : null;
    return `${org ? org.alias : orgId} / ${ou ? ou.name : ouId}`;
  }
  return selector;
}

// ---------------------------------------------------------------------------
// Results by account
// ---------------------------------------------------------------------------
// The account a quota belongs to: its account_id, else the hub account. The API labels hub results 'self'; results without
// an id (older runs kept in this browser) belong to the hub as well. `accounts` is an array or a Map from id to account.
export function quotaAccountId(quota, accounts) {
  const id = quota ? asText(quota.account_id) : '';
  if (isAccountId(id)) return id;
  const hub = findHub(accounts);
  return hub ? hub.id : HUB_ID;
}

// The name of a quota's account: the registry's label, else the alias the run reported for it (an account outside the sample the
// console holds), else "Account …1234".
export function quotaAccountLabel(quota, accounts) {
  const id = quotaAccountId(quota, accounts);
  const known = findAccount(accounts, id);
  if (known) return accountLabel(known);
  const reported = quota ? asText(quota.account_alias).trim() : '';
  return reported && id !== HUB_ID ? `${reported} (…${id.slice(-4)})` : accountLabelById(accounts, id);
}

// One row per account in the quotas of a run, most critical first. alias comes from the registry, else from the quota.
export function summarizeByAccount(quotas, accounts) {
  const index = accountIndex(accounts);
  const groups = new Map();
  (Array.isArray(quotas) ? quotas : []).forEach((quota) => {
    const id = quotaAccountId(quota, index);
    if (!groups.has(id)) {
      const known = index.get(id);
      groups.set(id, {
        id,
        label: known ? accountLabel(known) : asText(quota.account_alias) || accountLabelById(index, id),
        regions: new Set(),
        total: 0,
        critical: 0,
        warning: 0,
        watch: 0,
        highest: null,
        highestQuota: '',
      });
    }
    const group = groups.get(id);
    group.total += 1;
    if (quota.status === 'ERROR') group.critical += 1;
    else if (quota.status === 'WARN') group.warning += 1;
    else if (quota.status === 'WATCH') group.watch += 1;
    if (asText(quota.region)) group.regions.add(quota.region);
    const utilization = Number(quota.utilization_pct);
    if (Number.isFinite(utilization) && (group.highest === null || utilization > group.highest)) {
      group.highest = utilization;
      group.highestQuota = quota.quota_name || quotaKey(quota);
    }
  });
  return [...groups.values()]
    .map((group) => ({ ...group, regions: [...group.regions].sort() }))
    .sort((a, b) => b.critical - a.critical || b.warning - a.warning || (b.highest ?? -1) - (a.highest ?? -1) || a.label.localeCompare(b.label));
}

// A copy of a pipeline run whose Detect quotas are limited to the chosen accounts. The run itself is returned when nothing is filtered.
export function filterRunByAccounts(run, accountIds, accounts) {
  const detect = run && run.steps && run.steps.detect;
  if (!detect || !Array.isArray(detect.quotas) || accountIds.length === 0) return run;
  const index = accountIndex(accounts);
  const chosen = new Set(accountIds);
  const quotas = detect.quotas.filter((quota) => chosen.has(quotaAccountId(quota, index)));
  if (quotas.length === detect.quotas.length) return run;
  return { ...run, steps: { ...run.steps, detect: { ...detect, quotas, quotas_found: quotas.length } } };
}

export const spansSeveralAccounts = (quotas, accounts) => {
  const index = accountIndex(accounts);
  return new Set((Array.isArray(quotas) ? quotas : []).map((quota) => quotaAccountId(quota, index))).size > 1;
};

// The note that a truncated selection leaves in a /query or /pipeline answer: { matched, used, truncated }, or null when the
// selection was used in full. The pipeline answer keeps it under config.
export function normalizeSelectionNote(raw) {
  const note = raw && typeof raw === 'object' ? raw : null;
  if (!note || note.truncated !== true) return null;
  const matched = numberOrNull(note.matched);
  const used = numberOrNull(note.used);
  if (matched === null || used === null) return null;
  return { matched, used, truncated: true };
}

export function selectionNoteOf(response) {
  if (!response || typeof response !== 'object') return null;
  return normalizeSelectionNote(response.selection) || normalizeSelectionNote(response.config && response.config.selection);
}

// ---------------------------------------------------------------------------
// Registering an account
// ---------------------------------------------------------------------------
// A Region name such as us-east-1 or us-gov-west-1, checked part by part so that no repeated group is needed. The longest
// name today has 15 characters, so anything over the cap is refused before it is split.
export const MAX_REGION_LENGTH = 32;
export function isRegionName(value) {
  if (typeof value !== 'string' || value.length > MAX_REGION_LENGTH) return false;
  const parts = value.split('-');
  return parts.length >= 3
    && /^[a-z]{2}$/.test(parts[0])
    && parts.slice(1, -1).every((part) => /^[a-z]+$/.test(part))
    && /^[0-9]$/.test(parts[parts.length - 1]);
}

// Splits "us-east-1, eu-west-1" into trimmed, de-duplicated names.
export const parseList = (text) => [...new Set(String(text || '').split(/[\s,]+/).map((item) => item.trim()).filter(Boolean))];

// Returns an error text per invalid field, or an empty object when the form can be submitted.
export function validateRegistration({ accountId, alias, regions }) {
  const errors = {};
  if (!isAccountId(String(accountId || '').trim())) errors.accountId = 'Enter the 12-digit AWS account ID.';
  const name = String(alias || '').trim();
  if (!name) errors.alias = 'Enter a name that people will recognize.';
  else if (name.length > 64) errors.alias = 'Use 64 characters or fewer.';
  const bad = parseList(regions).filter((region) => !isRegionName(region));
  if (bad.length > 0) errors.regions = `Not a Region name: ${bad.join(', ')}. Example: us-east-1.`;
  return errors;
}

// What the Add organization wizard says when the API refuses an organization because AllowedOrganizationIds is empty (HTTP 409).
export const ORGANIZATIONS_OFF_TEXT = (orgId) =>
  `Organization onboarding is off. Set the stack parameter AllowedOrganizationIds to ${orgId} and update the stack (docs/IMPLEMENTATION_GUIDE.md, section 4).`;

// What the "Add account or organization" box accepts: a 12-digit account id, or an organization id that starts with o-.
export const TARGET_ERROR = 'Enter a 12-digit account ID or an organization ID that starts with o-.';
export function classifyTarget(text) {
  const value = String(text || '').trim();
  if (isAccountId(value)) return { kind: 'account', id: value, error: '' };
  if (isOrgId(value)) return { kind: 'organization', id: value, error: '' };
  return { kind: '', id: '', error: TARGET_ERROR };
}

// ---------------------------------------------------------------------------
// Paged listings and summaries
// ---------------------------------------------------------------------------
// GET /accounts answers { accounts, total, next_token? }: a page keeps the order of the server (name, then id), the hub first.
export function normalizeAccountsPage(data) {
  const accounts = normalizeEntries(data);
  const total = numberOrNull(data && data.total);
  return { accounts, total: total === null ? accounts.length : total, nextToken: asText(data && data.next_token) };
}

const byStatusOf = (raw) => {
  const counts = raw && typeof raw === 'object' ? raw : {};
  return {
    active: numberOrNull(counts.active) ?? 0,
    pendingRole: numberOrNull(counts.pending_role) ?? 0,
    disabled: numberOrNull(counts.disabled) ?? 0,
    error: numberOrNull(counts.error) ?? 0,
  };
};

// GET /accounts/summary answers { total, standalone, organizations: [{ org_id, alias, accounts, by_status, ous }] } for the
// accounts the caller may use: the names above an account are visible, never a count of one the caller cannot use.
export function normalizeAccountSummary(data) {
  const raw = data && typeof data === 'object' ? data : {};
  const organizations = (Array.isArray(raw.organizations) ? raw.organizations : [])
    .filter((org) => org && typeof org === 'object' && asText(org.org_id).trim())
    .map((org) => ({
      orgId: asText(org.org_id).trim(),
      alias: asText(org.alias).trim() || asText(org.org_id).trim(),
      accounts: numberOrNull(org.accounts) ?? 0,
      byStatus: byStatusOf(org.by_status),
      ous: (Array.isArray(org.ous) ? org.ous : [])
        .filter((ou) => ou && asText(ou.ou_id))
        .map((ou) => ({ ouId: asText(ou.ou_id), name: asText(ou.name) || asText(ou.ou_id), accounts: numberOrNull(ou.accounts) ?? 0 })),
    }));
  return { total: numberOrNull(raw.total) ?? 0, standalone: numberOrNull(raw.standalone) ?? 0, organizations };
}

// POST /accounts/resolve answers { account_ids, matched, truncated }.
export function normalizeResolve(data) {
  return {
    accountIds: list(data && data.account_ids),
    matched: numberOrNull(data && data.matched) ?? 0,
    truncated: Boolean(data && data.truncated),
  };
}

// ---------------------------------------------------------------------------
// Organizations (the OrgView object of GET /organizations)
// ---------------------------------------------------------------------------
const count = (value) => numberOrNull(value) ?? 0;

// Sync states in the order the table explains them. 'interrupted' is what the API reports when a queued or running sync lost its lease.
export const SYNC_STATES = ['never', 'not_imported', 'queued', 'running', 'ok', 'partial', 'error', 'interrupted'];
export const SYNC_LABELS = {
  never: 'Never synced',
  not_imported: 'Not imported yet',
  queued: 'Queued',
  running: 'Running',
  ok: 'OK',
  partial: 'Partial',
  error: 'Error',
  interrupted: 'Interrupted',
};
export const SYNC_PHASES = ['lease', 'discover', 'diff', 'write', 'depart', 'verify', 'done'];

// A sync is working while it is queued or running; the console polls until it is not.
export const isSyncActive = (org) => Boolean(org) && (org.sync.status === 'queued' || org.sync.status === 'running');

// The chip of the last sync. An organization whose accounts have not been imported yet reads "Not imported yet" after a dry run.
export function syncState(org) {
  const sync = org && org.sync ? org.sync : {};
  const status = sync.status;
  if (!status) return 'never';
  if (status === 'queued' || status === 'running' || status === 'error' || status === 'interrupted') return status;
  if (!sync.importConfirmed || sync.dryRun) return 'not_imported';
  return status === 'partial' ? 'partial' : 'ok';
}

// A sync that found many more members gone than it expected holds the departures back until an approver confirms them. The API says
// so with counts.departures_held (the number of members held back); the text of the sync error is read only when the API sends no count.
export const DEPARTURES_HELD = /departures held back/i;
export const departuresHeld = (org) => {
  if (!org) return false;
  const held = org.counts ? org.counts.departuresHeld : null;
  if (held !== null && held !== undefined) return held > 0;
  return DEPARTURES_HELD.test((org.sync && org.sync.error) || '');
};

// The accounts a first import would create: all in scope, or what is still missing when some were imported before.
export const importCount = (org) => (org.counts.imported > 0 && org.counts.imported < org.counts.inScope ? org.counts.inScope - org.counts.imported : org.counts.inScope);

const plain = (n, one, many = `${one}s`) => (Number(n) === 1 ? one : many);
const number = (n) => Number(n).toLocaleString('en-US');

// What a dry run found, with the cost of scanning all of it (counts.estimated_queries_per_full_scan, an Assumed figure).
export function dryRunSummary(org) {
  const { inScope, ous, estimatedQueriesPerFullScan } = org.counts;
  const regions = Math.max(1, org.defaults.regions.length);
  return (
    `Found ${number(inScope)} ${plain(inScope, 'account')} in ${number(ous)} organizational ${plain(ous, 'unit')}. ` +
    `At ${number(inScope)} ${plain(inScope, 'account')} and ${regions} ${plain(regions, 'Region')}, a full scan of the default services would read about ` +
    `${number(estimatedQueriesPerFullScan)} metric series (Assumed; docs/COST_ESTIMATE.md, section 10). ` +
    'To limit the cost, create workloads for the accounts you care about, then turn the scan of All accounts off.'
  );
}

const ruleOf = (raw) => {
  if (!raw || typeof raw !== 'object' || !asText(raw.ou_id)) return null;
  return {
    ouId: asText(raw.ou_id),
    // null = the rule does not set the field and the organization default applies; [] = nobody but approvers (groups).
    allowedGroups: Array.isArray(raw.allowed_groups) ? list(raw.allowed_groups) : null,
    regions: Array.isArray(raw.regions) ? list(raw.regions) : null,
  };
};

// One OrgView of the API, or null when it has no id. `raw` keeps the answer as it came.
export function normalizeOrganization(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const orgId = asText(raw.org_id).trim();
  if (!orgId) return null;
  const discovery = raw.discovery && typeof raw.discovery === 'object' ? raw.discovery : {};
  const scope = raw.scope && typeof raw.scope === 'object' ? raw.scope : {};
  const defaults = raw.defaults && typeof raw.defaults === 'object' ? raw.defaults : {};
  const sync = raw.sync && typeof raw.sync === 'object' ? raw.sync : {};
  const counts = raw.counts && typeof raw.counts === 'object' ? raw.counts : {};
  return {
    orgId,
    alias: asText(raw.alias).trim() || orgId,
    discovery: {
      accountId: asText(discovery.account_id),
      roleArn: asText(discovery.role_arn),
      kind: discovery.kind === 'hub' ? 'hub' : 'role',
      isManagementAccount: discovery.is_management_account === true ? true : discovery.is_management_account === false ? false : null,
      managementAccountId: asText(discovery.management_account_id),
    },
    scope: {
      includeOuIds: list(scope.include_ou_ids),
      excludeOuIds: list(scope.exclude_ou_ids),
      excludeAccountIds: list(scope.exclude_account_ids),
      includeManagementAccount: Boolean(scope.include_management_account),
    },
    defaults: { regions: list(defaults.regions), allowedGroups: list(defaults.allowed_groups) },
    rules: (Array.isArray(raw.rules) ? raw.rules : []).map(ruleOf).filter(Boolean),
    sync: {
      enabled: sync.enabled !== false,
      importConfirmed: Boolean(sync.import_confirmed),
      // The API reports an organization that was never synced as 'never'; here that is no status at all.
      status: asText(sync.status).toLowerCase() === 'never' ? '' : asText(sync.status).toLowerCase(),
      syncId: asText(sync.sync_id),
      phase: asText(sync.phase).toLowerCase(),
      startedAt: asText(sync.started_at),
      finishedAt: asText(sync.finished_at),
      lastOkAt: asText(sync.last_ok_at),
      dryRun: Boolean(sync.dry_run),
      error: asText(sync.error),
    },
    counts: {
      listed: count(counts.listed),
      inScope: count(counts.in_scope),
      imported: count(counts.imported),
      active: count(counts.active),
      pendingRole: count(counts.pending_role),
      disabled: count(counts.disabled),
      error: count(counts.error),
      departed: count(counts.departed),
      // null when the API sends no count (an older backend): departuresHeld() then falls back to the text of the sync error.
      departuresHeld: numberOrNull(counts.departures_held),
      excluded: count(counts.excluded),
      ous: count(counts.ous),
      groupsWideningHeld: count(counts.groups_widening_held),
      estimatedQueriesPerFullScan: count(counts.estimated_queries_per_full_scan),
    },
    createdAt: asText(raw.created_at),
    updatedAt: asText(raw.updated_at),
    raw,
  };
}

// GET /organizations answers { organizations, limit, enabled }.
export function normalizeOrganizations(data) {
  const raw = data && Array.isArray(data.organizations) ? data.organizations : [];
  return {
    organizations: raw.map(normalizeOrganization).filter(Boolean),
    enabled: Boolean(data && data.enabled),
    limit: numberOrNull(data && data.limit) ?? 10,
  };
}

// ---------------------------------------------------------------------------
// Registering an organization: the form, its checks and the PUT body
// ---------------------------------------------------------------------------
export const MAX_INCLUDE_OUS = 100;
export const MAX_EXCLUDE_OUS = 100;
export const MAX_EXCLUDE_ACCOUNTS = 500;
export const MAX_RULES = 50;
export const MAX_DEFAULT_REGIONS = 30;
export const MAX_DEFAULT_GROUPS = 20;
export const NO_GROUPS_WORD = 'none';

export const EMPTY_ORGANIZATION_FORM = Object.freeze({
  alias: '',
  discovery: 'self',
  discoveryAccountId: '',
  discoveryKind: '',
  scope: 'ous',
  includeOus: '',
  excludeOus: '',
  excludeAccounts: '',
  includeManagement: false,
  regions: '',
  groups: '',
  syncEnabled: true,
  rules: [],
});

const isRootOrOu = (value) => isOuId(value) || ROOT_ID.test(value);

// Rules are edited as text rows { ouId, groups, regions }. In the groups text an empty value inherits the default and the word
// "none" means approvers only; an empty regions text inherits the default.
export function rulesToRows(rules) {
  return (Array.isArray(rules) ? rules : []).map((rule) => ({
    ouId: rule.ouId,
    groups: rule.allowedGroups === null ? '' : rule.allowedGroups.length === 0 ? NO_GROUPS_WORD : rule.allowedGroups.join(', '),
    regions: rule.regions === null ? '' : rule.regions.join(', '),
  }));
}

export function rowsToRules(rows) {
  return (Array.isArray(rows) ? rows : []).map((row) => {
    const rule = { ou_id: String(row.ouId || '').trim() };
    const groupsText = String(row.groups || '').trim();
    if (groupsText) rule.allowed_groups = groupsText.toLowerCase() === NO_GROUPS_WORD ? [] : parseList(groupsText);
    const regions = parseList(row.regions);
    if (regions.length > 0) rule.regions = regions;
    return rule;
  });
}

// Errors per row of the rules editor: [{ ouId?, rule? }] with an entry (possibly empty) for every row.
export function validateRules(rows) {
  const seen = new Set();
  const errors = (Array.isArray(rows) ? rows : []).map((row) => {
    const found = {};
    const ouId = String(row.ouId || '').trim();
    if (!isOuId(ouId)) found.ouId = 'Enter an organizational unit ID such as ou-ab12-11111111.';
    else if (seen.has(ouId)) found.ouId = 'This organizational unit already has a rule.';
    seen.add(ouId);
    const groupsText = String(row.groups || '').trim();
    const regions = parseList(row.regions);
    if (!groupsText && regions.length === 0) found.rule = 'Set groups, Regions or both.';
    const bad = regions.filter((region) => !isRegionName(region));
    if (bad.length > 0) found.regions = `Not a Region name: ${bad.join(', ')}.`;
    return found;
  });
  return errors;
}

// The form of an existing organization, for editing it.
export function organizationToForm(org) {
  const include = org.scope.includeOuIds;
  const wholeOrganization = include.length === 1 && include[0] === '*';
  return {
    alias: org.alias,
    discovery: org.discovery.kind === 'hub' ? 'self' : 'other',
    discoveryAccountId: org.discovery.kind === 'hub' ? '' : org.discovery.accountId,
    // The kind that a verify found, so that saving the form repeats it. The API view does not return the kind that a registration said,
    // so an organization that no verify has read yet has none here.
    discoveryKind: org.discovery.kind === 'hub' ? '' : org.discovery.isManagementAccount === true ? 'management' : org.discovery.isManagementAccount === false ? 'delegated_admin' : '',
    scope: wholeOrganization ? 'all' : 'ous',
    includeOus: wholeOrganization ? '' : include.join(', '),
    excludeOus: org.scope.excludeOuIds.join(', '),
    excludeAccounts: org.scope.excludeAccountIds.join(', '),
    includeManagement: org.scope.includeManagementAccount,
    regions: org.defaults.regions.join(', '),
    groups: org.defaults.allowedGroups.join(', '),
    syncEnabled: org.sync.enabled,
    rules: rulesToRows(org.rules),
  };
}

// Returns an error text per invalid field of the organization form, or an empty object when it can be submitted.
export function validateOrganization(orgId, form) {
  const errors = {};
  if (!isOrgId(String(orgId || '').trim())) errors.orgId = 'Enter an organization ID that starts with o-.';
  const alias = String(form.alias || '').trim();
  if (!alias) errors.alias = 'Enter a name that people will recognize.';
  else if (alias.length > 64) errors.alias = 'Use 64 characters or fewer.';
  if (form.discovery === 'other' && !isAccountId(String(form.discoveryAccountId || '').trim())) {
    errors.discoveryAccountId = 'Enter the 12-digit ID of the account that has the organization reader role.';
  }
  if (form.scope === 'ous') {
    const include = parseList(form.includeOus);
    if (include.length === 0) errors.includeOus = 'Enter at least one organizational unit, or choose The whole organization.';
    else if (include.length > MAX_INCLUDE_OUS) errors.includeOus = `Use ${MAX_INCLUDE_OUS} entries or fewer.`;
    else if (include.some((id) => !isRootOrOu(id))) errors.includeOus = 'Use organizational unit IDs such as ou-ab12-11111111, separated by commas.';
  }
  const excludeOus = parseList(form.excludeOus);
  if (excludeOus.length > MAX_EXCLUDE_OUS) errors.excludeOus = `Use ${MAX_EXCLUDE_OUS} entries or fewer.`;
  else if (excludeOus.some((id) => !isOuId(id))) errors.excludeOus = 'Use organizational unit IDs such as ou-ab12-11111111, separated by commas.';
  const excludeAccounts = parseList(form.excludeAccounts);
  if (excludeAccounts.length > MAX_EXCLUDE_ACCOUNTS) errors.excludeAccounts = `Use ${MAX_EXCLUDE_ACCOUNTS} accounts or fewer.`;
  else if (excludeAccounts.some((id) => !isAccountId(id))) errors.excludeAccounts = 'Use 12-digit account IDs, separated by commas.';
  const regions = parseList(form.regions);
  const badRegions = regions.filter((region) => !isRegionName(region));
  if (regions.length > MAX_DEFAULT_REGIONS) errors.regions = `Use ${MAX_DEFAULT_REGIONS} Regions or fewer.`;
  else if (badRegions.length > 0) errors.regions = `Not a Region name: ${badRegions.join(', ')}. Example: us-east-1.`;
  if (parseList(form.groups).length > MAX_DEFAULT_GROUPS) errors.groups = `Use ${MAX_DEFAULT_GROUPS} groups or fewer.`;
  const rows = Array.isArray(form.rules) ? form.rules : [];
  if (rows.length > MAX_RULES) errors.rules = `Use ${MAX_RULES} rules or fewer.`;
  else if (validateRules(rows).some((found) => Object.keys(found).length > 0)) errors.rules = 'Fix the OU rules marked below.';
  return errors;
}

// The body of PUT /organizations/{org_id}: the whole configuration, every scope field present (the API rejects a missing one).
// `discoveryRoleArn` is kept when an existing organization is edited; a hub-direct organization sends none.
export function buildOrganizationBody(form, { discoveryRoleArn = '' } = {}) {
  const hub = form.discovery === 'self';
  const body = {
    alias: String(form.alias || '').trim(),
    discovery_account_id: hub ? HUB_ID : String(form.discoveryAccountId || '').trim(),
    include_ou_ids: form.scope === 'all' ? [SELECT_ALL] : parseList(form.includeOus),
    exclude_ou_ids: parseList(form.excludeOus),
    exclude_account_ids: parseList(form.excludeAccounts),
    include_management_account: Boolean(form.includeManagement),
    default_allowed_groups: parseList(form.groups),
    rules: rowsToRules(form.rules),
    sync_enabled: form.syncEnabled !== false,
  };
  if (!hub && discoveryRoleArn) body.discovery_role_arn = discoveryRoleArn;
  // Optional. It lets the API name where the onboarding stack runs (DeployedIn) before a verify can find out.
  if (!hub && form.discoveryKind) body.discovery_account_kind = form.discoveryKind;
  const regions = parseList(form.regions);
  if (regions.length > 0) body.default_regions = regions;
  return body;
}
