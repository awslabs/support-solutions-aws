// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import Box from '@cloudscape-design/components/box';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import { formatNumber, formatPct, numberOrNull, shortId } from '../../lib/format';
import { formatDuration, formatRunTime } from '../../lib/runData';
import { SeverityIndicator } from '../shared/StatusIndicators';

function Metric({ label, caption, children }) {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      {children}
      {caption && (
        <Box variant="small" display="block" color="text-body-secondary">
          {caption}
        </Box>
      )}
    </div>
  );
}

function BigNumber({ value }) {
  return (
    <Box fontSize="display-l" fontWeight="light">
      {value === null || value === undefined ? '-' : formatNumber(value)}
    </Box>
  );
}

// Key figures for the newest run. Figures that depend on a step that failed show a dash instead of a misleading zero.
export default function LatestRunSummary({ run, stats }) {
  const config = (run && run.config) || {};
  const threshold = numberOrNull(config.threshold_pct);
  const counts = stats.detectOk ? stats.counts : {};
  const duration = formatDuration(run.started_at, run.completed_at);
  const runId = shortId(run.pipeline_id);

  return (
    <Container header={<Header variant="h2" description={runId === '-' ? undefined : `Pipeline run ${runId}`}>Latest run</Header>}>
      <ColumnLayout columns={4} variant="text-grid">
        <Metric label="Severity">
          <SeverityIndicator severity={stats.severity} />
        </Metric>
        <Metric label="Critical quotas" caption="90% and above">
          <BigNumber value={counts.critical} />
        </Metric>
        <Metric label="Warning quotas" caption="80% to 89%">
          <BigNumber value={counts.warning} />
        </Metric>
        <Metric label="Watch quotas" caption="Below 80%">
          <BigNumber value={counts.watch} />
        </Metric>
        <Metric label="Urgent exhaustions" caption="Predicted in under 14 days">
          <BigNumber value={stats.urgent} />
        </Metric>
        <Metric label="Quotas found" caption={threshold === null ? undefined : `At or above ${formatPct(threshold)}`}>
          <BigNumber value={stats.found} />
        </Metric>
        <Metric label="Services scanned" caption={stats.region ? `Region ${stats.region}` : undefined}>
          <BigNumber value={stats.scanned} />
        </Metric>
        <Metric label="Run time" caption={duration === '-' ? undefined : `Completed in ${duration}`}>
          <Box fontSize="heading-xl" fontWeight="light">
            {formatRunTime(stats.time)}
          </Box>
        </Metric>
      </ColumnLayout>
    </Container>
  );
}
