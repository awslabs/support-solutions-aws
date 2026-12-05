// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// What the last scan covered: accounts, units, errors, the modelled cost for approvers, and the note that shared services are
// counted in every workload that uses them. Only approvers receive the whole coverage object; everyone else receives the
// reduced one (accounts in scope, showing an earlier scan, never scanned), so only those fields are shown to them, whether or not
// they can use every account of the workload.
import Box from '@cloudscape-design/components/box';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Table from '@cloudscape-design/components/table';
import { formatNumber } from '../../lib/format';

export const SHARED_SERVICES_NOTE = 'Services shared with other workloads are counted in each, so these figures do not add up.';

function Fact({ label, value }) {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      <Box>{value}</Box>
    </div>
  );
}

const ERROR_COLUMNS = [
  { id: 'account', header: 'Account', cell: (error) => (error.accountId === 'self' ? 'This account' : error.accountId || '-'), isRowHeader: true },
  { id: 'region', header: 'Region', cell: (error) => error.region || '-' },
  { id: 'service', header: 'Service', cell: (error) => error.service || '-' },
  { id: 'code', header: 'Error code', cell: (error) => error.code || '-' },
  { id: 'kind', header: 'Kind', cell: (error) => error.kind || '-' },
];

function costText(cost) {
  if (!cost) return '';
  const queries = `${formatNumber(cost.metricQueriesPerScan)} metric queries per scan`;
  if (cost.usdPerMonth === null || cost.scansPerMonth === null) return `Modelled: about ${queries}.`;
  return `Modelled: about ${queries}, ${formatNumber(Math.round(cost.scansPerMonth))} scans a month, about ${cost.usdPerMonth.toFixed(2)} USD a month at list price.`;
}

/**
 * @param {object} snapshot A normalized snapshot.
 * @param {boolean} detailed True for an approver, who receives every coverage field.
 */
export default function CoveragePanel({ snapshot, detailed = true }) {
  const { coverage, counts, cost, errors } = snapshot;
  const facts = detailed
    ? [
        ['Accounts in scope', coverage.targetsExpected],
        ['Scanned in the last scan', coverage.targetsComplete],
        ['Skipped for lack of time', coverage.targetsSkipped],
        ['Showing an earlier scan', coverage.targetsCarried],
        ['Never scanned', coverage.targetsNeverScanned],
        ['Not reachable', coverage.targetsFailed],
        ['Waiting for their spoke role', coverage.targetsPendingRole],
        ['Without a Region', coverage.targetsNoRegion],
        ['Selectors that match no account', coverage.entriesUnmatched],
        ['Metric queries in the last scan', counts.metricQueries],
      ]
    : [
        ['Accounts you can use', coverage.targetsExpected],
        ['Showing an earlier scan', coverage.targetsCarried],
        ['Never scanned', coverage.targetsNeverScanned],
      ];
  return (
    <Container header={<Header variant="h2" description={SHARED_SERVICES_NOTE}>Coverage</Header>}>
      <ColumnLayout columns={3} variant="text-grid">
        {facts.map(([label, value]) => (
          <Fact key={label} label={label} value={formatNumber(value)} />
        ))}
      </ColumnLayout>
      {cost && (
        <Box variant="small" color="text-body-secondary" padding={{ top: 's' }}>
          {costText(cost)}
        </Box>
      )}
      {errors.length > 0 && (
        <Table
          variant="embedded"
          columnDefinitions={ERROR_COLUMNS}
          items={errors}
          trackBy={(error) => `${error.accountId}|${error.region}|${error.service}|${error.code}|${error.kind}`}
          ariaLabels={{ tableLabel: 'Errors in the last scan' }}
          header={<Header variant="h3" counter={`(${errors.length})`}>Errors in the last scan</Header>}
        />
      )}
    </Container>
  );
}
