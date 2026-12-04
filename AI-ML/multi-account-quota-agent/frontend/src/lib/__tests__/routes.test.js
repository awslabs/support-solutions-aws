// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The hash routes: what each hash stands for, the canonical hash of each route, and the breadcrumbs of nested routes.
import { CONFIG } from '../config';
import { PAGES, hashFor, isWorkloadId, pageBreadcrumbs, pageLabel, parseHash, routeFromHref, sameRoute } from '../routes';

const route = (page, view = '', workloadId = '') => ({ page, view, workloadId });

describe('parseHash', () => {
  test('every page id is a route of its own, and the page order is the one of the side navigation', () => {
    expect(PAGES.map((page) => page.id)).toEqual(['dashboard', 'workloads', 'pipeline', 'chat', 'runs', 'accounts', 'about']);
    expect(PAGES.map((page) => page.label)).toEqual(['Dashboard', 'Workloads', 'Pipeline', 'Chat', 'Runs', 'Accounts', 'About']);
    ['dashboard', 'pipeline', 'chat', 'runs', 'accounts', 'about'].forEach((page) => expect(parseHash(`#/${page}`)).toEqual(route(page)));
  });

  test('the workload routes', () => {
    expect(parseHash('#/workloads')).toEqual(route('workloads', 'list'));
    expect(parseHash('#/workloads/')).toEqual(route('workloads', 'list'));
    expect(parseHash('#/workloads/new')).toEqual(route('workloads', 'new'));
    expect(parseHash('#/workloads/abc-1234')).toEqual(route('workloads', 'detail', 'abc-1234'));
    expect(parseHash('#/workloads/all')).toEqual(route('workloads', 'detail', 'all'));
    expect(parseHash('#/workloads/abc-1234/edit')).toEqual(route('workloads', 'edit', 'abc-1234'));
    expect(parseHash('#/workloads/all/edit')).toEqual(route('workloads', 'edit', 'all'));
    expect(parseHash('#/workloads/checkout-prod-0a9f?x=1')).toEqual(route('workloads', 'detail', 'checkout-prod-0a9f'));
  });

  test('an unknown or empty hash is the dashboard', () => {
    ['', '#', '#/', '#/nope', '#nope', '#/Dashboard', undefined, null, 42].forEach((hash) => expect(parseHash(hash)).toEqual(route('dashboard')));
  });

  test('a malformed workload id falls back to the list, not to the dashboard', () => {
    ['#/workloads/ABC-1234', '#/workloads/abc', '#/workloads/abc-123', '#/workloads/abc-12345', '#/workloads/abc-123g', '#/workloads/-abc-1234',
     '#/workloads/a b-1234', '#/workloads/new/edit', '#/workloads/abc-1234/delete', '#/workloads/abc-1234/edit/x', '#/workloads//edit'].forEach((hash) =>
      expect(parseHash(hash)).toEqual(route('workloads', 'list'))
    );
  });

  test('the id pattern is the one of the API: all, or a slug and four hex digits, and new never matches', () => {
    expect(isWorkloadId('all')).toBe(true);
    expect(isWorkloadId('a-0000')).toBe(true);
    expect(isWorkloadId(`${'a'.repeat(36)}-ffff`)).toBe(true);
    expect(isWorkloadId(`${'a'.repeat(37)}-ffff`)).toBe(false);
    expect(isWorkloadId('new')).toBe(false);
    expect(isWorkloadId('')).toBe(false);
    expect(isWorkloadId(undefined)).toBe(false);
  });
});

describe('hashFor', () => {
  test('is the inverse of parseHash for every route parseHash returns', () => {
    ['#/dashboard', '#/pipeline', '#/chat', '#/runs', '#/accounts', '#/about', '#/workloads', '#/workloads/new', '#/workloads/abc-1234', '#/workloads/abc-1234/edit', '#/workloads/all'].forEach((hash) =>
      expect(hashFor(parseHash(hash))).toBe(hash)
    );
  });

  test('accepts a page id, and falls back for anything incomplete', () => {
    expect(hashFor('chat')).toBe('#/chat');
    expect(hashFor('nope')).toBe('#/dashboard');
    expect(hashFor(route('workloads', 'detail', ''))).toBe('#/workloads');
    expect(hashFor(route('workloads', 'edit', 'BAD'))).toBe('#/workloads');
    expect(hashFor(route('chat', 'detail', 'abc-1234'))).toBe('#/chat');
    expect(hashFor(route('nope'))).toBe('#/dashboard');
    expect(hashFor(undefined)).toBe('#/dashboard');
  });

  test('sameRoute compares places, not objects', () => {
    expect(sameRoute(route('workloads', 'detail', 'abc-1234'), parseHash('#/workloads/abc-1234?x'))).toBe(true);
    expect(sameRoute(route('workloads', 'detail', 'abc-1234'), route('workloads', 'edit', 'abc-1234'))).toBe(false);
  });
});

describe('routeFromHref', () => {
  test('the shell follows its own links in place', () => {
    expect(routeFromHref('#/')).toEqual(route('dashboard'));
    expect(routeFromHref('#/accounts')).toEqual(route('accounts'));
    expect(routeFromHref('#/workloads/abc-1234')).toEqual(route('workloads', 'detail', 'abc-1234'));
    expect(routeFromHref('#/workloads/new')).toEqual(route('workloads', 'new'));
  });

  test('a link it does not know is left to the browser', () => {
    ['https://example.com', '#/nope', '#/workloads/BAD', '#/chat/', '#/chat?x=1', '', undefined, null].forEach((href) => expect(routeFromHref(href)).toBeNull());
  });
});

describe('pageBreadcrumbs', () => {
  const appName = () => CONFIG.branding.appName;

  test('a top-level page has two crumbs, a nested workload route three', () => {
    expect(pageBreadcrumbs('chat')).toEqual([{ text: appName(), href: '#/dashboard' }, { text: 'Chat', href: '#/chat' }]);
    expect(pageBreadcrumbs(route('workloads', 'list'))).toHaveLength(2);
    expect(pageBreadcrumbs(route('workloads', 'detail', 'abc-1234'), 'Checkout')).toEqual([
      { text: appName(), href: '#/dashboard' },
      { text: 'Workloads', href: '#/workloads' },
      { text: 'Checkout', href: '#/workloads/abc-1234' },
    ]);
    expect(pageBreadcrumbs(route('workloads', 'new'))[2]).toEqual({ text: 'Create workload', href: '#/workloads/new' });
    expect(pageBreadcrumbs(route('workloads', 'edit', 'abc-1234'), 'Checkout')[2]).toEqual({ text: 'Edit Checkout', href: '#/workloads/abc-1234/edit' });
  });

  test('the id stands in for a name that is not known yet', () => {
    expect(pageBreadcrumbs(route('workloads', 'detail', 'abc-1234'))[2].text).toBe('abc-1234');
  });

  test('pageLabel falls back to the first page', () => {
    expect(pageLabel('workloads')).toBe('Workloads');
    expect(pageLabel('nope')).toBe('Dashboard');
  });
});
