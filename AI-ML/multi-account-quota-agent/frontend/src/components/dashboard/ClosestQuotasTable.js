// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import Header from '@cloudscape-design/components/header';
import Table from '@cloudscape-design/components/table';
import { formatPct, quotaKey } from '../../lib/format';
import { closestToLimit, withRowKeys } from '../../lib/runData';
import { QuotaStatusIndicator } from '../shared/StatusIndicators';

const ROWS = 5;

const COLUMNS = [
  { id: 'service', header: 'Service', cell: (quota) => quota.service || '-', minWidth: 140 },
  { id: 'quota', header: 'Quota', cell: (quota) => quota.quota_name || quota.quota_code || '-', isRowHeader: true, minWidth: 240 },
  { id: 'utilization', header: 'Utilization', cell: (quota) => formatPct(quota.utilization_pct), minWidth: 110 },
  {
    id: 'status',
    header: 'Status',
    cell: (quota) => <QuotaStatusIndicator status={quota.status} />,
    minWidth: 120,
  },
];

// A table that spans several accounts says which account a quota belongs to.
const accountColumn = (accountLabel) => ({
  id: 'account',
  header: 'Account',
  cell: (quota) => accountLabel(quota.account_id),
  minWidth: 180,
});

const ARIA_LABELS = { tableLabel: 'Quotas closest to their limits' };

// The quotas with the highest utilization (five by default), as a text alternative to the bar chart. `description` names the
// source ("in the latest run" by default) and `emptyText` the empty state; `accountLabel(accountId)` adds an Account column.
export default function ClosestQuotasTable({ quotas, detectOk, limit = ROWS, description = 'Highest utilization in the latest run.', emptyText = 'Nothing above the threshold in the latest run.', unavailableText = 'Quota data is not available for the latest run.', accountLabel }) {
  const items = useMemo(() => withRowKeys(closestToLimit(quotas, limit), quotaKey), [quotas, limit]);
  const columns = useMemo(() => (accountLabel ? [COLUMNS[0], accountColumn(accountLabel), ...COLUMNS.slice(1)] : COLUMNS), [accountLabel]);

  return (
    <Table
      variant="container"
      header={
        <Header variant="h2" description={description}>
          Closest to their limits
        </Header>
      }
      columnDefinitions={columns}
      items={items}
      trackBy="rowKey"
      ariaLabels={ARIA_LABELS}
      wrapLines
      empty={
        <Box textAlign="center" color="inherit">
          <Box variant="strong" display="block" color="inherit">
            No quotas to show
          </Box>
          <Box variant="p" color="inherit">
            {detectOk ? emptyText : unavailableText}
          </Box>
        </Box>
      }
    />
  );
}
