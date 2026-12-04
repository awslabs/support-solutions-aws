// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The workload state: loading, the selection kept per user, and the empty default that pages tested without a provider rely on.
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { EMPTY_WORKLOAD_DIRECTORY, STALE_AFTER_MS, WorkloadDirectoryProvider, loadWorkloadSelection, saveWorkloadSelection, useWorkloadDirectory } from '../WorkloadDirectory';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';
import { DEFAULT_LIMITS, normalizeWorkloadList } from '../../../lib/workloads';
import { rawAllWorkload, rawList, rawWorkload } from '../../../testing/workloadFixtures';

jest.mock('../../../lib/endpoints');

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
let latest;

function Probe() {
  latest = useWorkloadDirectory();
  return <span data-testid="probe">{`${latest.workloads.map((w) => w.workloadId).join(',')}|${latest.loading}|${latest.selectedId}|${latest.error}`}</span>;
}

const list = (...workloads) => normalizeWorkloadList(rawList({ workloads }));
const SHOP = rawWorkload({ workload_id: 'shop-ab12', name: 'Shop' });

const NO_PROVIDER = Symbol('no provider');

async function render(user = { sub: 'u-1' }) {
  await act(async () => root.render(user === NO_PROVIDER ? <Probe /> : <WorkloadDirectoryProvider user={user}><Probe /></WorkloadDirectoryProvider>));
}

beforeEach(() => {
  jest.resetAllMocks();
  localStorage.clear();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), SHOP));
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('without a provider', () => {
  test('the directory is empty, with the documented limits, and nothing loads', async () => {
    await render(NO_PROVIDER);
    expect(container.textContent).toBe('|false||');
    expect(EMPTY_WORKLOAD_DIRECTORY).toMatchObject({ workloads: [], scan: null, loading: false, error: '', selectedId: '' });
    expect(EMPTY_WORKLOAD_DIRECTORY.limits).toEqual(DEFAULT_LIMITS);
    await expect(EMPTY_WORKLOAD_DIRECTORY.reload()).resolves.toEqual([]);
    expect(endpoints.fetchWorkloads).not.toHaveBeenCalled();
  });
});

describe('the provider', () => {
  test('loads the workloads once for a signed-in user', async () => {
    await render();
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    expect(container.textContent).toBe('all,shop-ab12|false||');
    expect(latest.limits.maxWorkloads).toBe(50);
    expect(latest.scan.intervalSeconds).toBe(10800);
  });

  test('does not load for nobody', async () => {
    await render(null);
    expect(endpoints.fetchWorkloads).not.toHaveBeenCalled();
    expect(container.textContent).toBe('|false||');
  });

  test('a failure is a readable message, and reload tries again', async () => {
    endpoints.fetchWorkloads.mockRejectedValueOnce(new ApiError('Something broke. Reference: abc-12345678.', 500, 'abc-12345678'));
    await render();
    expect(latest.error).toBe('Something broke. Reference: abc-12345678.');
    expect(latest.loading).toBe(false);
    await act(async () => {
      await latest.reload();
    });
    expect(latest.error).toBe('');
    expect(latest.workloads).toHaveLength(2);
  });

  test('reload resolves the workloads', async () => {
    await render();
    endpoints.fetchWorkloads.mockResolvedValue(list(rawAllWorkload(), SHOP, rawWorkload({ workload_id: 'dev-0001', name: 'Dev' })));
    let result;
    await act(async () => {
      result = await latest.reload();
    });
    expect(result.map((workload) => workload.workloadId)).toEqual(['all', 'shop-ab12', 'dev-0001']);
    expect(latest.workloads).toHaveLength(3);
  });

  test('an answer that arrives after a newer request is dropped', async () => {
    let resolveFirst;
    endpoints.fetchWorkloads.mockReturnValueOnce(new Promise((resolve) => (resolveFirst = resolve)));
    await render();
    endpoints.fetchWorkloads.mockResolvedValueOnce(list(rawAllWorkload(), SHOP));
    await act(async () => {
      await latest.reload();
    });
    await act(async () => resolveFirst(list(rawAllWorkload())));
    expect(latest.workloads).toHaveLength(2);
  });
});

