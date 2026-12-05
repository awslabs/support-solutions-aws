// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Starts an organization sync and follows it: the console polls the organization every 5 seconds while the sync is queued or
// running, for at most 15 minutes, and reports a timeout in words instead of waiting for ever. When polls keep failing it says so
// and goes on at a slower pace until the limit, so a short outage of the API does not leave the page on "Running" for good.
import { useCallback, useEffect, useRef, useState } from 'react';
import { friendlyNetworkMessage } from '../../lib/api';
import { isSyncActive } from '../../lib/accounts';
import { fetchOrganization, startOrgSync } from '../../lib/endpoints';

export const POLL_INTERVAL_MS = 5000;
export const POLL_LIMIT_MS = 15 * 60 * 1000;
export const BACKOFF_INTERVAL_MS = 30 * 1000;
// After this many failed polls in a row the failure is shown, and the polls slow down to BACKOFF_INTERVAL_MS.
const FAILURES_ALLOWED = 3;

export const SYNC_TIMEOUT_TEXT = 'The sync is taking longer than expected. Check the OrgSync function logs.';
export const SYNC_RUNNING_TEXT = 'A sync is already running for this organization. Its progress is shown here.';

/**
 * @param {object} organization The normalized organization (OrgView) this hook follows, or null.
 * @param {Function} onChange Called with every newer OrgView, so the list that shows it can refresh.
 * @returns {{ polling: boolean, timedOut: boolean, starting: boolean, error: string, pollFailed: boolean, notice: string, start: Function, retryPolling: Function }}
 */
export default function useOrgSync(organization, onChange) {
  const orgId = organization ? organization.orgId : '';
  const active = isSyncActive(organization);
  const [starting, setStarting] = useState(false);
  const [forced, setForced] = useState(false);
  const [timedOut, setTimedOut] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState('');
  const changed = useRef(onChange);
  changed.current = onChange;
  const polling = active || forced;

  // The clock starts when polling starts for an organization, not at every refresh.
  useEffect(() => {
    if (!orgId || !polling) return undefined;
    let current = true;
    let timer;
    let failures = 0;
    const startedAt = Date.now();
    setTimedOut(false);
    const tick = async () => {
      if (!current) return;
      if (Date.now() - startedAt >= POLL_LIMIT_MS) {
        setTimedOut(true);
        setForced(false);
        return;
      }
      try {
        const latest = await fetchOrganization(orgId);
        if (!current) return;
        failures = 0;
        setPollError('');
        if (latest) {
          changed.current(latest);
          if (!isSyncActive(latest)) {
            setForced(false);
            return;
          }
        }
      } catch (err) {
        if (!current) return;
        failures += 1;
        if (failures >= FAILURES_ALLOWED) setPollError(friendlyNetworkMessage(err));
      }
      timer = setTimeout(tick, failures >= FAILURES_ALLOWED ? BACKOFF_INTERVAL_MS : POLL_INTERVAL_MS);
    };
    timer = setTimeout(tick, POLL_INTERVAL_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [orgId, polling, attempt]);

  // Asks again at once and at the normal pace, after polls failed.
  const retryPolling = useCallback(() => {
    setPollError('');
    setTimedOut(false);
    setAttempt((count) => count + 1);
  }, []);

  const start = useCallback(
    // `target` names the organization when the caller has just selected another one than the hook follows.
    async (options = {}, target = '') => {
      const id = target || orgId;
      if (!id) return null;
      setStarting(true);
      setError('');
      setPollError('');
      setNotice('');
      setTimedOut(false);
      try {
        const result = await startOrgSync(id, options);
        if (result.organization) changed.current(result.organization);
        setForced(true);
        return result;
      } catch (err) {
        // 409 is sync_in_progress unless the error says otherwise (the code is empty until lib/endpoints passes the API's `error`).
        if (err && err.status === 409 && (!err.code || err.code === 'sync_in_progress')) {
          // Another sync holds the lease: follow it instead of starting a second one.
          setNotice(SYNC_RUNNING_TEXT);
          setForced(true);
          return null;
        }
        setError(friendlyNetworkMessage(err));
        return null;
      } finally {
        setStarting(false);
      }
    },
    [orgId]
  );

  return { polling, timedOut, starting, error: error || pollError, pollFailed: Boolean(pollError), notice, start, retryPolling };
}
