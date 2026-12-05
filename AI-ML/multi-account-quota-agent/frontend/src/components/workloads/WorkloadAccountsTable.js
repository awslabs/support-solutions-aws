// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One row per account of the snapshot, worst first, 25 to a page with a filter. A snapshot keeps at most 1,500 accounts; the
// header says so when the workload has more.
import { useMemo } from 'react';
import Header from '@cloudscape-design/components/header';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { compareBy, formatDateTime, formatNumber, formatPct, plural } from '../../lib/format';
import CollectionTable from '../runs/CollectionTable';

const PAGE_SIZE = 25;
const lastFour = (id) => String(id).slice(-4);

// The server names the account; an id it could not name reads "Account …1234", and the hub "This account".
export const entryLabel = (entry) => entry.alias || (entry.accountId === 'self' ? 'This account' : `Account …${lastFour(entry.accountId)}`);

const COLUMNS = [
  { id: 'account', header: 'Account', cell: entryLabel, isRowHeader: true, sortingComparator: compareBy((entry) => entryLabel(entry).toLowerCase()), minWidth: 200 },
  { id: 'critical', header: 'Critical', cell: (entry) => formatNumber(entry.critical), sortingField: 'critical', minWidth: 90 },
  { id: 'warning', header: 'Warning', cell: (entry) => formatNumber(entry.warning), sortingField: 'warning', minWidth: 90 },
  { id: 'watch', header: 'Watch', cell: (entry) => formatNumber(entry.watch), sortingField: 'watch', minWidth: 90 },
  {
    id: 'measured',
    header: 'Measured',
    cell: (entry) => (entry.trackable === 0 && entry.inspected > 0 ? 'No usage data' : `${formatNumber(entry.measured)} of ${formatNumber(entry.inspected)}`),
    sortingField: 'measured',
    minWidth: 130,
  },
  { id: 'highest', header: 'Highest utilization', cell: (entry) => formatPct(entry.maxPct), sortingComparator: compareBy((entry) => (entry.maxPct === null ? -1 : entry.maxPct)), minWidth: 150 },
  { id: 'errors', header: 'Errors', cell: (entry) => formatNumber(entry.errors), sortingField: 'errors', minWidth: 80 },
  {
    id: 'scanned',
    header: 'Last scanned',
    cell: (entry) => (
      <>
        {entry.scannedAt ? formatDateTime(entry.scannedAt) : 'Never'}
        {entry.stale && (
          <>
            {' '}
            <StatusIndicator type="warning">Stale</StatusIndicator>
          </>
        )}
      </>
    ),
    sortingComparator: compareBy((entry) => entry.scannedAt || ''),
    minWidth: 220,
  },
];

const searchText = (entry) => `${entryLabel(entry)} ${entry.accountId}`;

export default function WorkloadAccountsTable({ entries, total }) {
  const items = useMemo(() => entries, [entries]);
  return (
    <CollectionTable
      items={items}
      columnDefinitions={COLUMNS}
      trackBy="accountId"
      ariaLabel="Accounts in this workload"
      variant="container"
      pageSize={PAGE_SIZE}
      getSearchText={searchText}
      filteringLabel="Find an account"
      defaultSortColumnId="critical"
      defaultSortDescending
      emptyText="No account has been scanned yet."
      header={
        <Header
          variant="h2"
          counter={`(${formatNumber(total)})`}
          description={total > entries.length ? `The ${formatNumber(entries.length)} ${plural(entries.length, 'account')} with the most findings.` : 'Worst first.'}
        >
          Accounts
        </Header>
      }
    />
  );
}
