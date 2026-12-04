// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The whole console against an API double that answers with the JSON the backend handlers produce (see src/testing/appFlow.js).
// This half walks Chat with a workload, the Add account or organization dialog, the workload wizard, the About page and every route.
import { NEW_ORG, ORG, TOTAL_ACCOUNTS, WORKLOAD, buttonByText, callsTo, installAppFlowHooks, linkByText, open, settle, text, tools, unlabelled } from '../testing/appFlow';

// jsdom cannot lay out charts or load the Markdown renderer; the data they are given is not what this walk checks.
jest.mock('../components/shared/QuotaUtilizationChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/dashboard/StatusDistributionChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/dashboard/StatusTrendChart', () => ({ __esModule: true, default: () => null }));
jest.mock('../components/shared/useStatusColors', () => ({ __esModule: true, default: () => ({ colors: {}, probe: null }) }));
jest.mock('../components/chat/MarkdownContent', () => ({ __esModule: true, default: ({ text }) => require('react').createElement('div', null, text) }));
jest.mock('../components/chat/CodeBlock', () => ({ __esModule: true, default: ({ code }) => require('react').createElement('pre', null, code) }));
jest.mock('../components/audit/AuditTrailButton', () => ({ __esModule: true, default: () => null }));

global.IS_REACT_ACT_ENVIRONMENT = true;

installAppFlowHooks();

