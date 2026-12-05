// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The key figures of one workload snapshot: Critical, Warning, Watch, Health, how many quotas were measured, and the last scan.
import Box from '@cloudscape-design/components/box';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import { formatDateTime, formatNumber } from '../../lib/format';
import { agoText } from '../../lib/workloads';
import HealthIndicator from './HealthIndicator';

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

const BigNumber = ({ value }) => (
  <Box fontSize="display-l" fontWeight="light">
    {formatNumber(value)}
  </Box>
);

/**
 * @param {object|null} snapshot A normalized snapshot, or null before the first scan.
 */
export default function WorkloadSummary({ snapshot }) {
  const counts = snapshot ? snapshot.counts : null;
  return (
    <Container header={<Header variant="h2">Summary</Header>}>
      <ColumnLayout columns={3} variant="text-grid">
        <Metric label="Critical" caption="90% and above">
          {counts ? <BigNumber value={counts.critical} /> : <Box fontSize="display-l">-</Box>}
        </Metric>
        <Metric label="Warning" caption="80% to 89%">
          {counts ? <BigNumber value={counts.warning} /> : <Box fontSize="display-l">-</Box>}
        </Metric>
        <Metric label="Watch" caption="From the watch level to 79%">
          {counts ? <BigNumber value={counts.watch} /> : <Box fontSize="display-l">-</Box>}
        </Metric>
        <Metric label="Health">
          <HealthIndicator health={snapshot ? snapshot.health : 'NO_DATA'} stale={Boolean(snapshot && snapshot.stale)} />
        </Metric>
        <Metric label="Usage data">
          <Box fontSize="heading-xl" fontWeight="light">
            {counts ? `Measured ${formatNumber(counts.measured)} of ${formatNumber(counts.inspected)} quotas` : 'No scan yet'}
          </Box>
        </Metric>
        <Metric label="Last scan" caption={snapshot && snapshot.scannedAt ? formatDateTime(snapshot.scannedAt) : undefined}>
          <Box fontSize="heading-xl" fontWeight="light">
            {snapshot ? agoText(snapshot.ageSeconds) || formatDateTime(snapshot.scannedAt) : 'No scan yet'}
          </Box>
        </Metric>
      </ColumnLayout>
    </Container>
  );
}
