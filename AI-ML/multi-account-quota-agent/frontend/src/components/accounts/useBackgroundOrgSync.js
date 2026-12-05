// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Follows the syncs of the organizations other than the selected one. useOrgSync follows the selected organization only, so a sync
// that was started on one row would stay on "Running" for good once another row is chosen. Each organization with a queued or
// running sync is polled like useOrgSync does (every 5 seconds, slower after repeated failures, for at most 15 minutes) until the
// sync ends.
import { useEffect, useRef } from 'react';
import { isSyncActive } from '../../lib/accounts';
import { fetchOrganization } from '../../lib/endpoints';
import { BACKOFF_INTERVAL_MS, POLL_INTERVAL_MS, POLL_LIMIT_MS } from './useOrgSync';

const FAILURES_BEFORE_BACKOFF = 3;

/**
 * @param {object[]} organizations The normalized organizations of the list.
 * @param {string} selectedId The organization useOrgSync follows; it is left alone here.
 * @param {Function} onLatest Called with every newer copy of an organization.
 * @param {Function} onFinished Called with the copy of an organization whose sync ended.
 */
export default function useBackgroundOrgSync(organizations, selectedId, onLatest, onFinished) {
  const latestCallback = useRef(onLatest);
  const finishedCallback = useRef(onFinished);
  latestCallback.current = onLatest;
  finishedCallback.current = onFinished;
  const ids = organizations
    .filter((org) => org.orgId !== selectedId && isSyncActive(org))
    .map((org) => org.orgId)
    .sort()
    .join(',');

  useEffect(() => {
    if (!ids) return undefined;
    let current = true;
    const timers = new Set();
    const follow = (orgId) => {
      const startedAt = Date.now();
      let failures = 0;
      const schedule = (delay) => {
        const timer = setTimeout(async () => {
          timers.delete(timer);
          if (!current || Date.now() - startedAt >= POLL_LIMIT_MS) return;
          try {
            const latest = await fetchOrganization(orgId);
            if (!current) return;
            failures = 0;
            if (latest) {
              latestCallback.current(latest);
              if (!isSyncActive(latest)) {
                finishedCallback.current(latest);
                return;
              }
            }
          } catch {
            if (!current) return;
            failures += 1;
          }
          schedule(failures >= FAILURES_BEFORE_BACKOFF ? BACKOFF_INTERVAL_MS : POLL_INTERVAL_MS);
        }, delay);
        timers.add(timer);
      };
      schedule(POLL_INTERVAL_MS);
    };
    ids.split(',').forEach(follow);
    return () => {
      current = false;
      timers.forEach(clearTimeout);
    };
  }, [ids]);
}
