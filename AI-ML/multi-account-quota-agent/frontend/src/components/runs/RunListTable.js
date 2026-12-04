// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCallback, useMemo } from 'react';
import Header from '@cloudscape-design/components/header';
import { compareBy, formatNumber, formatTime, severityLabel, severityRank } from '../../lib/format';
import { getRunStats, runKey } from '../../lib/runData';
import { SeverityIndicator } from '../shared/StatusIndicators';
import CollectionTable from './CollectionTable';

// Null values sort below every number.
const num = (value) => (value === null || value === undefined ? -1 : value);

// Four narrow columns so the list fits beside the details without a horizontal scroll bar. Time and Severity sort;
// the two counts do not, because the sort arrow would make their columns wider than their numbers need.
// The pipeline ID and the service count are in the details pane.
const COLUMNS = [
  {
    id: 'time',
    header: 'Time',
    cell: (row) => formatTime(row.stats.time),
    sortingComparator: compareBy((row) => num(row.stats.time)),
    minWidth: 100,
  },
  {
    id: 'severity',
    header: 'Severity',
    cell: (row) => <SeverityIndicator severity={row.stats.severity} />,
    sortingComparator: compareBy((row) => severityRank(row.stats.severity)),
    minWidth: 112,
  },
  { id: 'found', header: 'Found', cell: (row) => formatNumber(row.stats.found), minWidth: 68 },
  { id: 'urgent', header: 'Urgent', cell: (row) => formatNumber(row.stats.urgent), minWidth: 76 },
];

const searchText = (row) => `${formatTime(row.stats.time)} ${severityLabel(row.stats.severity)} ${row.run.pipeline_id || ''}`;

const ARIA_LABELS = {
  selectionGroupLabel: 'Pipeline runs',
  allItemsSelectionLabel: () => 'Select all runs',
  itemSelectionLabel: (_, row) => `Select run from ${formatTime(row.stats.time)}, severity ${severityLabel(row.stats.severity)}`,
};

// Newest-first list of runs in this browser session with single selection. Selecting a row reports that run.
export default function RunListTable({ runs, selectedRun, onSelect }) {
  const rows = useMemo(() => runs.map((run) => ({ key: runKey(run), run, stats: getRunStats(run) })), [runs]);
  const selectedKey = selectedRun ? runKey(selectedRun) : null;
  const selectedRows = useMemo(() => rows.filter((row) => row.key === selectedKey), [rows, selectedKey]);
  const handleSelection = useCallback(
    ({ detail }) => {
      const [row] = detail.selectedItems;
      if (row) onSelect(row.run);
    },
    [onSelect]
  );

  return (
    <CollectionTable
      variant="container"
      header={
        <Header variant="h2" counter={`(${rows.length})`}>
          Run history
        </Header>
      }
      items={rows}
      columnDefinitions={COLUMNS}
      trackBy="key"
      ariaLabel="Your pipeline runs"
      ariaLabels={ARIA_LABELS}
      getSearchText={searchText}
      filteringLabel="Find runs"
      defaultSortColumnId="time"
      defaultSortDescending
      emptyText="No pipeline runs yet."
      selectionType="single"
      wrapLines={false}
      selectedItems={selectedRows}
      onSelectionChange={handleSelection}
    />
  );
}
