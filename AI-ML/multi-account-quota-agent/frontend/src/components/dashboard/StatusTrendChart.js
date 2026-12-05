// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useMemo } from 'react';
import LineChart from '@cloudscape-design/components/line-chart';
import { formatNumber, formatTime, plural } from '../../lib/format';
import { STATUS_GROUPS, getRunStats } from '../../lib/runData';
import { CHART_DISMISS_LABEL, CHART_LEGEND_LABEL, CHART_STATUS_TEXT, ChartMessage, NO_COLORS, NO_MATCH_MESSAGE } from '../shared/chartCommon';

const MAX_RUNS = 10;
const MIN_POINTS = 2;
const MIN_SPAN_MS = 2000;

const I18N = {
  filterLabel: 'Filter displayed data',
  filterPlaceholder: 'Filter data',
  filterSelectedAriaLabel: 'selected',
  legendAriaLabel: CHART_LEGEND_LABEL,
  detailPopoverDismissAriaLabel: CHART_DISMISS_LABEL,
  chartAriaRoleDescription: 'line chart',
  xAxisAriaRoleDescription: 'time axis',
  yAxisAriaRoleDescription: 'quota count axis',
};

const EMPTY = <ChartMessage heading="Not enough data" description="A trend needs at least two recent runs that returned quota data." />;
const EMPTY_SCANS = <ChartMessage heading="Not enough data" description="A trend needs at least two scans that returned quota data." />;

// A tick of a trend over days carries the date as well as the time.
const dateTick = (value) => new Date(value).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });

// The axis counts whole quotas, so blank out the fractional ticks Cloudscape may generate for small ranges.
const integerTick = (value) => (Number.isInteger(value) ? String(value) : '');

// runHistory is newest first. The chart reads oldest to newest, and skips runs whose Detect step returned no quotas.
function pointsFromRuns(runHistory) {
  return runHistory
    .slice(0, MAX_RUNS)
    .reverse()
    .map((run) => ({ stats: getRunStats(run) }))
    .filter(({ stats }) => stats.detectOk && stats.time !== null)
    .map(({ stats }) => ({ date: new Date(stats.time), counts: stats.counts }));
}

// points is [{ time, counts: { critical, warning, watch } }], oldest first, as the workload dashboard supplies them.
function pointsFromScans(points) {
  return points
    .filter((point) => point && Number.isFinite(new Date(point.time).getTime()) && point.counts)
    .map((point) => ({ date: new Date(point.time), counts: point.counts }));
}

function buildModel(points, statusColors) {
  const series = STATUS_GROUPS.map((group) => ({
    type: 'line',
    title: group.title,
    data: points.map((point) => ({ x: point.date, y: point.counts[group.countKey] })),
    color: statusColors[group.status],
    valueFormatter: formatNumber,
  }));

  const times = points.map((point) => point.date.getTime());
  const first = times.length ? Math.min(...times) : 0;
  const last = times.length ? Math.max(...times) : 0;
  // Keep the time axis from collapsing to a point when all runs share one timestamp.
  const pad = last - first < MIN_SPAN_MS ? MIN_SPAN_MS / 2 : 0;
  const max = points.reduce((highest, point) => Math.max(highest, ...STATUS_GROUPS.map((group) => point.counts[group.countKey])), 0);

  return {
    count: points.length,
    series: points.length >= MIN_POINTS ? series : [],
    xDomain: [new Date(first - pad), new Date(last + pad)],
    yDomain: [0, Math.max(1, max)],
  };
}

// Critical, Warning and Watch counts for the most recent runs, oldest to newest. A workload dashboard passes `points` instead
// of `runHistory`: the counts of its recent scans, which the server keeps, so the trend survives a reload.
export default function StatusTrendChart({ runHistory = [], points, statusColors = NO_COLORS }) {
  const scans = Array.isArray(points);
  const model = useMemo(() => buildModel(scans ? pointsFromScans(points) : pointsFromRuns(runHistory), statusColors), [scans, points, runHistory, statusColors]);
  const noun = scans ? 'scan' : 'run';

  return (
    <LineChart
      series={model.series}
      xScaleType="time"
      xDomain={model.xDomain}
      yDomain={model.yDomain}
      xTitle={scans ? 'Scan time' : 'Run time'}
      yTitle="Quotas"
      xTickFormatter={scans ? dateTick : formatTime}
      yTickFormatter={integerTick}
      hideFilter
      height={260}
      ariaLabel={`Quota counts by status over recent ${noun}s`}
      ariaDescription={`Line chart of Critical, Warning and Watch quota counts for the latest ${model.count} ${plural(model.count, noun)}, oldest to newest.`}
      i18nStrings={I18N}
      detailPopoverSize="small"
      statusType="finished"
      empty={scans ? EMPTY_SCANS : EMPTY}
      noMatch={NO_MATCH_MESSAGE}
      loadingText={CHART_STATUS_TEXT.loadingText}
      errorText={scans ? 'Scan history is not available.' : 'Run history is not available.'}
    />
  );
}
