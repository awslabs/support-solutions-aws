// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Overview of the five pipeline steps. Status comes from the response only; nothing here fakes per-step progress.
import Box from '@cloudscape-design/components/box';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Steps from '@cloudscape-design/components/steps';
import { PIPELINE_STEPS, STEP_DESCRIPTIONS, STEP_LABELS, getStepState } from '../../lib/format';
import useIsWide from '../shared/useIsWide';

// Five equal columns need room for the descriptions. Below this width the steps stack vertically instead.
const HORIZONTAL_MIN_WIDTH = 820;

function StepDetails({ description, state }) {
  return (
    <SpaceBetween size="xxs">
      <Box variant="small" color="text-body-secondary">
        {description}
      </Box>
      {state.note && (
        <Box variant="small" color={state.noteColor}>
          {state.note}
        </Box>
      )}
    </SpaceBetween>
  );
}

/**
 * @param {object|null} result The latest /pipeline response, or null before the first run.
 * @param {boolean} running A run is in flight: every step shows as pending until the response arrives.
 */
export default function PipelineSteps({ result, running }) {
  const [ref, wide] = useIsWide(HORIZONTAL_MIN_WIDTH);
  const steps = PIPELINE_STEPS.map((key) => {
    const state = getStepState(result, key, running);
    return {
      status: state.status,
      statusIconAriaLabel: state.label,
      header: STEP_LABELS[key],
      details: <StepDetails description={STEP_DESCRIPTIONS[key]} state={state} />,
    };
  });

  return (
    <Container header={<Header variant="h2" description="The pipeline runs five steps in order and makes no model call.">Pipeline steps</Header>}>
      <SpaceBetween size="l">
        {running && <StatusIndicator type="loading">Running the pipeline. Steps report when the run completes.</StatusIndicator>}
        <div ref={ref}>
          <Steps ariaLabel="Pipeline steps" orientation={wide ? 'horizontal' : 'vertical'} steps={steps} />
        </div>
      </SpaceBetween>
    </Container>
  );
}