describe('refresh', () => {
  afterEach(() => jest.restoreAllMocks());

  test('does nothing right after a read, and reads again once the last read is older than a minute', async () => {
    const now = jest.spyOn(Date, 'now').mockReturnValue(1000000);
    await render();
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    await act(async () => {
      await latest.refresh();
    });
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    now.mockReturnValue(1000000 + STALE_AFTER_MS + 1);
    await act(async () => {
      await latest.refresh();
    });
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(2);
  });

  test('does not start a second read while one is under way, so a page that opens with the app adds no request', async () => {
    let finish;
    endpoints.fetchWorkloads.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    await render();
    await act(async () => {
      await latest.refresh();
    });
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
    await act(async () => finish(list(rawAllWorkload())));
  });

  test('a page that opens before the provider has started its first read is left to the provider', async () => {
    function Page() {
      const { refresh } = useWorkloadDirectory();
      React.useEffect(() => {
        refresh();
      }, [refresh]);
      return null;
    }
    await act(async () => root.render(<WorkloadDirectoryProvider user={{ sub: 'u-1' }}><Page /></WorkloadDirectoryProvider>));
    expect(endpoints.fetchWorkloads).toHaveBeenCalledTimes(1);
  });

  test('the empty default has a refresh that reads nothing', async () => {
    await expect(EMPTY_WORKLOAD_DIRECTORY.refresh()).resolves.toEqual([]);
  });
});

describe('the selection', () => {
  test('is kept per user under qs_workload_<sub>, as a plain id', async () => {
    await render();
    await act(async () => latest.setSelectedId('shop-ab12'));
    expect(latest.selectedId).toBe('shop-ab12');
    expect(localStorage.getItem('qs_workload_u-1')).toBe('shop-ab12');
    await act(async () => latest.setSelectedId(''));
    expect(latest.selectedId).toBe('');
    expect(localStorage.getItem('qs_workload_u-1')).toBeNull();
  });

  test('is read back for the same user and is independent of the account selection', async () => {
    localStorage.setItem('qs_workload_u-1', 'shop-ab12');
    localStorage.setItem('qs_accounts_u-1', JSON.stringify({ mode: 'some', ids: ['222222222222'] }));
    await render();
    expect(latest.selectedId).toBe('shop-ab12');
    await act(async () => latest.setSelectedId(''));
    expect(localStorage.getItem('qs_accounts_u-1')).not.toBeNull();
  });

  test('another user does not inherit it', async () => {
    localStorage.setItem('qs_workload_u-1', 'shop-ab12');
    await render({ sub: 'u-2' });
    expect(latest.selectedId).toBe('');
  });

  test('a workload that is gone, or that the user may no longer see, is not selected', async () => {
    localStorage.setItem('qs_workload_u-1', 'gone-0000');
    await render();
    expect(latest.selectedId).toBe('');
  });

  test('a malformed id is refused and a stored malformed id is ignored', async () => {
    localStorage.setItem('qs_workload_u-1', 'NOT AN ID');
    await render();
    expect(latest.selectedId).toBe('');
    await act(async () => latest.setSelectedId('NOT AN ID'));
    expect(localStorage.getItem('qs_workload_u-1')).toBeNull();
  });

  test('helpers tolerate storage that throws', () => {
    const fail = () => {
      throw new Error('blocked');
    };
    const broken = { getItem: fail, setItem: fail, removeItem: fail };
    expect(loadWorkloadSelection('u-1', broken)).toBe('');
    expect(() => saveWorkloadSelection('u-1', 'shop-ab12', broken)).not.toThrow();
    expect(() => saveWorkloadSelection('u-1', '', broken)).not.toThrow();
  });
});
