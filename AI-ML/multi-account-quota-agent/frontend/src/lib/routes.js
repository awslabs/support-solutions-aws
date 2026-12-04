// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Hash routes of the console. Pure: nothing here touches React or the window, so the parsing and the
// canonical form can be tested on their own.
//
// A route is { page, view, workloadId }. `page` is one of PAGES. `view` is '' for every page except Workloads, where it is
// 'list', 'new', 'detail' or 'edit'. `workloadId` is set for 'detail' and 'edit' only.
//   #/dashboard                 the overview of all workloads
//   #/workloads                 the list            #/workloads/new             the create form
//   #/workloads/<id>            one dashboard       #/workloads/<id>/edit       the edit form
// Anything else falls back to the dashboard, and a malformed workload id falls back to the list.
import { CONFIG } from './config';

export const PAGES = [
  { id: 'dashboard', label: 'Dashboard' },
  { id: 'workloads', label: 'Workloads' },
  { id: 'pipeline', label: 'Pipeline' },
  { id: 'chat', label: 'Chat' },
  { id: 'runs', label: 'Runs' },
  { id: 'accounts', label: 'Accounts' },
  { id: 'about', label: 'About' },
];
export const DEFAULT_PAGE = 'dashboard';
export const WORKLOADS_PAGE = 'workloads';

const PAGE_IDS = PAGES.map((page) => page.id);

// The id the API issues (workloads/models.py): `all`, or a slug and four hex digits. `new` can never match it.
export const WORKLOAD_ID = /^(?:all|[a-z0-9](?:[a-z0-9-]{0,34}[a-z0-9])?-[0-9a-f]{4})$/;
export const isWorkloadId = (value) => typeof value === 'string' && WORKLOAD_ID.test(value);

export const pageHref = (id) => `#/${id}`;
export const pageLabel = (id) => (PAGES.find((page) => page.id === id) || PAGES[0]).label;

const route = (page, view = '', workloadId = '') => ({ page, view, workloadId });
export const DASHBOARD_ROUTE = Object.freeze(route(DEFAULT_PAGE));

// The route a hash stands for. Query strings and a trailing slash are ignored, as the old page-only parser ignored them.
export function parseHash(hash) {
  const match = /^#\/([^?#]*)/.exec(typeof hash === 'string' ? hash : '');
  if (!match) return route(DEFAULT_PAGE);
  const segments = match[1].split('/');
  while (segments.length > 1 && segments[segments.length - 1] === '') segments.pop();
  const page = segments[0];
  if (!PAGE_IDS.includes(page)) return route(DEFAULT_PAGE);
  if (page !== WORKLOADS_PAGE) return route(page);
  if (segments.length === 1) return route(page, 'list');
  const [, second, third] = segments;
  if (segments.length === 2 && second === 'new') return route(page, 'new');
  if (!isWorkloadId(second)) return route(page, 'list');
  if (segments.length === 2) return route(page, 'detail', second);
  if (segments.length === 3 && third === 'edit') return route(page, 'edit', second);
  return route(page, 'list');
}

// The canonical hash of a route (a route object, or a page id). It is the inverse of parseHash for every route parseHash returns.
export function hashFor(target) {
  const value = typeof target === 'string' ? parseHash(pageHref(target)) : target || DASHBOARD_ROUTE;
  const page = PAGE_IDS.includes(value.page) ? value.page : DEFAULT_PAGE;
  if (page !== WORKLOADS_PAGE) return pageHref(page);
  if (value.view === 'new') return `${pageHref(page)}/new`;
  if (isWorkloadId(value.workloadId) && value.view === 'detail') return `${pageHref(page)}/${value.workloadId}`;
  if (isWorkloadId(value.workloadId) && value.view === 'edit') return `${pageHref(page)}/${value.workloadId}/edit`;
  return pageHref(page);
}

// The route of a link target the shell handles in place, or null for a link it must leave to the browser. `#/` is the
// application root. A hash that parseHash would only reach by falling back (an unknown page, a malformed id) is not ours.
export function routeFromHref(href) {
  if (href === '#/') return route(DEFAULT_PAGE);
  if (typeof href !== 'string') return null;
  const parsed = parseHash(href);
  return hashFor(parsed) === href ? parsed : null;
}

// Two routes are the same place.
export const sameRoute = (a, b) => hashFor(a) === hashFor(b);

// Product name, then the current page. Nested workload routes add a third crumb: the workload name (the id while the name
// is not known), "Create workload" or "Edit {name}".
export function pageBreadcrumbs(target, workloadName = '') {
  const value = typeof target === 'string' ? parseHash(pageHref(target)) : target || DASHBOARD_ROUTE;
  const crumbs = [
    { text: CONFIG.branding.appName, href: pageHref(DEFAULT_PAGE) },
    { text: pageLabel(value.page), href: pageHref(value.page) },
  ];
  if (value.page !== WORKLOADS_PAGE) return crumbs;
  const name = workloadName || value.workloadId;
  if (value.view === 'new') crumbs.push({ text: 'Create workload', href: hashFor(value) });
  else if (value.view === 'detail') crumbs.push({ text: name, href: hashFor(value) });
  else if (value.view === 'edit') crumbs.push({ text: `Edit ${name}`, href: hashFor(value) });
  return crumbs;
}
