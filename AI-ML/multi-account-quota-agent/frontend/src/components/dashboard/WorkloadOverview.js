// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The overview of all workloads at the top of the Dashboard: three key figures and a table with one row per workload.
// The figures never add quota counts across workloads, because a service shared by two workloads is counted in each.
import { useMemo } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Link from '@cloudscape-design/components/link';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { compareBy, formatNumber } from '../../lib/format';
import { hashFor } from '../../lib/routes';
import { accountsText, agoText, healthRank, lastScanText, needsAttention } from '../../lib/workloads';
import CollectionTable from '../runs/CollectionTable';
import HealthIndicator from '../workloads/HealthIndicator';

const countOf = (key) => (workload) => (workload.summary ? workload.summary.counts[key] : null);
const countCell = (key) => (workload) => (workload.summary ? formatNumber(workload.summary.counts[key]) : '-');

function Metric({ label, children, caption }) {
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      <Box fontSize="display-l" fontWeight="light">
        {children}
      </Box>
      {caption && (
        <Box variant="small" display="block" color="text-body-secondary">
          {caption}
        </Box>
      )}
    </div>
  );
}

// The longest time since any workload was scanned; a workload never scanned has no age and is left out.
function oldestScan(workloads) {
  const ages = workloads.map((workload) => workload.summary && workload.summary.ageSeconds).filter((age) => Number.isFinite(age));
  return ages.length > 0 ? Math.max(...ages) : null;
}

/**
 * @param {object[]} workloads Normalized workloads (lib/workloads.js), each with its summary.
 * @param {object|null} scan The scan block of GET /workloads. Its last_scan_truncated and targets_ fields exist for approvers only.
 * @param {Function} onOpen onOpen(workloadId) opens the dashboard of one workload.
 * @param {string} error A message when the workloads could not be loaded; onReload retries.
 */
export default function WorkloadOverview({ workloads, scan, loading = false, error = '', onReload, onOpen }) {
  const columns = useMemo(
    () => [
      {
        id: 'name',
        header: 'Name',
        cell: (workload) => (
          <Link
            href={hashFor({ page: 'workloads', view: 'detail', workloadId: workload.workloadId })}
            onFollow={(event) => {
              event.preventDefault();
              if (onOpen) onOpen(workload.workloadId);
            }}
          >
            {workload.name}
          </Link>
        ),
        isRowHeader: true,
        sortingComparator: compareBy((workload) => workload.name.toLowerCase()),
        minWidth: 180,
      },
      {
        id: 'health',
        header: 'Health',
        cell: (workload) => <HealthIndicator health={workload.summary ? workload.summary.health : 'NO_DATA'} stale={Boolean(workload.summary && workload.summary.stale)} />,
        sortingComparator: compareBy((workload) => healthRank(workload.summary ? workload.summary.health : 'NO_DATA')),
        minWidth: 150,
      },
      { id: 'critical', header: 'Critical', cell: countCell('critical'), sortingComparator: compareBy((w) => countOf('critical')(w) ?? -1), minWidth: 90 },
      { id: 'warning', header: 'Warning', cell: countCell('warning'), sortingComparator: compareBy((w) => countOf('warning')(w) ?? -1), minWidth: 90 },
      { id: 'watch', header: 'Watch', cell: countCell('watch'), sortingComparator: compareBy((w) => countOf('watch')(w) ?? -1), minWidth: 90 },
      { id: 'services', header: 'Services', cell: (workload) => formatNumber(workload.services.length), sortingComparator: compareBy((w) => w.services.length), minWidth: 90 },
      { id: 'accounts', header: 'Accounts', cell: (workload) => accountsText(workload), minWidth: 110 },
      {
        id: 'lastScan',
        header: 'Last scan',
        cell: (workload) => lastScanText(workload.summary),
        sortingComparator: compareBy((workload) => (workload.summary && Number.isFinite(workload.summary.ageSeconds) ? -workload.summary.ageSeconds : -Infinity)),
        minWidth: 130,
      },
    ],
    [onOpen]
  );

  const attention = workloads.filter((workload) => needsAttention(workload.summary)).length;
  const oldest = oldestScan(workloads);
  const truncated = Boolean(scan && scan.lastScanTruncated === true);
  const skipped = scan && Number.isFinite(scan.targetsSkipped) ? scan.targetsSkipped : null;
  const planned = scan && Number.isFinite(scan.targetsPlanned) ? scan.targetsPlanned : null;

  return (
    <SpaceBetween size="l">
      {Boolean(error) && (
        <Alert type="warning" header="The workloads could not be loaded" action={onReload ? <Button onClick={onReload}>Retry</Button> : undefined}>
          {error}
        </Alert>
      )}
      {truncated && (
        <Alert type="warning" header="The last scan was partial">
          {skipped !== null && planned !== null
            ? `It did not reach ${formatNumber(skipped)} of ${formatNumber(planned)} accounts. They show data from an earlier scan, or none, until the next scan continues with them.`
            : 'Some accounts were not scanned. They show data from an earlier scan, or none, until the next scan continues with them.'}
        </Alert>
      )}
      <Container header={<Header variant="h2" description="One row per workload, from the scheduled scan.">All workloads</Header>}>
        <ColumnLayout columns={3} variant="text-grid">
          <Metric label="Workloads">{formatNumber(workloads.length)}</Metric>
          <Metric label="Need attention" caption="Critical or Warning">
            {formatNumber(attention)}
          </Metric>
          <Metric label="Oldest scan" caption={oldest === null ? undefined : 'Since the least recently scanned workload'}>
            {oldest === null ? 'No scan yet' : agoText(oldest)}
          </Metric>
        </ColumnLayout>
      </Container>
      <CollectionTable
        items={workloads}
        columnDefinitions={columns}
        trackBy="workloadId"
        ariaLabel="Workloads"
        variant="container"
        pageSize={60}
        loading={loading}
        loadingText="Loading workloads"
        emptyText="No workloads to show."
        header={<Header variant="h2" counter={`(${workloads.length})`}>Workloads</Header>}
      />
    </SpaceBetween>
  );
}
