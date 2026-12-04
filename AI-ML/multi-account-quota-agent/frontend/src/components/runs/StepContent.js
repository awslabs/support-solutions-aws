// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Compact result tables for one step of a stored run. Labels, colors and thresholds come from lib/format,
// so a step reads the same here as it does on the Pipeline page.
import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import {
  actionDetails,
  actionLabel,
  cleanText,
  compareBy,
  compareText,
  confidenceLabel,
  daysSortValue,
  detectErrorText,
  eventTime,
  eventUser,
  formatDateTime,
  formatNumber,
  formatPct,
  formatTime,
  lookupProblem,
  numberOrNull,
  plural,
  quotaKey,
  quotaStatusLabel,
  quotaStatusRank,
  relatedCallCount,
  shortPrincipal,
  trendLabel,
} from '../../lib/format';
import { withRowKeys } from '../../lib/runData';
import { ActionIndicator, ExhaustionIndicator, QuotaStatusIndicator, SeverityIndicator } from '../shared/StatusIndicators';
import CollectionTable from './CollectionTable';
import PreWrapText from './PreWrapText';

// Column minWidth counts the cell padding and the sort arrow, so it is sized to the longest word plus about 50px
// to keep headers and status labels from breaking inside a word.

const text = (value) => (value === null || value === undefined || value === '' ? '-' : String(value));
const toNumber = (value) => numberOrNull(value) ?? -Infinity;

function Secondary({ children }) {
  return (
    <Box variant="small" display="block" color="text-body-secondary">
      {children}
    </Box>
  );
}

// Quota name with its service (and optionally more detail) underneath, so one column replaces two.
function QuotaCell({ name, detail }) {
  return (
    <div>
      {text(name)}
      {detail && <Secondary>{detail}</Secondary>}
    </div>
  );
}

// ---------------------------------------------------------------- Detect

const DETECT_COLUMNS = [
  {
    id: 'quota',
    header: 'Quota',
    cell: (q) => <QuotaCell name={q.quota_name} detail={text(q.service)} />,
    sortingComparator: compareText((q) => q.quota_name),
    isRowHeader: true,
    minWidth: 220,
  },
  {
    id: 'usage',
    header: 'Usage / limit',
    cell: (q) => `${formatNumber(q.current_usage)} / ${formatNumber(q.limit)}`,
    sortingComparator: compareBy((q) => toNumber(q.current_usage)),
    minWidth: 140,
  },
  {
    id: 'utilization',
    header: 'Utilization',
    cell: (q) => formatPct(q.utilization_pct),
    sortingComparator: compareBy((q) => toNumber(q.utilization_pct)),
    minWidth: 125,
  },
  {
    id: 'status',
    header: 'Status',
    cell: (q) => <QuotaStatusIndicator status={q.status} />,
    sortingComparator: compareBy((q) => quotaStatusRank(q.status)),
    minWidth: 130,
  },
];

export function DetectContent({ step }) {
  const quotas = useMemo(() => withRowKeys(Array.isArray(step.quotas) ? step.quotas : [], quotaKey), [step]);
  const problems = Array.isArray(step.errors) ? step.errors.map(detectErrorText).filter(Boolean) : [];
  return (
    <SpaceBetween size="s">
      <CollectionTable
        items={quotas}
        columnDefinitions={DETECT_COLUMNS}
        trackBy="rowKey"
        ariaLabel="Quotas returned by the Detect step"
        getSearchText={(q) => `${q.service} ${q.quota_name} ${q.quota_code} ${quotaStatusLabel(q.status)}`}
        filteringLabel="Find quotas"
        defaultSortColumnId="utilization"
        defaultSortDescending
        emptyText="No quotas were at or above the threshold."
      />
      {problems.length > 0 && (
        <Box color="text-status-warning">{`Detect reported ${problems.length} ${plural(problems.length, 'problem')}: ${problems.join('; ')}`}</Box>
      )}
    </SpaceBetween>
  );
}

