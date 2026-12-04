// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// What the console does with the address it is opened on after a sign-in at Cognito: a code is redeemed only when this tab started
// the sign-in (verifier and state stored, state returned), and the visitor lands on the page they came for.
import { fakeJwt, jsonResponse, tokenResponse } from '../testing/helpers';

jest.mock('../lib/endpoints');
const stubPage = (name) => ({ __esModule: true, default: ({ workloadId }) => require('react').createElement('div', { 'data-page': name, 'data-id': workloadId || '' }) });
jest.mock('../pages/DashboardPage', () => ({ __esModule: true, default: () => require('react').createElement('div', { 'data-page': 'dashboard', 'data-id': '' }) }));
jest.mock('../pages/PipelinePage', () => stubPage('pipeline'));
jest.mock('../pages/ChatPage', () => stubPage('chat'));
jest.mock('../pages/RunsPage', () => stubPage('runs'));
jest.mock('../pages/AccountsPage', () => stubPage('accounts'));
jest.mock('../pages/AboutPage', () => stubPage('about'));
jest.mock('../pages/WorkloadsPage', () => stubPage('workloads-list'));
jest.mock('../pages/WorkloadDashboardPage', () => stubPage('workload-dashboard'));
jest.mock('../pages/WorkloadFormPage', () => stubPage('workload-form'));

global.IS_REACT_ACT_ENVIRONMENT = true;

const ID_TOKEN = fakeJwt({ sub: 'u-1', email: 'a@example.com', 'cognito:groups': [] });
let container;
let root;
let tools;
let tokenCalls;

beforeAll(() => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
  window.scrollTo = jest.fn();
});

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  tokenCalls = [];
  global.fetch = jest.fn(async (url, init = {}) => {
    if (String(url).endsWith('/config.json')) return jsonResponse({ apiEndpoint: 'https://api.example.com/prod', cognito: { domain: 'https://auth.example.com', clientId: 'client-1' } });
    if (String(url).endsWith('/oauth2/token')) {
      tokenCalls.push(new URLSearchParams(init.body));
      return tokenResponse({ id_token: ID_TOKEN });
    }
    return jsonResponse({}, { status: 404 });
  });
});

afterEach(async () => {
  if (root) await tools.act(async () => root.unmount());
  if (container) container.remove();
  root = null;
  container = null;
});

async function openAt(url) {
  window.history.replaceState(null, '', url);
  jest.resetModules();
  const { act } = require('react');
  const { createRoot } = require('react-dom/client');
  const React = require('react');
  const App = require('../App').default;
  tools = { act };
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(React.createElement(App)));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const page = () => {
  const node = container.querySelector('[data-page]');
  return node ? `${node.getAttribute('data-page')}:${node.getAttribute('data-id')}` : null;
};

describe('coming back from the sign-in', () => {
  test('redeems the code of a sign-in started in this tab and lands on the page that was asked for', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    sessionStorage.setItem('qs_return_hash', '#/workloads/abc-1234');
    await openAt('/?code=code-1&state=state-abc');

    expect(tokenCalls).toHaveLength(1);
    expect(tokenCalls[0].get('code')).toBe('code-1');
    expect(tokenCalls[0].get('code_verifier')).toBe('verifier-123');
    expect(page()).toBe('workload-dashboard:abc-1234');
    expect(window.location.search).toBe('');
    expect(window.location.hash).toBe('#/workloads/abc-1234');
    expect(sessionStorage.getItem('qs_return_hash')).toBeNull();
    expect(sessionStorage.getItem('qs_oauth_state')).toBeNull();
  });

  test('without a page to return to the visitor lands on the dashboard', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    await openAt('/?code=code-1&state=state-abc');

    expect(page()).toBe('dashboard:');
    expect(window.location.hash).toBe('#/dashboard');
  });

  test('a page that is not a console route is not followed', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    sessionStorage.setItem('qs_return_hash', '#/workloads/../../evil');
    await openAt('/?code=code-1&state=state-abc');

    expect(page()).toBe('dashboard:');
  });

  test('a code in a link, with nothing stored by a sign-in of this tab, is not redeemed', async () => {
    await openAt('/?code=attackers-code&state=whatever');

    expect(tokenCalls).toHaveLength(0);
    expect(container.textContent).toContain('Sign-in did not complete');
    expect(localStorage.getItem('id_token')).toBeNull();
    expect(window.location.search).toBe('');
  });

  test('a code whose state is not the one this tab sent is not redeemed, and the attempt is over', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    sessionStorage.setItem('qs_return_hash', '#/workloads/abc-1234');
    await openAt('/?code=attackers-code&state=state-other');

    expect(tokenCalls).toHaveLength(0);
    expect(container.textContent).toContain('Sign-in did not complete');
    expect(sessionStorage.getItem('qs_pkce_verifier')).toBeNull();
    expect(sessionStorage.getItem('qs_return_hash')).toBeNull();
  });

  test('a code without any state is not redeemed', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    await openAt('/?code=attackers-code');

    expect(tokenCalls).toHaveLength(0);
    expect(container.textContent).toContain('Sign-in did not complete');
  });

  test('an error from the sign-in page ends the attempt', async () => {
    sessionStorage.setItem('qs_pkce_verifier', 'verifier-123');
    sessionStorage.setItem('qs_oauth_state', 'state-abc');
    sessionStorage.setItem('qs_return_hash', '#/accounts');
    await openAt('/?error=access_denied&state=state-abc');

    expect(tokenCalls).toHaveLength(0);
    expect(container.textContent).toContain('Sign-in did not complete');
    expect(sessionStorage.getItem('qs_oauth_state')).toBeNull();
    expect(sessionStorage.getItem('qs_return_hash')).toBeNull();
  });

  test('a visitor who is not signed in keeps the address of the shared link until they sign in', async () => {
    await openAt('/#/workloads/abc-1234');

    expect(container.textContent).toContain('Sign in');
    expect(window.location.hash).toBe('#/workloads/abc-1234');
  });
});
