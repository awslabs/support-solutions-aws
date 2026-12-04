// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The trend chart over recent scans: `points` replaces the run history, and the axis, labels and series follow.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import StatusTrendChart from '../StatusTrendChart';

// The chart measures its container, which jsdom does not lay out; what matters here is what it is given.
let lastProps;
jest.mock('@cloudscape-design/components/line-chart', () => ({
  __esModule: true,
  default: (props) => {
    lastProps = props;
    return null;
  },
}));

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;
const render = async (props) => act(async () => root.render(<StatusTrendChart statusColors={{ ERROR: 'red', WARN: 'orange', WATCH: 'blue' }} {...props} />));

beforeEach(() => {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const T0 = Date.parse('2026-10-12T08:00:00Z');
const T1 = Date.parse('2026-10-13T08:00:00Z');
const POINTS = [
  { time: T0, counts: { critical: 1, warning: 3, watch: 5 } },
  { time: T1, counts: { critical: 2, warning: 3, watch: 6 } },
];

describe('StatusTrendChart with points', () => {
  test('draws one series per status from the points, oldest to newest', async () => {
    await render({ points: POINTS });
    expect(lastProps.series.map((series) => series.title)).toEqual(['Critical', 'Warning', 'Watch']);
    expect(lastProps.series[0].data).toEqual([{ x: new Date(T0), y: 1 }, { x: new Date(T1), y: 2 }]);
    expect(lastProps.series[2].data.map((point) => point.y)).toEqual([5, 6]);
    expect(lastProps.series.map((series) => series.color)).toEqual(['red', 'orange', 'blue']);
    expect(lastProps.yDomain).toEqual([0, 6]);
    expect(lastProps.xDomain).toEqual([new Date(T0), new Date(T1)]);
  });

  test('says scans, not runs', async () => {
    await render({ points: POINTS });
    expect(lastProps.xTitle).toBe('Scan time');
    expect(lastProps.ariaLabel).toBe('Quota counts by status over recent scans');
    expect(lastProps.ariaDescription).toContain('latest 2 scans');
    expect(lastProps.errorText).toBe('Scan history is not available.');
    expect(lastProps.xTickFormatter(T0)).toMatch(/Oct|10/);
  });

  test('fewer than two points is the empty state, not a line', async () => {
    await render({ points: [POINTS[0]] });
    expect(lastProps.series).toEqual([]);
    await render({ points: [] });
    expect(lastProps.series).toEqual([]);
    expect(JSON.stringify(lastProps.empty)).toContain('at least two scans');
  });

  test('points that are not usable are left out', async () => {
    await render({ points: [{ time: 'nope', counts: { critical: 1 } }, null, { time: T0 }, ...POINTS] });
    expect(lastProps.series[0].data).toHaveLength(2);
  });

  test('two points at the same time keep an axis with width', async () => {
    await render({ points: [POINTS[0], { ...POINTS[0], counts: { critical: 3, warning: 0, watch: 0 } }] });
    const [from, to] = lastProps.xDomain;
    expect(to.getTime()).toBeGreaterThan(from.getTime());
  });
});

describe('StatusTrendChart with a run history, as before', () => {
  const run = (ts, critical) => ({ ts, steps: { detect: { quotas: Array.from({ length: critical }, () => ({ status: 'ERROR' })) } } });

  test('reads the runs, newest first, as oldest to newest', async () => {
    await render({ runHistory: [run(T1, 2), run(T0, 1)] });
    expect(lastProps.xTitle).toBe('Run time');
    expect(lastProps.ariaLabel).toBe('Quota counts by status over recent runs');
    expect(lastProps.series[0].data.map((point) => point.y)).toEqual([1, 2]);
    expect(JSON.stringify(lastProps.empty)).toContain('at least two recent runs');
  });

  test('without runs and without points there is nothing to draw', async () => {
    await render({});
    expect(lastProps.series).toEqual([]);
  });
});
