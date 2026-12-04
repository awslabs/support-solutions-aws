// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import Box from '@cloudscape-design/components/box';
import PieChart from '@cloudscape-design/components/pie-chart';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { formatNumber, formatPct, plural } from '../../lib/format';
import { STATUS_GROUPS } from '../../lib/runData';
import { CHART_DISMISS_LABEL, CHART_LEGEND_LABEL, CHART_STATUS_TEXT, ChartMessage, NO_COLORS, NO_MATCH_MESSAGE, noop } from '../shared/chartCommon';

const I18N = {
  detailsValue: 'Quotas',
  detailsPercentage: 'Share of total',
  filterLabel: 'Filter displayed data',
  filterPlaceholder: 'Filter data',
  filterSelectedAriaLabel: 'selected',
  legendAriaLabel: CHART_LEGEND_LABEL,
  detailPopoverDismissAriaLabel: CHART_DISMISS_LABEL,
  chartAriaRoleDescription: 'donut chart',
  segmentAriaRoleDescription: 'segment',
};

export const DEFAULT_EMPTY_TEXT = 'Nothing above the threshold in the latest run.';
export const DEFAULT_ERROR_TEXT = 'Quota data is not available for the latest run.';
export const DEFAULT_ARIA_LABEL = 'Quotas by status in the latest run';

const share = (value, sum) => (sum > 0 ? formatPct((value / sum) * 100) : '-');

// Donut of the Critical, Warning and Watch counts. Only statuses with a count above zero are drawn or listed in the legend.
// All three statuses stay in `data`, in a fixed order, so each keeps the color it has in the other charts. The wording names the
// latest pipeline run by default; the workload dashboard passes the wording of the last scan.
export default function StatusDistributionChart({
  counts,
  statusColors = NO_COLORS,
  statusType = 'finished',
  onRecover,
  emptyText = DEFAULT_EMPTY_TEXT,
  errorText = DEFAULT_ERROR_TEXT,
  ariaLabel = DEFAULT_ARIA_LABEL,
}) {
  const model = useMemo(() => {
    const data = STATUS_GROUPS.map((group) => ({
      title: group.title,
      value: counts[group.countKey] || 0,
      range: group.range,
      color: statusColors[group.status],
    }));
    return { data, visible: data.filter((segment) => segment.value > 0), total: data.reduce((sum, segment) => sum + segment.value, 0) };
  }, [counts, statusColors]);

  if (statusType === 'finished' && model.total === 0) {
    return (
      <Box textAlign="center" padding={{ vertical: 'xl' }}>
        <StatusIndicator type="info">{emptyText}</StatusIndicator>
      </Box>
    );
  }

  const summary = model.visible.map((segment) => `${segment.title} ${segment.value}`).join(', ');

  return (
    <PieChart
      variant="donut"
      size="medium"
      data={model.data}
      visibleSegments={model.visible}
      onFilterChange={noop}
      hideFilter
      innerMetricValue={formatNumber(model.total)}
      innerMetricDescription={plural(model.total, 'quota')}
      segmentDescription={(segment, sum) => `${formatNumber(segment.value)} ${plural(segment.value, 'quota')}, ${share(segment.value, sum)}`}
      detailPopoverContent={(segment, sum) => [
        { key: 'Quotas', value: formatNumber(segment.value) },
        { key: 'Share of total', value: share(segment.value, sum) },
        { key: 'Utilization', value: segment.range },
      ]}
      ariaLabel={ariaLabel}
      ariaDescription={`Donut chart of ${formatNumber(model.total)} quotas by status: ${summary}.`}
      i18nStrings={I18N}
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
