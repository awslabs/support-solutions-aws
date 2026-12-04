// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Report step: an alert whose type follows the severity, with the report summary and the key facts of the run.
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import KeyValuePairs from '@cloudscape-design/components/key-value-pairs';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { cleanText, formatDateTime, formatNumber, formatPct, severityLabel } from '../../lib/format';
import { alertTypeFor, scannedServicesText } from './pipelineHelpers';

const ICON_LABEL = { success: 'Success', warning: 'Warning', error: 'Error', info: 'Information' };

/**
 * @param {object} result The /pipeline response. The caller only renders this when steps.report exists and did not fail.
 */
export default function ReportSummary({ result }) {
  const { report, detect } = result.steps;
  const config = result.config || {};
  const type = alertTypeFor(report.severity);
  // The summary is multi-line text. One Box per line keeps the line breaks and still wraps long lines.
  const lines = cleanText(report.summary)
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);
  const quotasFound = detect ? (detect.quotas_found !== undefined ? detect.quotas_found : (detect.quotas || []).length) : undefined;
  const pipelineId = result.pipeline_id ? String(result.pipeline_id) : '';

  const facts = [
    {
      label: 'Pipeline ID',
      value: pipelineId ? (
        <CopyToClipboard
          variant="inline"
          textToCopy={pipelineId}
          textToDisplay={pipelineId}
          copyButtonAriaLabel="Copy pipeline ID"
          copySuccessText="Pipeline ID copied"
          copyErrorText="Pipeline ID failed to copy"
        />
      ) : (
        '-'
      ),
    },
    { label: 'Generated', value: formatDateTime(report.generated_at || result.completed_at) },
    { label: 'Threshold', value: formatPct(config.threshold_pct) },
    { label: 'Services scanned', value: scannedServicesText(detect, config) },
    { label: 'Quotas found', value: formatNumber(quotasFound) },
    { label: 'Exhausting within 14 days', value: formatNumber(report.urgent_exhaustions) },
  ];

  return (
    <Alert type={type} header={`Severity: ${severityLabel(report.severity)}`} statusIconAriaLabel={ICON_LABEL[type]}>
      <SpaceBetween size="m">
        {lines.length > 0 && (
          <SpaceBetween size="xxs">
            {lines.map((line, index) => (
              <Box key={index}>{line}</Box>
            ))}
          </SpaceBetween>
        )}
        <KeyValuePairs columns={3} minColumnWidth={180} ariaLabel="Run facts" items={facts} />
      </SpaceBetween>
    </Alert>
  );
}
