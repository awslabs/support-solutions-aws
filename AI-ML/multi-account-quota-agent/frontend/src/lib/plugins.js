// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Plug-in status (GET /plugins).
import { asText } from './format';

// One row per plug-in: { id, version, kind, enabled, healthy, error }. healthy is null when the API did not report it.
export function normalizePlugins(data) {
  const raw = Array.isArray(data) ? data : data && Array.isArray(data.plugins) ? data.plugins : [];
  return raw
    .filter((entry) => entry && typeof entry === 'object' && asText(entry.id))
    .map((entry) => ({
      id: entry.id,
      version: asText(entry.version),
      kind: asText(entry.kind),
      enabled: entry.enabled !== false,
      healthy: typeof entry.healthy === 'boolean' ? entry.healthy : null,
      error: asText(entry.error),
    }));
}

// A StatusIndicator type and label. A disabled plug-in is neither healthy nor failing.
export function pluginState(plugin) {
  if (!plugin.enabled) return { type: 'stopped', label: 'Disabled' };
  if (plugin.healthy === false || plugin.error) return { type: 'error', label: 'Error' };
  if (plugin.healthy === true) return { type: 'success', label: 'Healthy' };
  return { type: 'pending', label: 'Unknown' };
}
