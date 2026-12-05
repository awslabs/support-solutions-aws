// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Tabs from '@cloudscape-design/components/tabs';
import { formatDateTime } from '../../lib/format';
import { runKey } from '../../lib/runData';
import AuditTrailButton from '../audit/AuditTrailButton';
import RunJsonTab from './RunJsonTab';
import RunStepsTab from './RunStepsTab';
import RunSummaryTab from './RunSummaryTab';

// Details for one run. The chosen tab is kept while you move between runs; the content of each tab resets per run.
export default function RunDetails({ run }) {
  const [activeTabId, setActiveTabId] = useState('summary');
  const key = runKey(run);
  const started = formatDateTime(run.started_at);

  const tabs = [
    { id: 'summary', label: 'Summary', content: <RunSummaryTab key={key} run={run} /> },
    { id: 'steps', label: 'Steps', content: <RunStepsTab key={key} run={run} /> },
    { id: 'json', label: 'JSON', content: <RunJsonTab key={key} run={run} /> },
  ];

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={started === '-' ? undefined : `Started ${started}`}
          actions={<AuditTrailButton correlationId={run.correlation_id} variant="normal" />}
        >
          Run details
        </Header>
      }
    >
      <Tabs tabs={tabs} activeTabId={activeTabId} onChange={({ detail }) => setActiveTabId(detail.activeTabId)} ariaLabel="Run details" />
    </Container>
  );
}
