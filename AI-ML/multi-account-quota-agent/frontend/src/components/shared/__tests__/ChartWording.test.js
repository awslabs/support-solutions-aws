// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The empty and error wording of the two charts that the pipeline pages and the workload dashboards share: a pipeline run by
// default, the words of the page when it shows something else (the last scan of a workload).
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import QuotaUtilizationChart, { DEFAULT_EMPTY_TEXT, DEFAULT_ERROR_TEXT } from '../QuotaUtilizationChart';
import StatusDistributionChart, { DEFAULT_ARIA_LABEL, DEFAULT_EMPTY_TEXT as DONUT_EMPTY } from '../../dashboard/StatusDistributionChart';

global.IS_REACT_ACT_ENVIRONMENT = true;

let container;
let root;

beforeAll(() => {
  global.ResizeObserver = global.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };
});
beforeEach(() => {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

const render = async (element) => act(async () => root.render(element));
const ZERO = { critical: 0, warning: 0, watch: 0 };

describe('the status donut', () => {
  test('says "latest run" by default', async () => {
    await render(<StatusDistributionChart counts={ZERO} />);
    expect(container.textContent).toContain(DONUT_EMPTY);
    expect(DONUT_EMPTY).toBe('Nothing above the threshold in the latest run.');
    expect(DEFAULT_ARIA_LABEL).toBe('Quotas by status in the latest run');
  });

  test('says what the page passes, and never "run", when nothing is at the watch level in the last scan', async () => {
    await render(<StatusDistributionChart counts={ZERO} emptyText="Nothing at or above the watch level in the last scan." />);
    expect(container.textContent).toContain('Nothing at or above the watch level in the last scan.');
    expect(container.textContent).not.toMatch(/\brun\b/);
  });

  test('names the last scan in the label that a screen reader announces', async () => {
    await render(<StatusDistributionChart counts={{ critical: 1, warning: 0, watch: 0 }} ariaLabel="Quotas by status in the last scan" />);
    expect(container.querySelector('[aria-label="Quotas by status in the last scan"]')).not.toBeNull();
    expect(container.querySelector('[aria-label="Quotas by status in the latest run"]')).toBeNull();
  });
});

describe('the utilization bars', () => {
  test('say "this run" by default and the words of the page when they are given', async () => {
    expect(DEFAULT_EMPTY_TEXT).toBe('Nothing above the threshold in this run.');
    expect(DEFAULT_ERROR_TEXT).toBe('Quota data is not available for the latest run.');
    await render(<QuotaUtilizationChart quotas={[]} />);
    expect(container.textContent).toContain(DEFAULT_EMPTY_TEXT);

    await render(<QuotaUtilizationChart quotas={[]} emptyText="Nothing at or above the watch level in the last scan." />);
    expect(container.textContent).toContain('Nothing at or above the watch level in the last scan.');
    expect(container.textContent).not.toContain('this run');
  });

  test('the error text of the page replaces the one about the latest run', async () => {
    await render(<QuotaUtilizationChart quotas={[]} statusType="error" errorText="Quota data is not available for the last scan." />);
    expect(container.textContent).toContain('Quota data is not available for the last scan.');
    expect(container.textContent).not.toContain('latest run');
  });
});
