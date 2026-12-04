// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The first step of "Add account or organization": one box that takes a 12-digit account ID or an organization ID (o-...) and
// opens the matching wizard.
import { useEffect, useState } from 'react';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import FormField from '@cloudscape-design/components/form-field';
import Input from '@cloudscape-design/components/input';
import Modal from '@cloudscape-design/components/modal';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { ORGANIZATIONS_OFF_TEXT, classifyTarget } from '../../lib/accounts';

/**
 * @param {boolean} visible
 * @param {Function} onDismiss
 * @param {Function} onContinue Called with { kind: 'account'|'organization', id }.
 * @param {boolean|null} organizationsEnabled Whether organization onboarding is on; null while it is not known.
 */
export default function AddTargetDialog({ visible, onDismiss, onContinue, organizationsEnabled = null }) {
  const [text, setText] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    if (visible) {
      setText('');
      setError('');
    }
  }, [visible]);

  const submit = () => {
    const target = classifyTarget(text);
    if (target.error) {
      setError(target.error);
      return;
    }
    if (target.kind === 'organization' && organizationsEnabled === false) {
      setError(ORGANIZATIONS_OFF_TEXT(target.id));
      return;
    }
    onContinue({ kind: target.kind, id: target.id });
  };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header="Add account or organization"
      closeAriaLabel="Close"
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              Cancel
            </Button>
            <Button variant="primary" onClick={submit}>
              Continue
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <FormField
        label="Account ID or organization ID"
        description="Enter the 12-digit ID of one account, or the ID of an AWS organization to connect all of its accounts."
        errorText={error}
        i18nStrings={{ errorIconAriaLabel: 'Error' }}
      >
        <Input
          value={text}
          onChange={({ detail }) => {
            setText(detail.value);
            if (error) setError('');
          }}
          onKeyDown={({ detail }) => {
            if (detail.key === 'Enter') submit();
          }}
          placeholder="123456789012 or o-ab12cd34ef"
          autoComplete={false}
          autoFocus
          ariaRequired
        />
      </FormField>
    </Modal>
  );
}
