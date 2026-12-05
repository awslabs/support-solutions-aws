// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Recommended actions from the Act step. Runs started from the Pipeline page send auto_increase=false, so this list only recommends.
import { useMemo } from 'react';
import { STEP_DESCRIPTIONS, actionDetails, actionLabel, actionSummary, compareText } from '../../lib/format';
import { ActionIndicator } from '../shared/StatusIndicators';
import ResultsTable from './ResultsTable';
import { withRowIds } from './pipelineHelpers';

// minWidth keeps a status label or a header from breaking inside a word when the table is tight.
const COLUMNS = [
  { id: 'service', header: 'Service', cell: (item) => item.service, sortingField: 'service', minWidth: 160 },
  { id: 'quota', header: 'Quota', cell: (item) => item.quota_name, sortingField: 'quota_name', isRowHeader: true, minWidth: 220 },
  {
    id: 'action',
    header: 'Action',
    cell: (item) => <ActionIndicator action={item.action} />,
    sortingComparator: compareText((item) => actionLabel(item.action)),
    minWidth: 220,
  },
  { id: 'details', header: 'Details', cell: (item) => actionDetails(item), minWidth: 220 },
];

const FILTER_FIELDS = ['service', 'quota_name', 'actionText'];
const FILTER_THRESHOLD = 10;

/**
 * @param {object} act The Act step: { actions, actions_recommended, ... }. Failed and skipped steps are handled by the caller.
 */
export default function ActionsTable({ act }) {
  const rows = useMemo(
    () => withRowIds((act && Array.isArray(act.actions) ? act.actions : []).map((item) => ({ ...item, actionText: actionLabel(item && item.action) }))),
    [act]
  );
  return (
    <ResultsTable
      title="Recommended actions"
      description={`${STEP_DESCRIPTIONS.act} ${actionSummary(act)}.`}
      items={rows}
      columnDefinitions={COLUMNS}
      ariaLabel="Recommended actions"
      filterFields={rows.length > FILTER_THRESHOLD ? FILTER_FIELDS : undefined}
      filterLabel="Filter recommended actions"
      filterPlaceholder="Find actions"
      emptyTitle="No recommended actions"
      emptyBody="No detected quota is at 80 percent or more."
    />
  );
}
