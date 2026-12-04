// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Hash routing of the application root: boot from the hash, canonical hashes, nested workload routes, the back button
// (hashchange), navigation by page id or route object, and the workload name in the breadcrumbs.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import App from '../App';
import * as endpoints from '../lib/endpoints';
import { normalizeWorkloadList } from '../lib/workloads';
import { fakeJwt, jsonResponse, storeTokens } from '../testing/helpers';
import { rawList, rawWorkload } from '../testing/workloadFixtures';

jest.mock('../lib/endpoints');
// Each page shows the props that the router gave it, which is what these tests are about.
jest.mock('../pages/DashboardPage', () => ({ __esModule: true, default: ({ onNavigate }) => require('react').createElement('div', { 'data-page': 'dashboard' }, require('react').createElement('button', { onClick: () => onNavigate('pipeline') }, 'to pipeline'), require('react').createElement('button', { onClick: () => onNavigate({ page: 'workloads', view: 'detail', workloadId: 'abc-1234' }) }, 'to workload')) }));
jest.mock('../pages/PipelinePage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'pipeline' }) }));
jest.mock('../pages/ChatPage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'chat' }) }));
jest.mock('../pages/RunsPage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'runs' }) }));
jest.mock('../pages/AccountsPage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'accounts' }) }));
jest.mock('../pages/AboutPage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'about' }) }));
jest.mock('../pages/WorkloadsPage', () => ({ __esModule: true, default: ({ approver }) => require('react').createElement('div', { 'data-page': 'workloads-list', 'data-approver': String(approver) }) }));
jest.mock('../pages/WorkloadDashboardPage', () => ({ __esModule: true, default: ({ workloadId }) => require('react').createElement('div', { 'data-page': 'workload-dashboard', 'data-id': workloadId }) }));
jest.mock('../pages/WorkloadFormPage', () => ({ __esModule: true, default: ({ workloadId }) => require('react').createElement('div', { 'data-page': 'workload-form', 'data-id': workloadId }) }));

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

beforeAll(() => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
  localStorage.clear();
  window.scrollTo = jest.fn();
  storeTokens({ idToken: fakeJwt({ sub: 'u-1', email: 'a@example.com', 'cognito:groups': ['quota-approvers'] }) });
});

beforeEach(() => {
  jest.resetAllMocks();
  // Only /config.json is fetched: the pages are replaced and the directories use the mocked endpoints.
  global.fetch = jest.fn(async () => jsonResponse({ apiEndpoint: 'https://api.example.com/prod', cognito: { domain: 'https://auth.example.com', clientId: 'client-1' } }));
  endpoints.fetchAccounts.mockResolvedValue([]);
  endpoints.fetchWorkloads.mockResolvedValue(normalizeWorkloadList(rawList({ workloads: [rawWorkload({ workload_id: 'abc-1234', name: 'Checkout' })] })));
  window.history.replaceState(null, '', '/');
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

async function boot(hash) {
  window.history.replaceState(null, '', `/${hash}`);
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<App />);
  });
  // The first render shows a spinner until the boot promise settles.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return createWrapper(container);
}

const page = () => {
  const node = container.querySelector('[data-page]');
  return node ? node.getAttribute('data-page') : null;
};
const idOf = () => container.querySelector('[data-page]').getAttribute('data-id');
const crumbs = (wrapper) => wrapper.findBreadcrumbGroup().findBreadcrumbLinks().map((link) => link.getElement().textContent.trim());
// jsdom reports a hash change on a later task, so a click waits one as well.
const click = async (element) => {
  await act(async () => {
    element.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};
const changeHash = async (hash) => {
  await act(async () => {
    window.location.hash = hash;
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

describe('boot', () => {
  test('an empty hash is the dashboard and the address bar becomes canonical without a history entry', async () => {
    const before = window.history.length;
    await boot('');
    expect(page()).toBe('dashboard');
    expect(window.location.hash).toBe('#/dashboard');
    expect(window.history.length).toBe(before);
  });

  test.each([
    ['#/pipeline', 'pipeline'],
    ['#/chat', 'chat'],
    ['#/runs', 'runs'],
    ['#/accounts', 'accounts'],
    ['#/about', 'about'],
    ['#/workloads', 'workloads-list'],
  ])('%s shows %s', async (hash, expected) => {
    await boot(hash);
    expect(page()).toBe(expected);
    expect(window.location.hash).toBe(hash);
  });

  test('a workload dashboard hash is not rewritten', async () => {
    await boot('#/workloads/abc-1234');
    expect(page()).toBe('workload-dashboard');
    expect(idOf()).toBe('abc-1234');
    expect(window.location.hash).toBe('#/workloads/abc-1234');
  });

  test('the edit and create hashes are not rewritten either', async () => {
    await boot('#/workloads/abc-1234/edit');
    expect(page()).toBe('workload-form');
    expect(idOf()).toBe('abc-1234');
    expect(window.location.hash).toBe('#/workloads/abc-1234/edit');
    await act(async () => root.unmount());
    container.remove();
    await boot('#/workloads/new');
    expect(page()).toBe('workload-form');
    expect(idOf()).toBe('');
    expect(window.location.hash).toBe('#/workloads/new');
  });

  test('a bad hash is canonicalised: unknown page to the dashboard, malformed workload id to the list', async () => {
    await boot('#/nope');
    expect(page()).toBe('dashboard');
    expect(window.location.hash).toBe('#/dashboard');
    await act(async () => root.unmount());
    container.remove();
    await boot('#/workloads/NOT-AN-ID');
    expect(page()).toBe('workloads-list');
    expect(window.location.hash).toBe('#/workloads');
  });

  test('the approver flag reaches the pages', async () => {
    await boot('#/workloads');
    expect(container.querySelector('[data-page]').getAttribute('data-approver')).toBe('true');
  });

  test('the workload directory is loaded once for the signed-in user', async () => {
    await boot('#/dashboard');
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
  });
});

describe('navigation', () => {
  test('hashchange (the back button, a shared link) changes the page', async () => {
    await boot('#/dashboard');
    await changeHash('#/runs');
    expect(page()).toBe('runs');
    await changeHash('#/workloads/abc-1234');
    expect(page()).toBe('workload-dashboard');
    expect(idOf()).toBe('abc-1234');
    await changeHash('#/workloads/abc-1234/edit');
    expect(page()).toBe('workload-form');
    await changeHash('#/bogus');
    expect(page()).toBe('dashboard');
    expect(window.location.hash).toBe('#/dashboard');
  });

  test('navigate takes a page id and a route object', async () => {
    await boot('#/dashboard');
    await click(container.querySelectorAll('[data-page] button')[0]);
    expect(window.location.hash).toBe('#/pipeline');
    expect(page()).toBe('pipeline');
    await changeHash('#/dashboard');
    await click(container.querySelectorAll('[data-page] button')[1]);
    expect(window.location.hash).toBe('#/workloads/abc-1234');
    expect(page()).toBe('workload-dashboard');
  });

  test('a side navigation click routes in place', async () => {
    const wrapper = await boot('#/dashboard');
    await click(wrapper.findSideNavigation().findLinkByHref('#/workloads').getElement());
    expect(window.location.hash).toBe('#/workloads');
    expect(page()).toBe('workloads-list');
  });

  test('the window scrolls to the top when the route changes', async () => {
    await boot('#/dashboard');
    window.scrollTo.mockClear();
    await changeHash('#/about');
    expect(window.scrollTo).toHaveBeenCalledWith(0, 0);
  });
});

describe('breadcrumbs and title', () => {
  test('a workload route has three crumbs ending in the name of the workload', async () => {
    const wrapper = await boot('#/workloads/abc-1234');
    expect(crumbs(wrapper)).toEqual(['Multi-Account Quota Agent', 'Workloads', 'Checkout']);
    expect(wrapper.findSideNavigation().findActiveLink().getElement().getAttribute('href')).toBe('#/workloads');
    expect(document.title).toBe('Workloads - Multi-Account Quota Agent');
  });

  test('the edit route says Edit and the name; create says Create workload', async () => {
    const wrapper = await boot('#/workloads/abc-1234/edit');
    expect(crumbs(wrapper)).toEqual(['Multi-Account Quota Agent', 'Workloads', 'Edit Checkout']);
    await changeHash('#/workloads/new');
    expect(crumbs(wrapper)).toEqual(['Multi-Account Quota Agent', 'Workloads', 'Create workload']);
  });

  test('the id stands in for the name of a workload the directory does not know', async () => {
    const wrapper = await boot('#/workloads/zzz-0000');
    expect(crumbs(wrapper)).toEqual(['Multi-Account Quota Agent', 'Workloads', 'zzz-0000']);
  });

  test('a top-level page has two crumbs and its own title', async () => {
    const wrapper = await boot('#/about');
    expect(crumbs(wrapper)).toEqual(['Multi-Account Quota Agent', 'About']);
    expect(document.title).toBe('About - Multi-Account Quota Agent');
  });
});
