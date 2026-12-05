// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Result sections for one pipeline run. Each section is shown only when its step produced data;
// a failed step shows its error in place of the section, and a skipped or missing step is covered by the steps overview.
import Alert from '@cloudscape-design/components/alert';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { spansSeveralAccounts } from '../../lib/accounts';
import { isCorrelationId } from '../../lib/audit';
import { stepFailed, stepProblem } from '../../lib/format';
import AuditTrailButton from '../audit/AuditTrailButton';
import AccountSummaryTable from '../shared/AccountSummaryTable';
import ActionsTable from './ActionsTable';
import DetectedQuotas from './DetectedQuotas';
import DetectErrors from './DetectErrors';
import DiagnoseTable from './DiagnoseTable';
import PredictionsTable from './PredictionsTable';
import ReportSummary from './ReportSummary';

function StepFailure({ title, step }) {
  const problem = stepProblem(step);
  return (
    <Alert type="error" header={`${title} did not complete`} statusIconAriaLabel="Error">
      {problem || 'The step reported an error without details.'}
    </Alert>
  );
}

// Returns nothing for a missing or skipped step, the error for a failed one, otherwise the rendered section.
function section(step, title, render) {
  if (!step || step.skipped) return null;
  if (stepFailed(step)) return <StepFailure title={title} step={step} />;
  return render(step);
}

/**
 * @param {object} result The /pipeline response (complete, or partial after a timeout).
 * @param {object[]} [accounts] The account registry, for aliases.
 */
export default function PipelineResults({ result, accounts = [] }) {
  const steps = (result && result.steps) || {};
  const { detect, predict, diagnose, act, report } = steps;
  const config = (result && result.config) || {};
  const status = result ? result.status : undefined;
  const quotas = detect && !stepFailed(detect) && Array.isArray(detect.quotas) ? detect.quotas : [];
  // The run is recorded under the trace ID of the request that started it, also when it stopped early.
  const correlationId = result && typeof result.correlation_id === 'string' ? result.correlation_id : '';

  return (
    <SpaceBetween size="l">
      {isCorrelationId(correlationId) && (
        <Header variant="h2" actions={<AuditTrailButton correlationId={correlationId} variant="normal" />}>
          Results
        </Header>
      )}
      {!report && (
        <Alert
          type="warning"
          header={status === 'timeout' ? 'The pipeline stopped early' : 'The pipeline did not finish'}
          statusIconAriaLabel="Warning"
        >
          Results below cover only the steps that ran. Try fewer services.
        </Alert>
      )}
      {section(report, 'Report', () => <ReportSummary result={result} />)}
      {detect && !stepFailed(detect) && <DetectErrors errors={detect.errors} />}
      {spansSeveralAccounts(quotas, accounts) && (
        <AccountSummaryTable quotas={quotas} accounts={accounts} description="The detected quotas grouped by account." />
      )}
      {section(detect, 'Detect', (step) => <DetectedQuotas detect={step} threshold={config.threshold_pct} accounts={accounts} />)}
      {section(predict, 'Predict', (step) => <PredictionsTable predict={step} />)}
      {section(diagnose, 'Diagnose', (step) => <DiagnoseTable diagnose={step} />)}
      {section(act, 'Act', (step) => <ActionsTable act={step} />)}
    </SpaceBetween>
  );
}