describe('the console against the API', () => {
  test('Chat with a workload selected sends workload_id and no accounts, and shows the truncation notice and the cost line', async () => {
    // The choice is kept per user; it is set here the way the workload dashboard sets it.
    const page = await open('#/chat', { stored: { 'qs_workload_u-1': WORKLOAD } });

    expect(text()).toContain('Scoped to the workload "Checkout"');
    expect(unlabelled()).toEqual([]);
    const prompt = page.findPromptInput();
    await tools.act(async () => prompt.setTextareaValue('Which quota is closest to its limit?'));
    await tools.act(async () => prompt.findActionButton().click());
    await settle();

    const sent = callsTo('POST /query');
    expect(sent).toHaveLength(1);
    expect(sent[0].body.workload_id).toBe(WORKLOAD);
    expect(sent[0].body.accounts).toBeUndefined();
    expect(sent[0].body.message).toBe('Which quota is closest to its limit?');
    expect(text()).toContain('Checkout is closest to its vCPU limit.');
    expect(text()).toContain('about $0.03 (list-price estimate)');
    expect(text()).toContain('Your selection matches 140 accounts. Interactive questions and runs use the first 25.');
  });

  test('Add account or organization: a new organization id opens the organization wizard, and every field of the dialog and the wizard has a label', async () => {
    const wrapper = await open('#/accounts');

    await tools.act(async () => buttonByText(wrapper, 'Add account or organization').click());
    await settle();
    expect(document.body.textContent).toContain('Account ID or organization ID');
    expect(unlabelled(document.body)).toEqual([]);

    const page = tools.createWrapper(document.body);
    const dialog = page.findModal();
    await tools.act(async () => dialog.findContent().findInput().setInputValue(NEW_ORG));
    await tools.act(async () => dialog.findFooter().findButton('[class*="variant-primary"]').click());
    await settle();

    expect(document.body.textContent).toContain(NEW_ORG);
    expect(unlabelled(document.body)).toEqual([]);

    // Step 2 (scope and defaults) has the most fields: the radio groups, the OU boxes, the Regions and the groups.
    const wizard = tools.createWrapper(document.body).findWizard();
    await tools.act(async () => tools.createWrapper(document.body).findAllInputs()[0].setInputValue('Acme'));
    await tools.act(async () => wizard.findPrimaryButton().click());
    await settle();
    expect(document.body.textContent).toContain('Include the management account');
    expect(unlabelled(document.body)).toEqual([]);
    expect(callsTo('PUT /organizations/' + ORG)).toHaveLength(0);
  });

  test('Add account or organization: the id of the registered organization opens its edit form and sends no PUT', async () => {
    const wrapper = await open('#/accounts');

    await tools.act(async () => buttonByText(wrapper, 'Add account or organization').click());
    await settle();
    const dialog = tools.createWrapper(document.body).findModal();
    await tools.act(async () => dialog.findContent().findInput().setInputValue(ORG));
    await tools.act(async () => dialog.findFooter().findButton('[class*="variant-primary"]').click());
    await settle();

    expect(text()).toContain('Edit Acme');
    expect(text()).toContain('Acme is already registered');
    expect(text()).not.toContain('Add organization');
    expect(callsTo('PUT /organizations/' + ORG)).toHaveLength(0);
    expect(unlabelled()).toEqual([]);
  });

  test('creating a workload posts exactly the documented keys, with no revision, and lands on the new workload', async () => {
    const wrapper = await open('#/workloads/new');
    const next = async () => tools.act(async () => wrapper.findWizard().findPrimaryButton().click());
    const input = (label) => wrapper.findAllInputs().find((candidate) => candidate.findNativeInput().getElement().getAttribute('aria-label') === label);

    await tools.act(async () => wrapper.findAllInputs()[0].setInputValue('Payments'));
    await next();
    expect(unlabelled()).toEqual([]);
    await tools.act(async () => input('Add another service code').setInputValue('ec2'));
    await tools.act(async () => buttonByText(wrapper, 'Add').click());
    await next();
    expect(unlabelled()).toEqual([]);
    await next();
    expect(unlabelled()).toEqual([]);
    expect(text()).toContain('Payments');
    expect(text()).toContain(`This scope matches ${TOTAL_ACCOUNTS} accounts you can use`);
    await next();
    await settle();

    const created = callsTo('POST /workloads');
    expect(created).toHaveLength(1);
    expect(Object.keys(created[0].body).sort()).toEqual(['accounts', 'allowed_groups', 'description', 'name', 'regions', 'scan_enabled', 'services', 'watch_threshold_pct']);
    expect(created[0].body).toMatchObject({ name: 'Payments', services: ['ec2'], accounts: ['*'], regions: [], allowed_groups: [], watch_threshold_pct: 60, scan_enabled: true });
    expect(window.location.hash).toBe('#/workloads/payments-7c1d');
  });

  test('the About page states the model from GET /model, its price and the known limitation', async () => {
    await open('#/about');

    expect(callsTo('GET /model')).toHaveLength(1);
    expect(text()).toContain('AI model');
    expect(text()).toContain('global.anthropic.claude-sonnet-4-6');
    expect(text()).toContain('Global inference profile');
    expect(text()).toContain('$3.00 in / $15.00 out per million tokens');
    expect(text()).toContain('Same as chat');
    expect(text()).toContain('Data location: a global inference profile may process requests in any supported commercial Region; see docs/MODELS.md.');
    expect(text()).toContain('A service that lists no quotas needs a separate solution.');
    expect(text()).toContain('AWS Elemental Media Services');
  });

  test.each([
    ['#/dashboard', 'All workloads'],
    ['#/workloads', 'Create workload'],
    [`#/workloads/${WORKLOAD}`, 'Scan now'],
    [`#/workloads/${WORKLOAD}/edit`, 'Review and save'],
    ['#/workloads/new', 'Name and alert level'],
    ['#/accounts', 'Add account or organization'],
    ['#/chat', 'Ask about your quotas'],
    ['#/pipeline', 'Pipeline'],
    ['#/runs', 'Runs'],
    ['#/about', 'AI model'],
  ])('%s renders its page with labelled inputs and no console error', async (hash, expected) => {
    await open(hash);

    expect(window.location.hash).toBe(hash);
    expect(text()).toContain(expected);
    expect(text()).not.toContain('This page could not be displayed');
    expect(unlabelled()).toEqual([]);
  });
});
