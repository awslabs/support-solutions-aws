// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Tells the user that a selection matched more accounts than an interactive question or run can use (the first 25), so a
// partial answer is never mistaken for a complete one. It shows what the last answer reported (reportSelection of the
// account directory), or the `selection` prop when a page passes one.
import { useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import { useAccountDirectory } from './AccountDirectory';

export const selectionNoticeText = ({ matched, used }) =>
  `Your selection matches ${matched} accounts. Interactive questions and runs use the first ${used}. Choose an organizational unit, or create a workload for scheduled coverage.`;

/**
 * @param {{matched: number, used: number, truncated: boolean}} [selection] A normalized selection note; omitted = the directory's.
 */
export default function SelectionNotice({ selection }) {
  const directory = useAccountDirectory();
  const note = selection === undefined ? directory.selectionNote : selection;
  const [dismissed, setDismissed] = useState('');
  if (!note || !note.truncated) return null;
  const key = `${note.matched}:${note.used}`;
  if (dismissed === key) return null;
  return (
    <Alert type="info" dismissible onDismiss={() => setDismissed(key)} dismissAriaLabel="Dismiss" statusIconAriaLabel="Info">
      {selectionNoticeText(note)}
    </Alert>
  );
}

export const removedSelectorsText = (names) =>
  `Removed from your account selection because none of their accounts can be used right now: ${names.join(', ')}. Choose them again once their accounts have the Multi-Account Quota Agent role.`;

// Tells the user that the saved account selection was changed because part of it matched no usable account.
export function RemovedSelectionNotice() {
  const { removedSelectors, dismissRemovedSelectors } = useAccountDirectory();
  if (!removedSelectors || removedSelectors.length === 0) return null;
  return (
    <Alert type="info" dismissible onDismiss={dismissRemovedSelectors} dismissAriaLabel="Dismiss" statusIconAriaLabel="Info">
      {removedSelectorsText(removedSelectors)}
    </Alert>
  );
}
