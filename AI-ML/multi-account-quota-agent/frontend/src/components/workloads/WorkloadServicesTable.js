// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One row per service of the snapshot. Hidden by the page when the server sends no by-service table (a restricted view).
import Header from '@cloudscape-design/components/header';
import { compareBy, formatNumber } from '../../lib/format';
import CollectionTable from '../runs/CollectionTable';

const COLUMNS = [
  { id: 'service', header: 'Service', cell: (row) => row.service, isRowHeader: true, sortingComparator: compareBy((row) => row.service), minWidth: 160 },
  { id: 'critical', header: 'Critical', cell: (row) => formatNumber(row.critical), sortingField: 'critical', minWidth: 90 },
  { id: 'warning', header: 'Warning', cell: (row) => formatNumber(row.warning), sortingField: 'warning', minWidth: 90 },
  { id: 'watch', header: 'Watch', cell: (row) => formatNumber(row.watch), sortingField: 'watch', minWidth: 90 },
  { id: 'quotas', header: 'Quotas', cell: (row) => formatNumber(row.inspected), sortingField: 'inspected', minWidth: 90 },
  {
    id: 'measured',
    header: 'Measured',
    cell: (row) => (row.trackable === 0 ? 'No usage data' : `${formatNumber(row.measured)} of ${formatNumber(row.inspected)}`),
    sortingField: 'measured',
    minWidth: 140,
  },
  { id: 'accounts', header: 'Accounts', cell: (row) => formatNumber(row.accounts), sortingField: 'accounts', minWidth: 90 },
  { id: 'errors', header: 'Errors', cell: (row) => formatNumber(row.errors), sortingField: 'errors', minWidth: 80 },
];

export default function WorkloadServicesTable({ services }) {
  return (
    <CollectionTable
      items={services}
      columnDefinitions={COLUMNS}
      trackBy="service"
      ariaLabel="Services in this workload"
      variant="container"
      pageSize={25}
      getSearchText={(row) => row.service}
      filteringLabel="Find a service"
      defaultSortColumnId="critical"
      defaultSortDescending
      emptyText="No service has been scanned yet."
      header={
        <Header variant="h2" counter={`(${services.length})`} description="Services whose quotas were read in the last scan.">
          Services
        </Header>
      }
    />
  );
}
