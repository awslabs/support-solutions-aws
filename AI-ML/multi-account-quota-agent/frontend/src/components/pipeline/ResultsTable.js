// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Shared table for the result sections: sorting always, text filter and pagination when the data calls for them.
import { useCollection } from '@cloudscape-design/collection-hooks';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Header from '@cloudscape-design/components/header';
import Pagination from '@cloudscape-design/components/pagination';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Table from '@cloudscape-design/components/table';
import TextFilter from '@cloudscape-design/components/text-filter';
import { CLEAR_FILTER_LABEL, PAGINATION_LABELS, matchCountText, renderAriaLive } from '../shared/tableLabels';

// The empty slot of a table: a short heading, an optional explanation and an optional action.
export function TableEmptyState({ title, body, action }) {
  return (
    <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
      <SpaceBetween size="xs">
        <Box variant="strong" color="inherit">
          {title}
        </Box>
        {body && (
          <Box variant="p" color="inherit">
            {body}
          </Box>
        )}
        {action}
      </SpaceBetween>
    </Box>
  );
}

/**
 * @param {string} title Section heading. The counter next to it follows the filter.
 * @param {string} [description]
 * @param {'h2'|'h3'} [headingVariant]
 * @param {'container'|'embedded'} [variant] Use embedded when the table sits inside another Container.
 * @param {object[]} items Rows. Each needs a unique rowId (see withRowIds).
 * @param {object[]} columnDefinitions Define these at module level so the default sort column keeps its identity.
 * @param {string} ariaLabel Accessible name of the table.
 * @param {object} [defaultSortColumn] One of columnDefinitions.
 * @param {string[]} [filterFields] Item fields the text filter searches. Omit for no filter.
 * @param {number} [pageSize]
 * @param {string} emptyTitle
 * @param {string} [emptyBody]
 * @param {import('react').ReactNode} [footer]
 */
export default function ResultsTable({
  title,
  description,
  headingVariant = 'h2',
  variant = 'container',
  items,
  columnDefinitions,
  ariaLabel,
  defaultSortColumn,
  defaultSortDescending = false,
  filterFields,
  filterLabel,
  filterPlaceholder,
  pageSize = 10,
  emptyTitle,
  emptyBody,
  footer,
}) {
  const { items: pageItems, actions, filteredItemsCount, collectionProps, filterProps, paginationProps } = useCollection(items, {
    filtering: filterFields ? { fields: filterFields } : undefined,
    pagination: { pageSize },
    sorting: defaultSortColumn ? { defaultState: { sortingColumn: defaultSortColumn, isDescending: defaultSortDescending } } : {},
  });

  const isFiltering = Boolean(filterFields) && filterProps.filteringText.length > 0;
  const counter = isFiltering ? `(${filteredItemsCount}/${items.length})` : `(${items.length})`;
  const noMatch = (
    <TableEmptyState
      title="No matches"
      body="No rows match the text you entered."
      action={<Button onClick={() => actions.setFiltering('')}>Clear filter</Button>}
    />
  );

  return (
    <Table
      {...collectionProps}
      variant={variant}
      header={
        <Header variant={headingVariant} counter={counter} description={description}>
          {title}
        </Header>
      }
      items={pageItems}
      columnDefinitions={columnDefinitions}
      trackBy="rowId"
      wrapLines
      ariaLabels={{ tableLabel: ariaLabel }}
      renderAriaLive={renderAriaLive}
      empty={isFiltering ? noMatch : <TableEmptyState title={emptyTitle} body={emptyBody} />}
      footer={footer}
      filter={
        filterFields && items.length > 0 ? (
          <TextFilter
            {...filterProps}
            filteringPlaceholder={filterPlaceholder}
            filteringAriaLabel={filterLabel}
            filteringClearAriaLabel={CLEAR_FILTER_LABEL}
            countText={isFiltering ? matchCountText(filteredItemsCount) : undefined}
          />
        ) : undefined
      }
      pagination={paginationProps.pagesCount > 1 ? <Pagination {...paginationProps} ariaLabels={PAGINATION_LABELS} /> : undefined}
    />
  );
}
