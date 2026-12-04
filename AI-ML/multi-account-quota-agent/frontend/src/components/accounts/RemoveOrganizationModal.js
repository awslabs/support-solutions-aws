// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Confirms the removal of an organization and asks what happens to the accounts that were imported from it.
import { useEffect, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Modal from '@cloudscape-design/components/modal';
import RadioGroup from '@cloudscape-design/components/radio-group';
import SpaceBetween from '@cloudscape-design/components/space-between';

/**
 * @param {object|null} organization The organization to remove; the dialog is shown while it is set.
 * @param {Function} onConfirm Called with 'disable' or 'remove'.
 */
export default function RemoveOrganizationModal({ organization, busy, onConfirm, onDismiss }) {
  const [members, setMembers] = useState('disable');
  useEffect(() => {
    if (organization) setMembers('disable');
  }, [organization]);
  return (
    <Modal
      visible={Boolean(organization)}
      onDismiss={onDismiss}
      header={`Remove ${organization ? organization.alias : 'organization'}?`}
      closeAriaLabel="Close"
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              Cancel
            </Button>
            <Button variant="primary" loading={busy} onClick={() => onConfirm(members)}>
              Remove organization
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        <Box>
          Multi-Account Quota Agent stops syncing this organization. The roles in the organization are not touched; delete the onboarding stack there to remove them.
        </Box>
        <RadioGroup
          value={members}
          onChange={({ detail }) => setMembers(detail.value)}
          items={[
            { value: 'disable', label: 'Disable its accounts', description: 'The imported accounts stay in the list as Disabled and can be enabled again if you register the organization again.' },
            { value: 'remove', label: 'Remove its accounts', description: 'The imported accounts are deleted from the list. Accounts that you converted to individually registered accounts stay.' },
          ]}
          ariaLabel="What happens to the imported accounts"
        />
      </SpaceBetween>
    </Modal>
  );
}
