// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCollection } from '@cloudscape-design/collection-hooks';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Pagination from '@cloudscape-design/components/pagination';
import Table from '@cloudscape-design/components/table';
import TextFilter from '@cloudscape-design/components/text-filter';
import { CLEAR_FILTER_LABEL, PAGINATION_LABELS, matchCountText, renderAriaLive } from '../shared/tableLabels';

const PAGE_SIZE = 10;

// Table with client-side sorting. The text filter and pagination appear only when there are more rows than one page,
// which keeps short tables uncluttered. Column definitions should be module-level constants so sorting state stays stable.
export default function CollectionTable({
  items,
  columnDefinitions,
  trackBy,
  ariaLabel,
  ariaLabels,
  getSearchText,
  filteringLabel = 'Find rows',
  defaultSortColumnId,
  defaultSortDescending = false,
  emptyText = 'No rows to display.',
  header,
  variant = 'borderless',
  pageSize = PAGE_SIZE,
  ...tableProps
}) {
  const hasManyRows = items.length > pageSize;
  const defaultColumn = columnDefinitions.find((column) => column.id === defaultSortColumnId);
  const searchable = Boolean(getSearchText);

  const { items: pageItems, actions, filteredItemsCount, collectionProps, filterProps, paginationProps } = useCollection(items, {
    filtering: {
      filteringFunction: (item, text) => !searchable || getSearchText(item).toLowerCase().includes(text.trim().toLowerCase()),
      empty: (
        <Box textAlign="center" color="inherit">
          {emptyText}
        </Box>
      ),
      noMatch: (
        <Box textAlign="center" color="inherit">
          <Box variant="strong" display="block" color="inherit">
            No matches
          </Box>
          <Box variant="p" color="inherit" padding={{ bottom: 's' }}>
            No rows match the filter.
          </Box>
          <Button onClick={() => actions.setFiltering('')}>Clear filter</Button>
        </Box>
      ),
    },
    pagination: { pageSize },
    sorting: defaultColumn ? { defaultState: { sortingColumn: defaultColumn, isDescending: defaultSortDescending } } : {},
  });

  const showFilter = hasManyRows && searchable;
  const matchCount = filteredItemsCount === undefined ? items.length : filteredItemsCount;

  return (
    <Table
      {...collectionProps}
      variant={variant}
      contentDensity="compact"
      wrapLines
      header={header}
      columnDefinitions={columnDefinitions}
      items={pageItems}
      trackBy={trackBy}
      ariaLabels={{ tableLabel: ariaLabel, ...ariaLabels }}
      renderAriaLive={renderAriaLive}
      filter={
        showFilter ? (
          <TextFilter
            {...filterProps}
            filteringAriaLabel={filteringLabel}
            filteringPlaceholder={filteringLabel}
            filteringClearAriaLabel={CLEAR_FILTER_LABEL}
            countText={filterProps.filteringText ? matchCountText(matchCount) : undefined}
          />
        ) : undefined
      }
      pagination={paginationProps.pagesCount > 1 ? <Pagination {...paginationProps} ariaLabels={PAGINATION_LABELS} /> : undefined}
      {...tableProps}
    />
  );
}
