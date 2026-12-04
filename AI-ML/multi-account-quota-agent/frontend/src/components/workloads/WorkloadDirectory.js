// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The workloads the signed-in user may see, and which one is selected (the one a chat is about). Provider and hook, like AccountDirectory.
//
// The value is { workloads, limits, scan, loading, error, reload, refresh, selectedId, setSelectedId }. `reload` always reads the
// server; `refresh` reads it only when the last read is older than STALE_AFTER_MS, which is what a page does when it opens.
// The selection is remembered per user in localStorage under qs_workload_<sub> (a plain workload id; absent means none), independent of the account selection. The
// default context is empty, so pages that are tested without a provider show what they showed before workloads existed.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchWorkloads } from '../../lib/endpoints';
import { DEFAULT_LIMITS } from '../../lib/workloads';
import { isWorkloadId } from '../../lib/routes';

export const EMPTY_WORKLOAD_DIRECTORY = Object.freeze({
  workloads: [],
  limits: DEFAULT_LIMITS,
  scan: null,
  loading: false,
  error: '',
  reload: async () => [],
  refresh: async () => [],
  selectedId: '',
  setSelectedId: () => undefined,
});

export const STALE_AFTER_MS = 60000;

const WorkloadDirectoryContext = createContext(EMPTY_WORKLOAD_DIRECTORY);

export const useWorkloadDirectory = () => useContext(WorkloadDirectoryContext);

const selectionKey = (sub) => `qs_workload_${sub}`;

export function loadWorkloadSelection(sub, storage = window.localStorage) {
  try {
    const stored = storage.getItem(selectionKey(sub)) || '';
    return isWorkloadId(stored) ? stored : '';
  } catch {
    return ''; // unreadable or unavailable storage: no selection
  }
}

export function saveWorkloadSelection(sub, id, storage = window.localStorage) {
  try {
    if (id) storage.setItem(selectionKey(sub), id);
    else storage.removeItem(selectionKey(sub));
  } catch {
    /* storage unavailable or full: the choice then lasts until reload */
  }
}

export function WorkloadDirectoryProvider({ user, children }) {
  const sub = user ? user.sub : '';
  const [data, setData] = useState({ workloads: [], limits: DEFAULT_LIMITS, scan: null });
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(Boolean(sub));
  const [error, setError] = useState('');
  const [storedId, setStoredId] = useState(() => loadWorkloadSelection(sub));
  const latest = useRef(0);
  const loadedAt = useRef(0);
  const current = useRef([]);
  // `started` is set by the first load of the provider, `pending` while a read is under way: a page that opens at the same moment
  // (its effect runs before the provider's) must not start a second read.
  const started = useRef(false);
  const pending = useRef(0);

  const reload = useCallback(async () => {
    const attempt = ++latest.current;
    pending.current += 1;
    setLoading(true);
    try {
      const result = await fetchWorkloads();
      if (attempt !== latest.current) return result.workloads;
      loadedAt.current = Date.now();
      current.current = result.workloads;
      setData(result);
      setLoaded(true);
      setError('');
      return result.workloads;
    } catch (err) {
      if (attempt === latest.current) setError(friendlyNetworkMessage(err));
      return [];
    } finally {
      pending.current -= 1;
      if (attempt === latest.current) setLoading(false);
    }
  }, []);

  const refresh = useCallback(async () => {
    if (!started.current || pending.current > 0 || Date.now() - loadedAt.current <= STALE_AFTER_MS) return current.current;
    return reload();
  }, [reload]);

  useEffect(() => {
    if (!sub) return;
    started.current = true;
    setStoredId(loadWorkloadSelection(sub));
    reload();
  }, [sub, reload]);

  // A workload that was deleted, or that this user can no longer see, is not selected any more.
  const selectedId = useMemo(() => {
    if (!storedId) return '';
    return loaded && !data.workloads.some((workload) => workload.workloadId === storedId) ? '' : storedId;
  }, [storedId, loaded, data.workloads]);

  const setSelectedId = useCallback(
    (id) => {
      const next = isWorkloadId(id) ? id : '';
      setStoredId(next);
      saveWorkloadSelection(sub, next);
    },
    [sub]
  );

  const value = useMemo(
    () => ({ workloads: data.workloads, limits: data.limits, scan: data.scan, loading, error, reload, refresh, selectedId, setSelectedId }),
    [data, loading, error, reload, refresh, selectedId, setSelectedId]
  );
  return <WorkloadDirectoryContext.Provider value={value}>{children}</WorkloadDirectoryContext.Provider>;
}
