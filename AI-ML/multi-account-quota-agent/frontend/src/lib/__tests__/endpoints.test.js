// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  createWorkload,
  deleteWorkload,
  fetchAccountSummary,
  fetchAccounts,
  fetchAccountsPage,
  fetchAuditEvents,
  fetchModel,
  fetchOrganization,
  fetchOrganizations,
  fetchOus,
  fetchRunDetail,
  fetchRunList,
  fetchWorkloadDashboard,
  fetchWorkloads,
  normalizeVerify,
  registerAccount,
  registerOrganization,
  removeAccount,
  removeOrganization,
  resolveSelectors,
  startFleetScan,
  startOrgSync,
  updateWorkload,
  verifyAccount,
  verifyOrganization,
} from '../endpoints';
import { configure, jsonResponse, storeTokens } from '../../testing/helpers';

beforeEach(() => {
  localStorage.clear();
  configure();
  storeTokens();
  global.fetch = jest.fn();
});

const lastCall = () => {
  const [url, init] = fetch.mock.calls[fetch.mock.calls.length - 1];
  return { path: url.replace('https://api.example.com/prod', ''), method: init.method, body: init.body ? JSON.parse(init.body) : undefined };
};

describe('accounts endpoints', () => {
  test('fetchAccounts reads GET /accounts', async () => {
    fetch.mockResolvedValue(jsonResponse({ accounts: [{ account_id: '222222222222', alias: 'Prod', status: 'active', regions: ['us-east-1'] }] }));
    const accounts = await fetchAccounts();
    expect(lastCall()).toMatchObject({ path: '/accounts', method: 'GET' });
    expect(accounts[0]).toMatchObject({ id: '222222222222', alias: 'Prod' });
  });

  test('registerAccount sends the documented body and returns the one-time external id and deploy command', async () => {
    fetch.mockResolvedValue(
      jsonResponse({ external_id: 'ext-abc', spoke_template_url: 'https://s3/t.yaml', deploy_command: 'aws cloudformation deploy ...', verify: { ok: false, error: 'AccessDenied' } })
    );

    const result = await registerAccount('222222222222', { alias: 'Prod', regions: ['us-east-1'], allowedGroups: ['platform'] });

    expect(lastCall()).toEqual({ path: '/accounts/222222222222', method: 'PUT', body: { alias: 'Prod', regions: ['us-east-1'], allowed_groups: ['platform'] } });
    expect(result).toMatchObject({ externalId: 'ext-abc', deployCommand: 'aws cloudformation deploy ...', templateUrl: 'https://s3/t.yaml', verify: { ok: false, message: 'AccessDenied' } });
  });

  test('registerAccount reports whether the account was new: false when it existed, null when the API does not say', async () => {
    fetch.mockResolvedValue(jsonResponse({ created: false }));
    expect(await registerAccount('222222222222', { alias: 'P', regions: [], allowedGroups: [] })).toMatchObject({ created: false, externalId: '', deployCommand: '' });
    fetch.mockResolvedValue(jsonResponse({ created: true, external_id: 'e' }));
    expect(await registerAccount('222222222222', { alias: 'P', regions: [], allowedGroups: [] })).toMatchObject({ created: true, externalId: 'e' });
    fetch.mockResolvedValue(jsonResponse({ external_id: 'e' }));
    expect((await registerAccount('222222222222', { alias: 'P', regions: [], allowedGroups: [] })).created).toBeNull();
  });

  test('registerAccount includes role_arn only when one is given', async () => {
    fetch.mockResolvedValue(jsonResponse({ external_id: 'e' }));
    await registerAccount('222222222222', { alias: 'P', regions: [], allowedGroups: [], roleArn: 'arn:aws:iam::222222222222:role/Custom' });
    expect(lastCall().body.role_arn).toBe('arn:aws:iam::222222222222:role/Custom');
  });

  test('a refused registration throws the server message with the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'forbidden', message: 'Only approvers can register accounts', correlation_id: 'srv-12345678' }, { status: 403 }));
    await expect(registerAccount('222222222222', { alias: 'P', regions: [], allowedGroups: [] })).rejects.toMatchObject({
      status: 403,
      message: 'Only approvers can register accounts. Reference: srv-12345678.',
    });
  });

  test('verifyAccount posts to the verify route and reads the result either at the top level or under verify', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ status: 'active', last_verified_at: 'x' }));
    await expect(verifyAccount('222222222222')).resolves.toEqual({ ok: true, message: '' });
    expect(lastCall()).toMatchObject({ path: '/accounts/222222222222/verify', method: 'POST' });
    fetch.mockResolvedValueOnce(jsonResponse({ verify: { ok: false, message: 'Role not found' } }));
    await expect(verifyAccount('222222222222')).resolves.toEqual({ ok: false, message: 'Role not found' });
  });

  test('removeAccount accepts 204 and fails on an error status', async () => {
    fetch.mockResolvedValueOnce(jsonResponse(undefined, { status: 204 }));
    await expect(removeAccount('222222222222')).resolves.toBeUndefined();
    expect(lastCall()).toMatchObject({ path: '/accounts/222222222222', method: 'DELETE' });
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'not_found' }, { status: 404 }));
    await expect(removeAccount('222222222222')).rejects.toMatchObject({ status: 404 });
  });

  test('normalizeVerify understands the status forms the registry uses', () => {
    expect(normalizeVerify({ status: 'active' }).ok).toBe(true);
    expect(normalizeVerify({ status: 'error', last_error: 'AccessDenied' })).toEqual({ ok: false, message: 'AccessDenied' });
    expect(normalizeVerify(null)).toBeNull();
  });
});