// ---------------------------------------------------------------- Predict

function growthText(prediction) {
  const growth = numberOrNull(prediction.growth_rate_per_day);
  if (growth === null || growth === 0) return '';
  return `${growth > 0 ? '+' : ''}${formatNumber(Math.round(growth * 100) / 100)} per day`;
}

const PREDICT_COLUMNS = [
  {
    id: 'quota',
    header: 'Quota',
    cell: (p) => <QuotaCell name={p.quota_name} detail={`${text(p.service)}, ${formatPct(p.utilization_pct)}`} />,
    sortingComparator: compareText((p) => p.quota_name),
    isRowHeader: true,
    minWidth: 220,
  },
  {
    id: 'trend',
    header: 'Trend',
    cell: (p) => (
      <div>
        {trendLabel(p)}
        {growthText(p) && <Secondary>{growthText(p)}</Secondary>}
      </div>
    ),
    sortingComparator: compareText(trendLabel),
    minWidth: 150,
  },
  {
    id: 'days',
    header: 'Days to exhaustion',
    cell: (p) => <ExhaustionIndicator prediction={p} />,
    sortingComparator: compareBy(daysSortValue),
    minWidth: 170,
  },
  { id: 'confidence', header: 'Confidence', cell: (p) => confidenceLabel(p.confidence), sortingComparator: compareText((p) => confidenceLabel(p.confidence)), minWidth: 130 },
];

export function PredictContent({ step }) {
  const predictions = useMemo(() => withRowKeys(Array.isArray(step.predictions) ? step.predictions : [], quotaKey), [step]);
  return (
    <CollectionTable
      items={predictions}
      columnDefinitions={PREDICT_COLUMNS}
      trackBy="rowKey"
      ariaLabel="Forecasts returned by the Predict step"
      getSearchText={(p) => `${p.service} ${p.quota_name} ${p.quota_code} ${trendLabel(p)}`}
      filteringLabel="Find forecasts"
      defaultSortColumnId="days"
      emptyText="The Predict step returned no forecasts."
    />
  );
}

// ---------------------------------------------------------------- Diagnose

const MAX_LISTED = 3;

function eventText(event) {
  const user = eventUser(event);
  const time = eventTime(event);
  return `${text(event.event_name)}${user ? ` by ${shortPrincipal(user)}` : ''}${time ? `, ${formatTime(time)}` : ''}`;
}

function FindingCell({ diagnosis }) {
  const events = (Array.isArray(diagnosis.related_events) ? diagnosis.related_events : []).slice(0, MAX_LISTED);
  const more = relatedCallCount(diagnosis) - events.length;
  const problem = lookupProblem(diagnosis);
  return (
    <SpaceBetween size="xxs">
      <div>{cleanText(diagnosis.root_cause) || '-'}</div>
      {problem && <StatusIndicator type="warning">{problem.summary}</StatusIndicator>}
      {problem && problem.detail && <Secondary>{problem.detail}</Secondary>}
      {events.map((event, index) => (
        <Secondary key={`${event.event_name}-${eventTime(event)}-${index}`}>{eventText(event)}</Secondary>
      ))}
      {more > 0 && <Secondary>{`+${more} more ${plural(more, 'call')}`}</Secondary>}
    </SpaceBetween>
  );
}

function TopCallers({ diagnosis }) {
  const principals = Array.isArray(diagnosis.top_principals) ? diagnosis.top_principals : [];
  if (!principals.length) return <Secondary>None</Secondary>;
  // The full value stays in the tooltip.
  return (
    <SpaceBetween size="xxs">
      {principals.slice(0, MAX_LISTED).map((item, index) => (
        <Box key={`${item.principal}-${index}`} variant="small" nativeAttributes={{ title: String(item.principal || '') }}>
          {`${shortPrincipal(item.principal)} (${formatNumber(item.count)})`}
        </Box>
      ))}
      {principals.length > MAX_LISTED && <Secondary>{`+${principals.length - MAX_LISTED} more`}</Secondary>}
    </SpaceBetween>
  );
}

