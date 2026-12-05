// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Audit trail: the events the audit table holds for one correlation id (GET /audit/events), oldest first, with the redacted
// record behind each row. A person sees their own records; an approver sees every record of the request.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CodeView } from '@cloudscape-design/code-view';
import jsonHighlight from '@cloudscape-design/code-view/highlight/json';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import Header from '@cloudscape-design/components/header';
import Link from '@cloudscape-design/components/link';
import Modal from '@cloudscape-design/components/modal';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Table from '@cloudscape-design/components/table';
import { ApiError, friendlyNetworkMessage } from '../../lib/api';
import {
  actorName,
  describeAuditEvent,
  formatLocalTime,
  formatUtcTime,
  isCorrelationId,
  outcomeLabel,
  outcomeType,
  recordJson,
} from '../../lib/audit';
import { fetchAuditEvents } from '../../lib/endpoints';
import { pageHref } from '../AppShell';
import { useAccountDirectory } from '../accounts/AccountDirectory';

const ACCESS_HINT = 'You can only see your own records unless you are an approver.';
// A person who may not read the records, or a route that is not there: asking again will not help.
const NO_ACCESS_STATUSES = [401, 403, 404];
const RECORD_LABELS = { lineNumberLabel: 'Line number', codeLabel: 'Audit record JSON' };
// A long record would stretch the dialog, so the viewer scrolls inside a fixed-height region. Cloudscape has no prop for this.
const SCROLL_REGION = { maxHeight: 320, overflowY: 'auto' };

// What to tell the reader, and whether asking again could change the answer.
function describeProblem(err) {
  const message = friendlyNetworkMessage(err);
  const status = err instanceof ApiError ? err.status : 0;
  if (NO_ACCESS_STATUSES.includes(status)) {
    return { header: 'You cannot view these audit records', text: `${ACCESS_HINT} ${message}`, canRetry: false };
  }
  if (status === 400) return { header: 'This trace ID cannot be looked up', text: message, canRetry: false };
  return { header: 'The audit records could not be loaded', text: message, canRetry: true };
}

const INVALID_ID_PROBLEM = {
  header: 'This trace ID cannot be looked up',
  text: 'A trace ID is 8 to 64 letters, digits or hyphens.',
  canRetry: false,
};

function RecordJson({ id, event }) {
  const json = useMemo(() => recordJson(event), [event]);
  return (
    <div id={id} style={SCROLL_REGION} role="region" aria-label={`Record of ${event.action}`} tabIndex={0}>
      <CodeView
        content={json}
        highlight={jsonHighlight}
        wrapLines
        i18nStrings={RECORD_LABELS}
        actions={
          <CopyToClipboard
            variant="icon"
            popoverRenderWithPortal
            textToCopy={json}
            copyButtonAriaLabel="Copy record"
            copySuccessText="Record copied"
            copyErrorText="Record could not be copied"
          />
        }
      />
    </div>
  );
}

function TimeCell({ event }) {
  // The cell reads in the viewer's time zone; the tooltip gives the UTC time the record was written with.
  return (
    <time dateTime={event.ts} title={formatUtcTime(event.ts)}>
      {formatLocalTime(event.ts)}
    </time>
  );
}

function WhoCell({ event }) {
  return (
    <SpaceBetween size="xxxs">
      <span>{actorName(event)}</span>
      {event.groups.length > 0 && (
        <Box variant="small" color="text-body-secondary">
          Groups: {event.groups.join(', ')}
        </Box>
      )}
      {event.sourceIp && (
        <Box variant="small" color="text-body-secondary">
          From {event.sourceIp}
        </Box>
      )}
    </SpaceBetween>
  );
}

function WhatCell({ event, accounts, expanded, onToggle }) {
  const lines = describeAuditEvent(event, accounts);
  const recordId = `audit-record-${event.key}`;
  return (
    <SpaceBetween size="xxs">
      {lines.map((line, index) => (
        <div key={index}>{line}</div>
      ))}
      <Button
        variant="inline-link"
        ariaExpanded={expanded}
        ariaControls={expanded ? recordId : undefined}
        ariaLabel={`${expanded ? 'Hide' : 'Show'} details of ${event.action} at ${formatLocalTime(event.ts)}`}
        onClick={() => onToggle(event.key)}
      >
        {expanded ? 'Hide details' : 'Show details'}
      </Button>
      {expanded && <RecordJson id={recordId} event={event} />}
    </SpaceBetween>
  );
}

