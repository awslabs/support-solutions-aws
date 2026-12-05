// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Strings shared by every table that uses useCollection, so screen readers hear the same wording on each page.
import { plural } from '../../lib/format';

export const PAGINATION_LABELS = {
  nextPageLabel: 'Next page',
  previousPageLabel: 'Previous page',
  paginationLabel: 'Table pagination',
  pageLabel: (pageNumber) => `Page ${pageNumber} of all pages`,
};

export const renderAriaLive = ({ firstIndex, lastIndex, totalItemsCount }) =>
  `Displaying items ${firstIndex} to ${lastIndex}${totalItemsCount ? ` of ${totalItemsCount}` : ''}`;

export const matchCountText = (count) => `${count} ${plural(count, 'match', 'matches')}`;

export const CLEAR_FILTER_LABEL = 'Clear filter text';
