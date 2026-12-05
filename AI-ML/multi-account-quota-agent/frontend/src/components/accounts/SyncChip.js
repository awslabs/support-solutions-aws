// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The chip of an organization's last sync, with visible text for every state (never colour only).
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { SYNC_LABELS, syncState } from '../../lib/accounts';

const TYPES = {
  never: 'pending',
  not_imported: 'info',
  queued: 'pending',
  running: 'in-progress',
  ok: 'success',
  partial: 'warning',
  error: 'error',
  interrupted: 'error',
};

export default function SyncChip({ organization }) {
  const state = syncState(organization);
  return <StatusIndicator type={TYPES[state]}>{SYNC_LABELS[state]}</StatusIndicator>;
}