describe('runs and fleet endpoints', () => {
  test('fetchRunList asks for the limit and normalizes', async () => {
    fetch.mockResolvedValue(jsonResponse({ runs: [{ pipeline_id: 'p-1', ended_at: '2026-10-09T10:00:00Z' }] }));
    const runs = await fetchRunList(5);
    expect(lastCall().path).toBe('/pipeline/runs?limit=5');
    expect(runs).toHaveLength(1);
  });

  test('fetchRunDetail encodes the id and keeps the correlation id', async () => {
    fetch.mockResolvedValue(jsonResponse({ pipeline_id: 'p-1', correlation_id: 'srv-12345678', steps: [] }));
    const run = await fetchRunDetail('p-1');
    expect(lastCall().path).toBe('/pipeline/status?pipeline_id=p-1');
    expect(run.correlation_id).toBe('srv-12345678');
  });

  test('startFleetScan posts to /fleet/scan and returns the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ correlation_id: 'scan-12345678', message: 'Scan started.' }, { status: 202 }));
    await expect(startFleetScan()).resolves.toEqual({ correlationId: 'scan-12345678', status: '', message: 'Scan started.' });
    expect(lastCall()).toMatchObject({ path: '/fleet/scan', method: 'POST' });
  });

  test('a 403 on the fleet scan is a readable error', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'forbidden' }, { status: 403 }));
    await expect(startFleetScan()).rejects.toMatchObject({ status: 403, message: expect.stringMatching(/^forbidden\. Reference: /) });
  });
});

describe('audit endpoint', () => {
  test('fetchAuditEvents reads GET /audit/events for one correlation id and returns the events oldest first', async () => {
    fetch.mockResolvedValue(
      jsonResponse({
        queried_correlation_id: 'corr-12345678',
        events: [
          { event_id: 'b', ts: '2026-10-09T08:00:02.000000Z', action: 'pipeline.completed', outcome: 'success' },
          { event_id: 'a', ts: '2026-10-09T08:00:01.000000Z', action: 'pipeline.started', outcome: 'success' },
        ],
      })
    );
    const events = await fetchAuditEvents('corr-12345678');
    expect(lastCall()).toMatchObject({ path: '/audit/events?correlation_id=corr-12345678', method: 'GET' });
    expect(events.map((event) => event.action)).toEqual(['pipeline.started', 'pipeline.completed']);
  });

  test('an answer without events is an empty list', async () => {
    fetch.mockResolvedValue(jsonResponse({ queried_correlation_id: 'corr-12345678', events: [] }));
    await expect(fetchAuditEvents('corr-12345678')).resolves.toEqual([]);
  });

  test('a refusal throws the server message with the status and the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'forbidden', message: 'Not allowed', correlation_id: 'srv-12345678' }, { status: 403 }));
    await expect(fetchAuditEvents('corr-12345678')).rejects.toMatchObject({ status: 403, message: 'Not allowed. Reference: srv-12345678.' });
  });
});

