// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Opens the audit trail of one request or run. It renders nothing when the id is missing or not a usable trace ID, and it
// mounts the dialog only once it has been opened, so a long chat does not carry one hidden dialog per answer.
import { useCallback, useState } from 'react';
import Button from '@cloudscape-design/components/button';
import { isCorrelationId } from '../../lib/audit';
import { shortId } from '../../lib/format';
import AuditTrailModal from './AuditTrailModal';

/**
 * @param {string} correlationId The trace ID of the answer or run.
 * @param {string} [variant] Cloudscape button variant; a link by default so it can sit beside the trace ID.
 * @param {string} [label] Visible text. The accessible name starts with it and adds which trace the button is for.
 */
export default function AuditTrailButton({ correlationId, variant = 'inline-link', label = 'View audit trail' }) {
  const [opened, setOpened] = useState(false);
  const [visible, setVisible] = useState(false);
  const open = useCallback(() => {
    setOpened(true);
    setVisible(true);
  }, []);
  const close = useCallback(() => setVisible(false), []);

  if (!isCorrelationId(correlationId)) return null;
  return (
    <>
      <Button variant={variant} onClick={open} ariaLabel={`${label} for trace ${shortId(correlationId)}`}>
        {label}
      </Button>
      {opened && <AuditTrailModal correlationId={correlationId} visible={visible} onDismiss={close} />}
    </>
  );
}
