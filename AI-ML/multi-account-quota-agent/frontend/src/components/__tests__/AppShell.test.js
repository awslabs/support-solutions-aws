// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The shell: the side navigation lists the pages in order, a nested workload route marks Workloads and shows three breadcrumbs,
// and a followed link is routed in place as a route object.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import AppShell from '../AppShell';
import { CONFIG } from '../../lib/config';
import { pageBreadcrumbs } from '../../lib/routes';

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const onNavigate = jest.fn();

async function render(props) {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(
      <AppShell user={{ email: 'a@example.com' }} onNavigate={onNavigate} onSignOut={jest.fn()} notifications={[]} {...props}>
        <p>content</p>
      </AppShell>
    );
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
  global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

// The header of the side navigation links to the app root; the items are the other links.
const navLinks = (wrapper) => wrapper.findSideNavigation().findAll('a[href^="#/"]').filter((link) => link.getElement().getAttribute('href') !== '#/');
const linkHrefs = (wrapper) => navLinks(wrapper).map((link) => link.getElement().getAttribute('href'));
const crumbTexts = (wrapper) => wrapper.findBreadcrumbGroup().findBreadcrumbLinks().map((link) => link.getElement().textContent.trim());
const activeHref = (wrapper) => {
  const active = wrapper.findSideNavigation().findActiveLink();
  return active ? active.getElement().getAttribute('href') : null;
};

describe('AppShell', () => {
  test('the side navigation lists the seven pages in order', async () => {
    const wrapper = await render({ activeRoute: { page: 'dashboard', view: '', workloadId: '' } });
    expect(linkHrefs(wrapper)).toEqual(['#/dashboard', '#/workloads', '#/pipeline', '#/chat', '#/runs', '#/accounts', '#/about']);
    expect(navLinks(wrapper).map((link) => link.getElement().textContent.trim())).toEqual([
      'Dashboard', 'Workloads', 'Pipeline', 'Chat', 'Runs', 'Accounts', 'About',
    ]);
  });

  test('a top-level page has two breadcrumbs and is the current page', async () => {
    const wrapper = await render({ activeRoute: { page: 'accounts', view: '', workloadId: '' } });
    expect(crumbTexts(wrapper)).toEqual([CONFIG.branding.appName, 'Accounts']);
    expect(activeHref(wrapper)).toBe('#/accounts');
  });

  test('a nested workload route marks Workloads and shows three breadcrumbs', async () => {
    const route = { page: 'workloads', view: 'detail', workloadId: 'abc-1234' };
    const wrapper = await render({ activeRoute: route, breadcrumbs: pageBreadcrumbs(route, 'Checkout') });
    expect(activeHref(wrapper)).toBe('#/workloads');
    expect(crumbTexts(wrapper)).toEqual([CONFIG.branding.appName, 'Workloads', 'Checkout']);
  });

  test('without crumbs of its own the shell builds them from the route, and the old page id still works', async () => {
    const wrapper = await render({ activeRoute: { page: 'workloads', view: 'new', workloadId: '' } });
    expect(crumbTexts(wrapper)).toEqual([CONFIG.branding.appName, 'Workloads', 'Create workload']);
    await act(async () => root.unmount());
    container.remove();
    const legacy = await render({ activePage: 'chat' });
    expect(crumbTexts(legacy)).toEqual([CONFIG.branding.appName, 'Chat']);
    expect(activeHref(legacy)).toBe('#/chat');
  });

  test('a followed link is routed in place as a route object', async () => {
    const wrapper = await render({ activeRoute: { page: 'workloads', view: 'detail', workloadId: 'abc-1234' }, breadcrumbs: pageBreadcrumbs({ page: 'workloads', view: 'detail', workloadId: 'abc-1234' }, 'Checkout') });
    await act(async () => wrapper.findSideNavigation().findLinkByHref('#/chat').click());
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'chat', view: '', workloadId: '' });
    await act(async () => wrapper.findBreadcrumbGroup().findBreadcrumbLink(2).click());
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'workloads', view: 'list', workloadId: '' });
  });

  test('the brand link goes to the dashboard', async () => {
    const wrapper = await render({ activeRoute: { page: 'chat', view: '', workloadId: '' } });
    await act(async () => wrapper.findTopNavigation().findIdentityLink().click());
    expect(onNavigate).toHaveBeenLastCalledWith({ page: 'dashboard', view: '', workloadId: '' });
  });
});