const DIAGNOSE_COLUMNS = [
  {
    id: 'quota',
    header: 'Quota',
    cell: (d) => <QuotaCell name={d.quota_name} detail={`${text(d.service)}, ${formatPct(d.utilization_pct)}`} />,
    sortingComparator: compareText((d) => d.quota_name),
    isRowHeader: true,
    verticalAlign: 'top',
    minWidth: 180,
  },
  { id: 'finding', header: 'Recent API calls', cell: (d) => <FindingCell diagnosis={d} />, verticalAlign: 'top', minWidth: 230 },
  { id: 'callers', header: 'Top callers', cell: (d) => <TopCallers diagnosis={d} />, verticalAlign: 'top', minWidth: 190 },
];

export function DiagnoseContent({ step }) {
  const diagnoses = useMemo(
    () => withRowKeys(Array.isArray(step.diagnoses) ? step.diagnoses : [], (d) => `${d.service}:${d.quota_name}`),
    [step]
  );
  return (
    <CollectionTable
      items={diagnoses}
      columnDefinitions={DIAGNOSE_COLUMNS}
      trackBy="rowKey"
      ariaLabel="CloudTrail lookups returned by the Diagnose step"
      getSearchText={(d) => `${d.service} ${d.quota_name} ${d.root_cause}`}
      filteringLabel="Find lookups"
      defaultSortColumnId="quota"
      emptyText="The Diagnose step returned no lookups."
      cellVerticalAlign="top"
    />
  );
}

// ---------------------------------------------------------------- Act

const ACT_COLUMNS = [
  {
    id: 'quota',
    header: 'Quota',
    cell: (a) => <QuotaCell name={a.quota_name} detail={text(a.service)} />,
    sortingComparator: compareText((a) => a.quota_name),
    isRowHeader: true,
    minWidth: 200,
  },
  {
    id: 'action',
    header: 'Action',
    cell: (a) => <ActionIndicator action={a.action} />,
    sortingComparator: compareText((a) => actionLabel(a.action)),
    minWidth: 220,
  },
  { id: 'details', header: 'Details', cell: actionDetails, minWidth: 200 },
];

export function ActContent({ step }) {
  const actions = useMemo(
    () => withRowKeys(Array.isArray(step.actions) ? step.actions : [], (a) => `${a.service}:${a.quota_code || a.quota_name}:${a.action}`),
    [step]
  );
  return (
    <CollectionTable
      items={actions}
      columnDefinitions={ACT_COLUMNS}
      trackBy="rowKey"
      ariaLabel="Actions returned by the Act step"
      getSearchText={(a) => `${a.service} ${a.quota_name} ${actionLabel(a.action)}`}
      filteringLabel="Find actions"
      defaultSortColumnId="quota"
      emptyText="The Act step produced no recommendations or requests."
    />
  );
}

// ---------------------------------------------------------------- Report

export function ReportContent({ step }) {
  const summary = cleanText(step.summary);
  return (
    <SpaceBetween size="s">
      <ColumnLayout columns={2} variant="text-grid">
        <div>
          <Box variant="awsui-key-label">Severity</Box>
          <SeverityIndicator severity={step.severity} />
        </div>
        <div>
          <Box variant="awsui-key-label">Critical quotas</Box>
          <Box>{formatNumber(step.error_count)}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">Warning quotas</Box>
          <Box>{formatNumber(step.warn_count)}</Box>
        </div>
        <div>
          <Box variant="awsui-key-label">Urgent exhaustions</Box>
          <Box>{formatNumber(step.urgent_exhaustions)}</Box>
        </div>
      </ColumnLayout>
      {Boolean(summary) && <PreWrapText>{summary}</PreWrapText>}
      <Secondary>{`Generated ${formatDateTime(step.generated_at)}`}</Secondary>
    </SpaceBetween>
  );
}
