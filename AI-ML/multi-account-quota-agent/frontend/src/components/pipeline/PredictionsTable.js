// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Exhaustion predictions: one row per forecast from the Predict step.
import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { STEP_DESCRIPTIONS, compareBy, compareText, confidenceLabel, daysSortValue, trendLabel } from '../../lib/format';
import { ExhaustionIndicator } from '../shared/StatusIndicators';
import ResultsTable from './ResultsTable';
import { forecastProblem, formatRSquared, sensitivityBand, withRowIds } from './pipelineHelpers';

function TrendCell({ prediction }) {
  const problem = forecastProblem(prediction);
  if (!problem) return trendLabel(prediction);
  return (
    <SpaceBetween size="xxxs">
      <span>{trendLabel(prediction)}</span>
      <Box variant="small" color="text-status-error">
        {problem}
      </Box>
    </SpaceBetween>
  );
}

// minWidth keeps a status label or a header from breaking inside a word when the table is tight.
const COLUMNS = [
  { id: 'service', header: 'Service', cell: (prediction) => prediction.service, sortingField: 'service', minWidth: 160 },
  { id: 'quota', header: 'Quota', cell: (prediction) => prediction.quota_name, sortingField: 'quota_name', isRowHeader: true, minWidth: 200 },
  {
    id: 'trend',
    header: 'Trend',
    cell: (prediction) => <TrendCell prediction={prediction} />,
    sortingComparator: compareText(trendLabel),
    minWidth: 150,
  },
  {
    id: 'days',
    header: 'Days to exhaustion',
    cell: (prediction) => <ExhaustionIndicator prediction={prediction} />,
    sortingComparator: compareBy(daysSortValue),
    minWidth: 165,
  },
  { id: 'band', header: 'Sensitivity band (p10 to p90)', cell: (prediction) => sensitivityBand(prediction), minWidth: 165 },
  {
    id: 'confidence',
    header: 'Confidence',
    cell: (prediction) => confidenceLabel(prediction.confidence),
    sortingComparator: compareText((prediction) => confidenceLabel(prediction.confidence)),
    minWidth: 130,
  },
  { id: 'r2', header: 'R-squared', cell: (prediction) => formatRSquared(prediction.r_squared), sortingField: 'r_squared', minWidth: 130 },
];
const DAYS_COLUMN = COLUMNS[3];

const FOOTNOTE = 'Forecast is a straight-line fit; p10/p90 is a sensitivity band, not a statistical interval.';

/**
 * @param {object} predict The Predict step: { predictions, urgent_count }. Failed and skipped steps are handled by the caller.
 */
export default function PredictionsTable({ predict }) {
  const rows = useMemo(() => withRowIds(predict && predict.predictions), [predict]);
  return (
    <ResultsTable
      title="Exhaustion predictions"
      description={STEP_DESCRIPTIONS.predict}
      items={rows}
      columnDefinitions={COLUMNS}
      ariaLabel="Exhaustion predictions"
      defaultSortColumn={DAYS_COLUMN}
      emptyTitle="No forecasts"
      emptyBody="The Predict step returned no forecasts for this run."
      footer={
        <Box variant="small" color="text-body-secondary">
          {FOOTNOTE}
        </Box>
      }
    />
  );
}