function buildColumns({ accounts, expandedKeys, onToggle }) {
  return [
    { id: 'time', header: 'Time', cell: (event) => <TimeCell event={event} />, isRowHeader: true, minWidth: 170 },
    { id: 'action', header: 'Action', cell: (event) => event.action || '-', minWidth: 150 },
    {
      id: 'outcome',
      header: 'Outcome',
      cell: (event) => <StatusIndicator type={outcomeType(event.outcome)}>{outcomeLabel(event.outcome)}</StatusIndicator>,
      minWidth: 120,
    },
    { id: 'who', header: 'Who', cell: (event) => <WhoCell event={event} />, minWidth: 200 },
    {
      id: 'what',
      header: 'What',
      cell: (event) => <WhatCell event={event} accounts={accounts} expanded={expandedKeys.has(event.key)} onToggle={onToggle} />,
      minWidth: 320,
    },
  ];
}

const EMPTY_STATE = (
  <Box textAlign="center" color="inherit">
    <Box variant="strong" display="block" color="inherit">
      No audit records found for this ID
    </Box>
    <Box variant="p" color="inherit">
      Records can take a few seconds to appear; use Refresh to check again. {ACCESS_HINT}
    </Box>
  </Box>
);

/**
 * @param {string} correlationId The trace ID shown under an answer or on a run.
 * @param {boolean} visible Whether the dialog is open. The records are read each time it opens.
 * @param {Function} onDismiss Called when the reader closes the dialog.
 */
export default function AuditTrailModal({ correlationId, visible, onDismiss }) {
  const { accounts } = useAccountDirectory();
  const [state, setState] = useState({ loading: false, events: [], problem: null });
  const [expandedKeys, setExpandedKeys] = useState(() => new Set());
  const latest = useRef(0);
  const request = useRef(null);

  const load = useCallback(async () => {
    if (request.current) request.current.abort();
    latest.current += 1;
    const attempt = latest.current;
    if (!isCorrelationId(correlationId)) {
      setState({ loading: false, events: [], problem: INVALID_ID_PROBLEM });
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setState((previous) => ({ ...previous, loading: true, problem: null }));
    try {
      const events = await fetchAuditEvents(correlationId, { signal: controller.signal });
      if (attempt === latest.current) setState({ loading: false, events, problem: null });
    } catch (err) {
      if (attempt !== latest.current || (err && err.name === 'AbortError')) return;
      setState({ loading: false, events: [], problem: describeProblem(err) });
    }
  }, [correlationId]);

  useEffect(() => {
    if (!visible) return undefined;
    load();
    return () => {
      // Closing the dialog, or asking for another id, drops the answer that is still on its way.
      latest.current += 1;
      if (request.current) request.current.abort();
    };
  }, [visible, load]);

  const toggle = useCallback((key) => {
    setExpandedKeys((previous) => {
      const next = new Set(previous);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const columns = useMemo(() => buildColumns({ accounts, expandedKeys, onToggle: toggle }), [accounts, expandedKeys, toggle]);
  const { loading, events, problem } = state;

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      size="max"
      header="Audit trail"
      closeAriaLabel="Close audit trail"
      footer={
        <Box float="right">
          <Button variant="primary" onClick={onDismiss}>
            Close
          </Button>
        </Box>
      }
    >
      <SpaceBetween size="m">
        <Box>
          Records stored under trace ID{' '}
          <CopyToClipboard
            variant="inline"
            textToCopy={correlationId}
            textToDisplay={correlationId}
            copyButtonAriaLabel="Copy trace ID"
            copySuccessText="Trace ID copied"
            copyErrorText="Trace ID could not be copied"
          />
          , oldest first.
        </Box>
        {problem ? (
          <Alert
            type="error"
            header={problem.header}
            statusIconAriaLabel="Error"
            action={problem.canRetry ? <Button onClick={load}>Retry</Button> : undefined}
          >
            {problem.text}
          </Alert>
        ) : (
          <Table
            variant="embedded"
            trackBy="key"
            items={events}
            columnDefinitions={columns}
            loading={loading}
            loadingText="Loading audit records"
            empty={EMPTY_STATE}
            wrapLines
            cellVerticalAlign="top"
            ariaLabels={{ tableLabel: 'Audit records for this trace ID' }}
            header={
              <Header
                variant="h3"
                counter={loading ? undefined : `(${events.length})`}
                actions={<Button iconName="refresh" ariaLabel="Refresh audit records" onClick={load} loading={loading} />}
              >
                Records
              </Header>
            }
          />
        )}
        <Box variant="small" color="text-body-secondary">
          Records are written once. The application cannot edit or delete them. They are kept in your own DynamoDB audit table (default retention
          400 days) and are archived to an S3 bucket with Object Lock. See <Link href={pageHref('about')} fontSize="inherit">About</Link>.
        </Box>
      </SpaceBetween>
    </Modal>
  );
}