// The fetchers for paged accounts, organizations, workloads and the model: the path, method and body each one sends, and that each resolves normalized data.
describe('paged accounts', () => {
  test('fetchAccountsPage sends only the filters that are given and resolves accounts, total and the next token', async () => {
    fetch.mockResolvedValue(jsonResponse({ accounts: [{ account_id: '222222222222', alias: 'Prod' }], total: 250, next_token: 'abc' }));

    const page = await fetchAccountsPage({ limit: 100, q: 'prod', orgId: 'o-abcde12345', status: 'pending_role' });

    expect(lastCall()).toEqual({ path: '/accounts?limit=100&q=prod&org_id=o-abcde12345&status=pending_role', method: 'GET', body: undefined });
    expect(page).toMatchObject({ total: 250, nextToken: 'abc' });
    expect(page.accounts[0]).toMatchObject({ id: '222222222222', alias: 'Prod' });
  });

  test('fetchAccountsPage with no filter reads GET /accounts and falls back to the page size for the total', async () => {
    fetch.mockResolvedValue(jsonResponse({ accounts: [{ account_id: 'self', alias: 'This account', is_hub: true }] }));
    expect(await fetchAccountsPage()).toMatchObject({ total: 1, nextToken: '' });
    expect(lastCall().path).toBe('/accounts');
  });

  test('fetchAccountSummary reads GET /accounts/summary', async () => {
    fetch.mockResolvedValue(jsonResponse({ total: 3, standalone: 1, organizations: [{ org_id: 'o-abcde12345' }] }));
    expect(await fetchAccountSummary()).toMatchObject({ total: 3, standalone: 1 });
    expect(lastCall()).toMatchObject({ path: '/accounts/summary', method: 'GET' });
  });

  test('resolveSelectors posts the selectors and the limit', async () => {
    fetch.mockResolvedValue(jsonResponse({ account_ids: ['self', '222222222222'], matched: 40, truncated: true }));
    expect(await resolveSelectors(['*'], 25)).toEqual({ accountIds: ['self', '222222222222'], matched: 40, truncated: true });
    expect(lastCall()).toEqual({ path: '/accounts/resolve', method: 'POST', body: { selectors: ['*'], limit: 25 } });
    await resolveSelectors(['o-abcde12345/ou-ab12-11111111']);
    expect(lastCall().body).toEqual({ selectors: ['o-abcde12345/ou-ab12-11111111'] });
  });
});

describe('organizations', () => {
  const ORG = 'o-abcde12345';

  test('fetchOrganizations and fetchOrganization read the organization routes', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ organizations: [{ org_id: ORG, alias: 'Acme' }], limit: 10, enabled: true }));
    const result = await fetchOrganizations();
    expect(lastCall()).toMatchObject({ path: '/organizations', method: 'GET' });
    expect(result).toMatchObject({ enabled: true, limit: 10 });
    expect(result.organizations[0]).toMatchObject({ orgId: ORG, alias: 'Acme' });

    fetch.mockResolvedValueOnce(jsonResponse({ organization: { org_id: ORG, alias: 'Acme' } }));
    expect(await fetchOrganization(ORG)).toMatchObject({ orgId: ORG });
    expect(lastCall()).toMatchObject({ path: `/organizations/${ORG}`, method: 'GET' });
  });

  test('registerOrganization puts the body and returns the one-time external id, the commands and the verify result', async () => {
    fetch.mockResolvedValue(
      jsonResponse({
        organization: { org_id: ORG, alias: 'Acme' },
        created: true,
        external_id: 'ext-abcdef0123456789',
        onboarding: { template_file: 'spoke/multi-account-quota-agent-org-onboarding.template.yaml', deploy_command: 'aws cloudformation deploy ...' },
        verify: { ok: false, error: 'The organization reader role could not be assumed.' },
        sync_recommended: true,
      })
    );
    const body = { alias: 'Acme', discovery_account_id: '111122223333', include_ou_ids: ['*'] };

    const result = await registerOrganization(ORG, body);

    expect(lastCall()).toEqual({ path: `/organizations/${ORG}`, method: 'PUT', body });
    expect(result).toMatchObject({ created: true, externalId: 'ext-abcdef0123456789', syncRecommended: true, verify: { ok: false } });
    expect(result.onboarding).toMatchObject({ templateFile: 'spoke/multi-account-quota-agent-org-onboarding.template.yaml', deployCommand: 'aws cloudformation deploy ...' });
  });

  test('removeOrganization sends the members mode and resolves the counts', async () => {
    fetch.mockResolvedValue(jsonResponse({ org_id: ORG, removed: true, members: 'remove', members_affected: 12, external_id_retained: true }));
    expect(await removeOrganization(ORG, 'remove')).toEqual({ orgId: ORG, removed: true, members: 'remove', membersAffected: 12, externalIdRetained: true });
    expect(lastCall()).toMatchObject({ path: `/organizations/${ORG}?members=remove`, method: 'DELETE' });
    await removeOrganization(ORG);
    expect(lastCall().path).toBe(`/organizations/${ORG}`);
  });

  test('fetchOus resolves the tree', async () => {
    fetch.mockResolvedValue(jsonResponse({ ous: [{ ou_id: 'ou-ab12-11111111', name: 'Prod', parent_id: 'r-ab12', path: ['ou-ab12-11111111'], accounts: 4 }, { name: 'no id' }] }));
    expect(await fetchOus(ORG)).toEqual([{ ouId: 'ou-ab12-11111111', name: 'Prod', parentId: 'r-ab12', path: ['ou-ab12-11111111'], accounts: 4 }]);
    expect(lastCall()).toMatchObject({ path: `/organizations/${ORG}/ous`, method: 'GET' });
  });

  test('startOrgSync sends only the options that are given, in the API field names', async () => {
    fetch.mockResolvedValue(jsonResponse({ sync_id: 'sync-1', status: 'queued', organization: { org_id: ORG } }, { status: 202 }));
    expect(await startOrgSync(ORG, { import: true, confirmDepartures: false })).toMatchObject({ syncId: 'sync-1', status: 'queued' });
    expect(lastCall()).toEqual({ path: `/organizations/${ORG}/sync`, method: 'POST', body: { confirm_departures: false, import: true } });
    await startOrgSync(ORG, { verify: true, confirmGroupWidening: true });
    expect(lastCall().body).toEqual({ verify: true, confirm_group_widening: true });
    await startOrgSync(ORG);
    expect(lastCall().body).toEqual({});
  });

  test('verifyOrganization posts to the verify route', async () => {
    fetch.mockResolvedValue(jsonResponse({ verify: { ok: true, status: 'ok' }, organization: { org_id: ORG } }));
    expect(await verifyOrganization(ORG)).toMatchObject({ verify: { ok: true }, organization: { orgId: ORG } });
    expect(lastCall()).toMatchObject({ path: `/organizations/${ORG}/verify`, method: 'POST' });
  });

  test('an organization route that is refused throws the server message with the reference', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'organizations_disabled', message: 'Organization onboarding is off.', correlation_id: 'srv-12345678' }, { status: 409 }));
    await expect(registerOrganization(ORG, {})).rejects.toMatchObject({ status: 409, message: 'Organization onboarding is off. Reference: srv-12345678.' });
  });
});

