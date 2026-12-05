// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The health of a workload as an icon and a word, never colour alone; "Stale" is a second indicator when the last scan is old.
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { healthLabel, healthType } from '../../lib/workloads';

export default function HealthIndicator({ health, stale = false }) {
  return (
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <StatusIndicator type={healthType(health)}>{healthLabel(health)}</StatusIndicator>
      {stale && <StatusIndicator type="warning">Stale</StatusIndicator>}
    </SpaceBetween>
  );
}
