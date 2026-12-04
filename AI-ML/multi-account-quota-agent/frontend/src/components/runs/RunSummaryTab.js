// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import CopyToClipboard from '@cloudscape-design/components/copy-to-clipboard';
import KeyValuePairs from '@cloudscape-design/components/key-value-pairs';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import {
  cleanText,
  formatDateTime,
  formatNumber,
  formatPct,
  humanize,
  numberOrNull,
  stepFailed,
} from '../../lib/format';
import { formatDuration, getRunStats } from '../../lib/runData';
import { SeverityIndicator } from '../shared/StatusIndicators';
import PreWrapText from './PreWrapText';

const RUN_STATUS_TYPES = { complete: 'success', running: 'in-progress', in_progress: 'in-progress', timeout: 'warning', failed: 'error', error: 'error' };

const runStatusType = (status) => RUN_STATUS_TYPES[String(status || '').toLowerCase()] || 'info';

const display = (value) => (value === null || value === undefined || value === '' ? '-' : value);

// Identity, settings and result counts for one run, followed by the Report step summary.
export default function RunSummaryTab({ run }) {
  const stats = useMemo(() => getRunStats(run), [run]);
  const config = run.config || {};
  const steps = run.steps || {};
  const act = steps.act && !stepFailed(steps.act) ? steps.act : null;
  const report = stats.reportOk ? steps.report : null;
  const services = Array.isArray(config.services) && config.services.length ? config.services.join(', ') : '-';
  const threshold = numberOrNull(config.threshold_pct);
  const counts = stats.detectOk ? stats.counts : {};
  const summary = report ? cleanText(report.summary) : '';

  const items = [
    {
      type: 'group',
      title: 'Run',
      items: [
        {
          label: 'Pipeline ID',
          value: run.pipeline_id ? (
            <CopyToClipboard
              variant="inline"
              wrapText={false}
              textToCopy={String(run.pipeline_id)}
              copyButtonAriaLabel="Copy pipeline ID"
              copySuccessText="Pipeline ID copied"
              copyErrorText="Pipeline ID could not be copied"
            />
          ) : (
            '-'
          ),
        },
        {
          label: 'Trace ID',
          value: run.correlation_id ? (
            <CopyToClipboard
              variant="inline"
              wrapText={false}
              textToCopy={String(run.correlation_id)}
              copyButtonAriaLabel="Copy trace ID"
              copySuccessText="Trace ID copied"
              copyErrorText="Trace ID could not be copied"
            />
          ) : (
            '-'
          ),
        },
        { label: 'Status', value: <StatusIndicator type={runStatusType(run.status)}>{run.status ? humanize(run.status) : 'Unknown'}</StatusIndicator> },
        { label: 'Severity', value: <SeverityIndicator severity={stats.severity} /> },
        { label: 'Started', value: formatDateTime(run.started_at) },
        { label: 'Completed', value: formatDateTime(run.completed_at) },
        { label: 'Duration', value: formatDuration(run.started_at, run.completed_at) },
      ],
    },
    {
      type: 'group',
      title: 'Settings',
      items: [
        { label: 'Threshold', value: threshold === null ? '-' : formatPct(threshold) },
        { label: 'Services', value: services },
        { label: 'Region', value: display(stats.region) },
        { label: 'Automatic increases', value: config.auto_increase === false ? 'Off' : config.auto_increase === true ? 'On' : '-' },
      ],
    },
    {
      type: 'group',
      title: 'Results',
      items: [
        { label: 'Quotas found', value: formatNumber(stats.found) },
        { label: 'Critical quotas', value: formatNumber(counts.critical) },
        { label: 'Warning quotas', value: formatNumber(counts.warning) },
        { label: 'Watch quotas', value: formatNumber(counts.watch) },
        { label: 'Urgent exhaustions', value: formatNumber(stats.urgent) },
        { label: 'Services scanned', value: formatNumber(stats.scanned) },
        { label: 'Increases recommended', value: act ? formatNumber(act.actions_recommended) : '-' },
      ],
    },
  ];

  return (
    <SpaceBetween size="l">
      <KeyValuePairs columns={3} items={items} />
      <SpaceBetween size="xxs">
        <Box variant="awsui-key-label">Report summary</Box>
        {summary ? (
          <PreWrapText>{summary}</PreWrapText>
        ) : (
          <Box color="text-body-secondary">The Report step did not return a summary.</Box>
        )}
      </SpaceBetween>
    </SpaceBetween>
  );
}
