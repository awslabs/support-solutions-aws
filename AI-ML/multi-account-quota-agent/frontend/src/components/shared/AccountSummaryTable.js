// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One row per account in a set of quotas: how many are critical, warning or watch, and the highest utilization.
// Used for the results of a multi-account run and for the Dashboard fleet table.
import { useMemo } from 'react';
import { useCollection } from '@cloudscape-design/collection-hooks';
import Box from '@cloudscape-design/components/box';
import Header from '@cloudscape-design/components/header';
import Pagination from '@cloudscape-design/components/pagination';
import Table from '@cloudscape-design/components/table';
import { accountIndex, summarizeByAccount } from '../../lib/accounts';
import { compareBy, formatNumber, formatPct } from '../../lib/format';
import { PAGINATION_LABELS, renderAriaLive } from './tableLabels';

// One page of rows at a time: a run over hundreds of accounts has a row for each of them, and the table must not render them all.
export const SUMMARY_PAGE_SIZE = 25;

const COLUMNS = [
  { id: 'account', header: 'Account', cell: (row) => row.label, isRowHeader: true, sortingComparator: compareBy((row) => row.label), minWidth: 180 },
  { id: 'regions', header: 'Regions', cell: (row) => (row.regions.length > 0 ? row.regions.join(', ') : '-'), minWidth: 140 },
  { id: 'total', header: 'Quotas', cell: (row) => formatNumber(row.total), sortingField: 'total', minWidth: 90 },
  { id: 'critical', header: 'Critical', cell: (row) => formatNumber(row.critical), sortingField: 'critical', minWidth: 90 },
  { id: 'warning', header: 'Warning', cell: (row) => formatNumber(row.warning), sortingField: 'warning', minWidth: 90 },
  { id: 'watch', header: 'Watch', cell: (row) => formatNumber(row.watch), sortingField: 'watch', minWidth: 90 },
  {
    id: 'highest',
    header: 'Highest utilization',
    cell: (row) => (row.highest === null ? '-' : `${formatPct(row.highest)}${row.highestQuota ? ` (${row.highestQuota})` : ''}`),
    sortingComparator: compareBy((row) => (row.highest === null ? -1 : row.highest)),
    minWidth: 220,
  },
];

/**
 * @param {object[]} quotas Quotas from a Detect step. A quota without an account_id belongs to the account the stack runs in.
 * @param {object[]|Map} accounts The registry (an array, or a Map from id to account), for aliases.
 */
export default function AccountSummaryTable({ quotas, accounts, title = 'By account', description, variant = 'container', actions, emptyText }) {
  const index = useMemo(() => accountIndex(accounts), [accounts]);
  const rows = useMemo(() => summarizeByAccount(quotas, index), [quotas, index]);
  const { items, collectionProps, paginationProps } = useCollection(rows, { pagination: { pageSize: SUMMARY_PAGE_SIZE }, sorting: {} });
  return (
    <Table
      {...collectionProps}
      variant={variant}
      items={items}
      trackBy="id"
      columnDefinitions={COLUMNS}
      wrapLines
      ariaLabels={{ tableLabel: title }}
      renderAriaLive={renderAriaLive}
      pagination={paginationProps.pagesCount > 1 ? <Pagination {...paginationProps} ariaLabels={PAGINATION_LABELS} /> : undefined}
      header={
        <Header variant="h2" counter={`(${rows.length})`} description={description} actions={actions}>
          {title}
        </Header>
      }
      empty={
        <Box textAlign="center" color="inherit">
          {emptyText || 'No quotas to summarize.'}
        </Box>
      }
    />
  );
}
