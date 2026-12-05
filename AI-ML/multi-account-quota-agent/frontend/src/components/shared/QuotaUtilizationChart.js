// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import BarChart from '@cloudscape-design/components/bar-chart';
import { formatNumber, formatPct } from '../../lib/format';
import { STATUS_GROUPS, closestToLimit, hasUtilization } from '../../lib/runData';
import { CHART_DISMISS_LABEL, CHART_LEGEND_LABEL, CHART_STATUS_TEXT, ChartMessage, NO_COLORS, NO_MATCH_MESSAGE } from './chartCommon';

export const MAX_BARS = 10;
// Reference lines only. The agent's own status bands start at 80 and 90 percent, so these are not labeled as its thresholds.
const REFERENCE_LINES = [80, 95];
// Extra axis range past the last tick, so the 100% tick label is not clipped at the edge of the plot.
const AXIS_HEADROOM = 10;
const KNOWN_STATUSES = new Set(STATUS_GROUPS.map((group) => group.status));

const I18N = {
  filterLabel: 'Filter displayed data',
  filterPlaceholder: 'Filter data',
  filterSelectedAriaLabel: 'selected',
  legendAriaLabel: CHART_LEGEND_LABEL,
  detailPopoverDismissAriaLabel: CHART_DISMISS_LABEL,
  chartAriaRoleDescription: 'bar chart',
  xAxisAriaRoleDescription: 'quota axis',
  yAxisAriaRoleDescription: 'utilization axis',
};

export const DEFAULT_EMPTY_TEXT = 'Nothing above the threshold in this run.';
export const DEFAULT_ERROR_TEXT = 'Quota data is not available for the latest run.';

// The quotas the chart draws: those closest to their limit that have a known status and a utilization figure.
// Callers use the length to describe the chart, so the count always matches the bars.
export const plottedQuotas = (quotas) =>
  closestToLimit(
    quotas.filter((quota) => KNOWN_STATUSES.has(quota.status) && hasUtilization(quota)),
    MAX_BARS
  );

// Category labels must be unique. Quota names normally are; add the service, then a counter, only when they are not.
function buildModel(quotas, statusColors) {
  const plotted = plottedQuotas(quotas);
  const used = new Set();
  const items = plotted.map((quota) => {
    const base = quota.quota_name || quota.quota_code || 'Unnamed quota';
    let label = base;
    if (used.has(label)) label = `${base} (${quota.service})`;
    for (let i = 2; used.has(label); i += 1) label = `${base} (${quota.service}) ${i}`;
    used.add(label);
    return { label, quota, value: Number(quota.utilization_pct) };
  });

  // One bar series per status. Each category has a value in exactly one of them, so stacked bars draw a single bar.
  const bars = STATUS_GROUPS.map((group) => ({
    type: 'bar',
    title: group.title,
    data: items.filter((item) => item.quota.status === group.status).map((item) => ({ x: item.label, y: item.value })),
    color: statusColors[group.status],
    valueFormatter: formatPct,
  }));
  const references = REFERENCE_LINES.map((value) => ({
    type: 'threshold',
    title: `${value} percent reference`,
    y: value,
    valueFormatter: formatPct,
  }));

  const max = items.reduce((highest, item) => Math.max(highest, item.value), 0);
  return {
    items,
    lookup: new Map(items.map((item) => [item.label, item])),
    categories: items.map((item) => item.label),
    series: items.length ? [...bars, ...references] : [],
    yDomain: [0, Math.max(100, Math.ceil(max / 10) * 10) + AXIS_HEADROOM],
    height: Math.min(440, Math.max(180, items.length * 36 + 24)),
  };
}

// Horizontal bars for the quotas closest to their limit, colored by status. Reference lines mark 80 and 95 percent of the limit.
// Used by the Dashboard, the Pipeline results and the workload dashboards, so all show the same quotas the same way. The wording of
// the empty and error states names a pipeline run by default; a page that shows something else (the last scan) passes its own.
export default function QuotaUtilizationChart({
  quotas,
  statusColors = NO_COLORS,
  statusType = 'finished',
  onRecover,
  emptyText = DEFAULT_EMPTY_TEXT,
  errorText = DEFAULT_ERROR_TEXT,
}) {
  const model = useMemo(() => buildModel(quotas, statusColors), [quotas, statusColors]);
  const highest = model.items[0];
  const description = highest
    ? `Horizontal bar chart of the ${model.items.length} quotas with the highest utilization. ${highest.label} is highest at ${formatPct(highest.value)}. Reference lines mark 80 and 95 percent.`
    : 'No quotas to plot.';

  return (
    <BarChart
      series={model.series}
      xScaleType="categorical"
      xDomain={model.categories}
      yDomain={model.yDomain}
      horizontalBars
      stackedBars
      hideFilter
      height={model.height}
      yTitle="Utilization (percent of limit)"
      yTickFormatter={(value) => `${value}%`}
      ariaLabel="Utilization of the quotas closest to their limit"
      ariaDescription={description}
      i18nStrings={I18N}
      detailPopoverSize="medium"
      detailPopoverSeriesContent={({ series, x, y }) => {
        const item = model.lookup.get(x);
        return {
          key: 'Utilization',
          value: formatPct(y),
          subItems: item
            ? [
                { key: 'Status', value: series.title },
                { key: 'Service', value: item.quota.service },
                { key: 'Usage', value: `${formatNumber(item.quota.current_usage)} of ${formatNumber(item.quota.limit)}` },
                { key: 'Adjustable', value: item.quota.adjustable ? 'Yes' : 'No' },
              ]
            : [],
        };
      }}
      statusType={statusType}
      empty={<ChartMessage heading="Nothing to plot" description={emptyText} />}
      noMatch={NO_MATCH_MESSAGE}
      loadingText={CHART_STATUS_TEXT.loadingText}
      errorText={errorText}
      recoveryText={onRecover ? CHART_STATUS_TEXT.recoveryText : undefined}
      onRecoveryClick={onRecover}
    />
  );
}
