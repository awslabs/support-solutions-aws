// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { act } from 'react';
import { createRoot } from 'react-dom/client';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import PluginsPanel from '../PluginsPanel';
import { ApiError } from '../../../lib/api';
import * as endpoints from '../../../lib/endpoints';
import { normalizePlugins } from '../../../lib/plugins';

jest.mock('../../../lib/endpoints');

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

// The shape of GET /plugins: { plugins: [...] }.
const PLUGINS = normalizePlugins({
  plugins: [
    { id: 'bedrock_usage', version: '1.0.0', kind: 'usage_provider', enabled: true, healthy: true, error: '' },
    { id: 'slack_notifier', version: '1.0.0', kind: 'notifier', enabled: false, healthy: null, error: '' },
    { id: 'sns_notifier', version: '1.0.0', kind: 'notifier', enabled: true, healthy: false, error: 'No topic ARN is configured' },
    { id: 'module:my_pkg.my_mod:MyPlugin', version: '', kind: '', enabled: true },
  ],
});

let container;
let root;

async function render() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<PluginsPanel />);
  });
  return createWrapper(container);
}

beforeEach(() => {
  jest.resetAllMocks();
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe('PluginsPanel', () => {
  test('lists every plug-in with its kind, version and health, and shows a failing one with its reason', async () => {
    endpoints.fetchPlugins.mockResolvedValue(PLUGINS);
    const wrapper = await render();

    const rows = wrapper.findTable().findRows().map((row) => row.getElement().textContent);
    expect(rows).toHaveLength(4);
    expect(rows[0]).toContain('bedrock_usage');
    expect(rows[0]).toContain('Usage provider');
    expect(rows[0]).toContain('Healthy');
    expect(rows[1]).toContain('Disabled');
    expect(rows[2]).toContain('Error');
    expect(rows[2]).toContain('No topic ARN is configured');
    expect(rows[3]).toContain('Unknown');
    expect(container.textContent).toContain('(4)');
  });

  test('says so when no plug-in is configured', async () => {
    endpoints.fetchPlugins.mockResolvedValue([]);
    await render();
    expect(container.textContent).toContain('No plug-ins are configured.');
  });

  test('shows the failure with its reference and reloads on Retry', async () => {
    endpoints.fetchPlugins.mockRejectedValueOnce(new ApiError('The request failed with HTTP 500. Reference: plug-12345678.', 500, 'plug-12345678'));
    endpoints.fetchPlugins.mockResolvedValueOnce(PLUGINS);
    const wrapper = await render();

    expect(container.textContent).toContain('Plug-ins could not be loaded');
    expect(container.textContent).toContain('Reference: plug-12345678');
    const retry = wrapper.findAllButtons().find((button) => button.getElement().textContent.trim() === 'Retry');
    await act(async () => retry.click());

    expect(endpoints.fetchPlugins).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Plug-ins could not be loaded');
    expect(wrapper.findTable().findRows()).toHaveLength(4);
  });
});
