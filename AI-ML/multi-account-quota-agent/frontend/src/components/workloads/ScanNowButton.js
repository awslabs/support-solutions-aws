// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// "Scan now" for one workload (approvers only). It starts the scan, then asks the dashboard until the snapshot carries the scan id
// that the start returned, and says in words what is going on. A scan of a large scope runs for most of the 15 minutes the scanner
// is allowed, so the page asks every 10 seconds for the first two minutes and every 30 seconds after that, for 16 minutes in all.
// A request that reached the scanner while another scan held the run lock is skipped and writes no snapshot; the audit record of
// the request says so, and it is read at the first polls so that such a request does not look like a slow scan.
import { useEffect, useRef, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import LiveRegion from '@cloudscape-design/components/live-region';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { ApiError, friendlyNetworkMessage } from '../../lib/api';
import { fetchAuditEvents, fetchWorkloadDashboard, startFleetScan } from '../../lib/endpoints';

export const POLL_INTERVAL_MS = 10000;
export const SLOW_POLL_INTERVAL_MS = 30000;
export const FAST_POLLS = 12;
export const WAIT_LIMIT_MS = 16 * 60 * 1000;
export const MAX_POLLS = FAST_POLLS + Math.ceil((WAIT_LIMIT_MS - FAST_POLLS * POLL_INTERVAL_MS) / SLOW_POLL_INTERVAL_MS);
// The audit record of a skipped request is written within moments of the start, so it is looked for at the first polls only.
export const REFUSAL_CHECKS = 3;

export const SKIPPED_TEXT = 'Another scan was already running, so this request did nothing. Choose Scan now again when that scan has finished.';
export const TIMEOUT_TEXT =
  'No new scan result appeared within 16 minutes. Another scan may be running, or the request may have been skipped. Choose Scan now again in a few minutes.';

const delayFor = (attempt) => (attempt < FAST_POLLS ? POLL_INTERVAL_MS : SLOW_POLL_INTERVAL_MS);

// Whether the audit events of the request say that the scanner refused it because another scan was running.
const wasSkipped = (events) => (Array.isArray(events) ? events : []).some((event) => event.action === 'fleet.scan_completed' && event.outcome === 'refused');

/**
 * @param {string} workloadId The workload to scan ('all' for the built-in one).
 * @param {string} workloadName Its name, for the progress text.
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 * @param {Function} onFinished Called with the normalized dashboard once the new snapshot is there.
 */
export default function ScanNowButton({ workloadId, workloadName, notify, onFinished, disabled = false }) {
  const [progress, setProgress] = useState({ state: 'idle', text: '' });
  // Refs, not state, so a second click in the same tick cannot start a second scan.
  const inFlight = useRef(false);
  const alive = useRef(true);
  const timer = useRef(null);
  const controller = useRef(null);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      clearTimeout(timer.current);
      if (controller.current) controller.current.abort();
    };
  }, []);

  const finish = (state, text, toast) => {
    inFlight.current = false;
    if (!alive.current) return;
    setProgress({ state, text });
    if (toast && notify) notify(toast);
  };

  const scan = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    const name = workloadName || workloadId;
    const startedAt = Date.now();
    controller.current = new AbortController();
    const { signal } = controller.current;
    setProgress({ state: 'running', text: `Scanning ${name}. A scan of a large scope can take up to 15 minutes.` });

    let scanId;
    try {
      const started = await startFleetScan({ workloadId, signal });
      scanId = started.correlationId;
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      const text =
        err instanceof ApiError && err.status === 409 && err.code === 'scan_already_requested'
          ? `A scan of ${name} was requested a moment ago. Wait for it to finish.`
          : friendlyNetworkMessage(err);
      finish('error', text, { type: err instanceof ApiError && err.status === 409 ? 'warning' : 'error', content: text });
      return;
    }

    for (let attempt = 0; attempt < MAX_POLLS; attempt += 1) {
      await new Promise((resolve) => {
        timer.current = setTimeout(resolve, delayFor(attempt));
      });
      if (!alive.current) return;
      try {
        if (scanId && attempt < REFUSAL_CHECKS) {
          let events = [];
          try {
            events = await fetchAuditEvents(scanId, { signal });
          } catch (err) {
            if (err && err.name === 'AbortError') return;
            // The audit record is a hint only: the dashboard below decides.
          }
          if (!alive.current) return;
          if (wasSkipped(events)) {
            finish('warning', SKIPPED_TEXT, { type: 'warning', content: SKIPPED_TEXT });
            return;
          }
        }
        const dashboard = await fetchWorkloadDashboard(workloadId, { signal });
        const snapshot = dashboard.snapshot;
        // Without a scan id (the header was not readable) a snapshot written after the click counts as the new one.
        const isNew = snapshot && (scanId ? snapshot.scanId === scanId : Date.parse(snapshot.scannedAt) >= startedAt);
        if (isNew) {
          finish('done', 'Scan finished. The dashboard shows the new numbers.', { type: 'success', content: 'Scan finished.' });
          if (onFinished && alive.current) onFinished(dashboard);
          return;
        }
      } catch (err) {
        if (err && err.name === 'AbortError') return;
        // A workload that is gone or hidden will not get a snapshot; any other failure may pass by the next poll.
        if (err instanceof ApiError && err.status === 404) {
          finish('error', friendlyNetworkMessage(err), { type: 'error', content: friendlyNetworkMessage(err) });
          return;
        }
      }
    }
    finish('warning', TIMEOUT_TEXT, { type: 'warning', content: 'No new scan result yet.' });
  };

  const type = { running: 'in-progress', done: 'success', warning: 'warning', error: 'error' }[progress.state];
  return (
    <SpaceBetween size="xs" direction="horizontal" alignItems="center">
      {type && (
        <Box variant="small" color="text-body-secondary">
          <StatusIndicator type={type}>{progress.text}</StatusIndicator>
        </Box>
      )}
      <Button onClick={scan} loading={progress.state === 'running'} loadingText="Scanning" disabled={disabled} iconName="refresh">
        Scan now
      </Button>
      <LiveRegion hidden>{progress.text}</LiveRegion>
    </SpaceBetween>
  );
}
