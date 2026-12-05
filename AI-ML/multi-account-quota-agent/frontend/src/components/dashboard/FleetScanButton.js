// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Starts the scan of the scheduled workloads (the same scan the schedule runs) and reports what happened in words. Approvers only.
// A deployed stack starts the scan in the background and answers at once; the dashboards change when the scan ends, which for a large
// scope can take up to 15 minutes, so the text says that instead of promising a time and offers a refresh of the overview.
import { useRef, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import LiveRegion from '@cloudscape-design/components/live-region';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { friendlyNetworkMessage } from '../../lib/api';
import { startFleetScan } from '../../lib/endpoints';

export const STARTING_TEXT = 'Starting the scan of the scheduled workloads.';
export const STARTED_TEXT = 'Started a scan of the scheduled workloads. The dashboards update when it finishes; a large scope can take up to 15 minutes.';
export const COMPLETED_TEXT = 'The scan of the scheduled workloads finished.';

/**
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 * @param {Function} onRefresh Reads the overview again; offered after a scan was started so that its result can be fetched.
 */
export default function FleetScanButton({ notify, onRefresh }) {
  const [progress, setProgress] = useState({ state: 'idle', text: '' });
  // A ref, not state, so a second click in the same tick cannot start a second scan.
  const inFlight = useRef(false);

  const scan = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setProgress({ state: 'running', text: STARTING_TEXT });
    try {
      const result = await startFleetScan();
      const reference = result.correlationId ? ` Reference: ${result.correlationId}.` : '';
      const lead = result.message || (result.status === 'completed' ? COMPLETED_TEXT : STARTED_TEXT);
      const text = `${lead} New findings are sent to the configured notifiers.${reference}`;
      setProgress({ state: 'done', text });
      notify({ type: 'success', content: 'Fleet scan started.' });
    } catch (err) {
      const text = friendlyNetworkMessage(err);
      setProgress({ state: 'error', text });
      notify({ type: 'error', content: text });
    } finally {
      inFlight.current = false;
    }
  };

  const type = { running: 'in-progress', done: 'success', error: 'error' }[progress.state];
  return (
    <SpaceBetween size="xs" direction="horizontal" alignItems="center">
      {type && (
        <Box variant="small" color="text-body-secondary">
          <StatusIndicator type={type}>{progress.text}</StatusIndicator>
        </Box>
      )}
      {progress.state === 'done' && onRefresh && (
        <Button variant="inline-link" onClick={onRefresh}>
          Refresh the overview
        </Button>
      )}
      <Button onClick={scan} loading={progress.state === 'running'} loadingText="Starting" iconName="search">
        Scan fleet
      </Button>
      <LiveRegion hidden>{progress.text}</LiveRegion>
    </SpaceBetween>
  );
}
