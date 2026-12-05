// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import ExpandableSection from '@cloudscape-design/components/expandable-section';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import {
  PIPELINE_STEPS,
  STEP_DESCRIPTIONS,
  STEP_LABELS,
  actionSummary,
  formatNumber,
  getStepState,
  numberOrNull,
  plural,
  severityLabel,
  stepProblem,
} from '../../lib/format';
import { ActContent, DetectContent, DiagnoseContent, PredictContent, ReportContent } from './StepContent';

const CONTENT = {
  detect: DetectContent,
  predict: PredictContent,
  diagnose: DiagnoseContent,
  act: ActContent,
  report: ReportContent,
};

const count = (value) => numberOrNull(value) ?? 0;

// One line of result for the collapsed header, so each step can be read without expanding it.
function summarize(id, step) {
  switch (id) {
    case 'detect': {
      const found = numberOrNull(step.quotas_found) ?? (Array.isArray(step.quotas) ? step.quotas.length : 0);
      const scanned = numberOrNull(step.services_scanned);
      const base = `${formatNumber(found)} ${plural(found, 'quota')} found`;
      return scanned === null ? base : `${base} across ${formatNumber(scanned)} ${plural(scanned, 'service')}`;
    }
    case 'predict': {
      const forecasts = Array.isArray(step.predictions) ? step.predictions.length : 0;
      return `${formatNumber(forecasts)} ${plural(forecasts, 'forecast')}, ${formatNumber(count(step.urgent_count))} predicted to exhaust in under 14 days`;
    }
    case 'diagnose': {
      const lookups = Array.isArray(step.diagnoses) ? step.diagnoses.length : 0;
      return `${formatNumber(lookups)} ${plural(lookups, 'quota')} looked up in CloudTrail`;
    }
    case 'act':
      return actionSummary(step);
    case 'report':
      return `Severity ${severityLabel(step.severity)}`;
    default:
      return '';
  }
}

function StepSection({ run, id }) {
  const [expanded, setExpanded] = useState(false);
  const step = run.steps ? run.steps[id] : undefined;
  const state = getStepState(run, id, false);
  const complete = state.status === 'success';
  const failed = state.status === 'error';
  const Content = CONTENT[id];

  let description = state.note;
  if (complete) description = summarize(id, step);
  else if (failed) description = 'This step did not complete.';

  // Collapsed sections stay mounted in Cloudscape, so build the heavy content only once a section is opened.
  return (
    <ExpandableSection
      headerText={STEP_LABELS[id]}
      headerDescription={description}
      headerActions={<StatusIndicator type={state.status}>{state.label}</StatusIndicator>}
      expanded={expanded}
      onChange={({ detail }) => setExpanded(detail.expanded)}
    >
      {expanded && (
        <SpaceBetween size="s">
          <Box variant="small" color="text-body-secondary">
            {STEP_DESCRIPTIONS[id]}
          </Box>
          {failed && (
            <Alert type="error" header={`${STEP_LABELS[id]} failed`}>
              {stepProblem(step) || 'The step reported an error without details.'}
            </Alert>
          )}
          {!complete && !failed && (
            <Box color="text-body-secondary">{step ? `${state.note}.` : 'The response did not include this step.'}</Box>
          )}
          {complete && <Content step={step} />}
        </SpaceBetween>
      )}
    </ExpandableSection>
  );
}

// The five pipeline steps for one run, each collapsed to a one-line result and expandable to the full output.
export default function RunStepsTab({ run }) {
  return (
    <SpaceBetween size="xs">
      {PIPELINE_STEPS.map((id) => (
        <StepSection key={id} run={run} id={id} />
      ))}
    </SpaceBetween>
  );
}