describe('workloads', () => {
  test('fetchWorkloads reads GET /workloads', async () => {
    fetch.mockResolvedValue(jsonResponse({ workloads: [{ workload_id: 'all', name: 'All accounts', virtual: true }, { workload_id: 'shop-ab12', name: 'Shop' }], limits: { max_workloads: 50 }, scan: null }));
    const result = await fetchWorkloads();
    expect(lastCall()).toMatchObject({ path: '/workloads', method: 'GET' });
    expect(result.workloads.map((w) => w.workloadId)).toEqual(['all', 'shop-ab12']);
    expect(result).toMatchObject({ limits: { maxWorkloads: 50 }, scan: null });
  });

  test('fetchWorkloadDashboard sends trend_days only when given', async () => {
    fetch.mockResolvedValue(jsonResponse({ workload: { workload_id: 'shop-ab12', name: 'Shop' }, snapshot: null, trend: null, scan: { interval_seconds: 10800 } }));
    const result = await fetchWorkloadDashboard('shop-ab12', { trendDays: 7 });
    expect(lastCall()).toMatchObject({ path: '/workloads/shop-ab12/dashboard?trend_days=7', method: 'GET' });
    expect(result).toMatchObject({ snapshot: null, trend: null, scanIntervalSeconds: 10800 });
    expect(result.workload).toMatchObject({ workloadId: 'shop-ab12', name: 'Shop' });
    await fetchWorkloadDashboard('shop-ab12');
    expect(lastCall().path).toBe('/workloads/shop-ab12/dashboard');
  });

  test('create, update and delete use POST, PUT and DELETE and resolve the workload and the warnings', async () => {
    fetch.mockResolvedValue(jsonResponse({ workload: { workload_id: 'shop-ab12', name: 'Shop' }, warnings: [{ code: 'unknown_service_code', message: 'x' }] }, { status: 201 }));
    const body = { name: 'Shop', services: ['ec2'], accounts: ['*'] };
    expect(await createWorkload(body)).toMatchObject({ workload: { workloadId: 'shop-ab12' }, warnings: [{ code: 'unknown_service_code' }] });
    expect(lastCall()).toEqual({ path: '/workloads', method: 'POST', body });

    await updateWorkload('shop-ab12', { ...body, revision: 2 });
    expect(lastCall()).toEqual({ path: '/workloads/shop-ab12', method: 'PUT', body: { ...body, revision: 2 } });

    fetch.mockResolvedValue(jsonResponse({ workload_id: 'shop-ab12', removed: true }));
    expect(await deleteWorkload('shop-ab12')).toEqual({ workloadId: 'shop-ab12', removed: true });
    expect(lastCall()).toMatchObject({ path: '/workloads/shop-ab12', method: 'DELETE' });
  });

  test('an id that needs escaping is escaped in the path', async () => {
    fetch.mockResolvedValue(jsonResponse({ workload_id: 'a/b', removed: true }));
    await deleteWorkload('a/b');
    expect(lastCall().path).toBe('/workloads/a%2Fb');
  });

  test('a hidden or unknown workload is a readable 404', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'workload_not_found', message: 'Workload not found' }, { status: 404 }));
    await expect(fetchWorkloadDashboard('nope-0000')).rejects.toMatchObject({ status: 404 });
  });
});

