// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Cause lookup: the CloudTrail principals behind recent API calls for each quota. It lists callers and does not classify a cause.
import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { STEP_DESCRIPTIONS, cleanText, compareBy, formatPct, lookupProblem, relatedCallCount } from '../../lib/format';
import ResultsTable from './ResultsTable';
import { topCallersText, withRowIds } from './pipelineHelpers';

function FindingCell({ diagnosis }) {
  const finding = cleanText(diagnosis.root_cause) || '-';
  const problem = lookupProblem(diagnosis);
  if (!problem) return finding;
  return (
    <SpaceBetween size="xxs">
      <span>{finding}</span>
      <StatusIndicator type="warning">{problem.summary}</StatusIndicator>
      {problem.detail && (
        <Box variant="small" color="text-body-secondary">
          {problem.detail}
        </Box>
      )}
    </SpaceBetween>
  );
}

// minWidth keeps a header from breaking inside a word when the table is tight.
const COLUMNS = [
  { id: 'service', header: 'Service', cell: (diagnosis) => diagnosis.service, sortingField: 'service', minWidth: 160 },
  { id: 'quota', header: 'Quota', cell: (diagnosis) => diagnosis.quota_name, sortingField: 'quota_name', isRowHeader: true, minWidth: 200 },
  { id: 'utilization', header: 'Utilization', cell: (diagnosis) => formatPct(diagnosis.utilization_pct), sortingField: 'utilization_pct', minWidth: 125 },
  { id: 'calls', header: 'Related calls', cell: (diagnosis) => relatedCallCount(diagnosis), sortingComparator: compareBy(relatedCallCount), minWidth: 130 },
  { id: 'callers', header: 'Top callers', cell: (diagnosis) => topCallersText(diagnosis.top_principals), minWidth: 170 },
  { id: 'finding', header: 'Finding', cell: (diagnosis) => <FindingCell diagnosis={diagnosis} />, minWidth: 260 },
];

const DESCRIPTION = `${STEP_DESCRIPTIONS.diagnose} It does not classify the cause.`;

/**
 * @param {object} diagnose The Diagnose step: { diagnoses }. Failed and skipped steps are handled by the caller.
 */
export default function DiagnoseTable({ diagnose }) {
  const rows = useMemo(() => withRowIds(diagnose && diagnose.diagnoses), [diagnose]);
  return (
    <ResultsTable
      title="Cause lookup (Diagnose)"
      description={DESCRIPTION}
      items={rows}
      columnDefinitions={COLUMNS}
      ariaLabel="Cause lookup"
      emptyTitle="No lookups"
      emptyBody="The Diagnose step returned no results for this run."
    />
  );
}