describe('fleet scan and model', () => {
  test('startFleetScan still posts {} by default and posts workload_id for one workload', async () => {
    fetch.mockResolvedValue(jsonResponse({ status: 'started', mode: 'async', workload_id: 'shop-ab12' }, { status: 202 }));
    await startFleetScan();
    expect(lastCall()).toEqual({ path: '/fleet/scan', method: 'POST', body: {} });
    await startFleetScan({ workloadId: 'shop-ab12' });
    expect(lastCall()).toEqual({ path: '/fleet/scan', method: 'POST', body: { workload_id: 'shop-ab12' } });
  });

  test('a 409 on a repeated scan request is a readable error', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'scan_already_requested', message: 'A scan was requested a moment ago.' }, { status: 409 }));
    await expect(startFleetScan({ workloadId: 'shop-ab12' })).rejects.toMatchObject({ status: 409, message: expect.stringMatching(/^A scan was requested a moment ago\./) });
  });

  test('fetchModel reads GET /model and keeps both roles, also for an invalid configuration', async () => {
    fetch.mockResolvedValue(
      jsonResponse({ chat: { status: 'invalid', reason: 'not_configured', message: 'No model is configured.' }, scan: { status: 'invalid', reason: 'not_configured', message: 'x', same_as_chat: true } })
    );
    const model = await fetchModel();
    expect(lastCall()).toMatchObject({ path: '/model', method: 'GET' });
    expect(model.chat).toMatchObject({ status: 'invalid', reason: 'not_configured' });
    expect(model.scan.sameAsChat).toBe(true);
  });
});

describe('refusals carry the error name and the body', () => {
  test('an ApiError has the error name of the body as its code and the whole body as details', async () => {
    fetch.mockResolvedValue(jsonResponse({ error: 'invalid_workload', message: 'Fix the fields.', fields: { name: 'Enter a name.' }, correlation_id: 'srv-12345678' }, { status: 400 }));
    const error = await createWorkload({}).catch((err) => err);
    expect(error).toMatchObject({ status: 400, code: 'invalid_workload', correlationId: 'srv-12345678' });
    expect(error.details.fields).toEqual({ name: 'Enter a name.' });
  });

  test('scan_already_requested and revision_conflict are told apart by code', async () => {
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'scan_already_requested', message: 'A scan was requested.' }, { status: 409 }));
    await expect(startFleetScan({ workloadId: 'shop-ab12' })).rejects.toMatchObject({ status: 409, code: 'scan_already_requested' });
    fetch.mockResolvedValueOnce(jsonResponse({ error: 'revision_conflict', message: 'Changed.', current_revision: 5 }, { status: 409 }));
    await expect(updateWorkload('shop-ab12', { revision: 4 })).rejects.toMatchObject({ status: 409, code: 'revision_conflict', details: { current_revision: 5 } });
  });

  test('a body without an error name leaves the code empty, as before', async () => {
    fetch.mockResolvedValue(jsonResponse({ message: 'Nope' }, { status: 500 }));
    await expect(fetchAccounts()).rejects.toMatchObject({ status: 500, code: '' });
  });

  test('startFleetScan reads the correlation id of the body, and an absent one is empty', async () => {
    fetch.mockResolvedValue(jsonResponse({ status: 'started', mode: 'async', workload_id: 'shop-ab12', correlation_id: 'scan-1234abcd' }, { status: 202 }));
    expect(await startFleetScan({ workloadId: 'shop-ab12' })).toMatchObject({ correlationId: 'scan-1234abcd', status: 'started' });
  });

  test('a scan can be aborted with the signal it was given', async () => {
    const controller = new AbortController();
    fetch.mockResolvedValue(jsonResponse({ status: 'started' }, { status: 202 }));
    await startFleetScan({ workloadId: 'shop-ab12', signal: controller.signal });
    expect(fetch.mock.calls[fetch.mock.calls.length - 1][1].signal).toBe(controller.signal);
  });
});
