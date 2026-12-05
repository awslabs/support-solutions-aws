// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { FALLBACK_CATALOG, defaultServiceCodes, normalizeCatalog, presetCodes, serviceOptionGroups } from '../catalog';
import { normalizePlugins, pluginState } from '../plugins';
import { mergeRuns, normalizeRunDetail, normalizeRunList } from '../runs';

describe('catalog', () => {
  const data = {
    services: [
      { code: 'ec2', name: 'Amazon EC2', category: 'Compute', default: true },
      { code: 'lambda', name: 'AWS Lambda', category: 'Compute', default: false },
      { code: 'dynamodb', name: 'Amazon DynamoDB', category: 'Database', default: true },
      { code: 'ec2', name: 'duplicate' },
      { code: 'bad code!', name: 'invalid' },
      { name: 'no code' },
    ],
  };

  test('keeps valid, unique services and preselects the defaults', () => {
    const catalog = normalizeCatalog(data);
    expect(catalog.fromApi).toBe(true);
    expect(catalog.services.map((service) => service.code)).toEqual(['ec2', 'lambda', 'dynamodb']);
    expect(defaultServiceCodes(catalog)).toEqual(['ec2', 'dynamodb']);
  });

  test('is null when nothing usable arrived, so the caller falls back', () => {
    expect(normalizeCatalog({ services: [] })).toBeNull();
    expect(normalizeCatalog(null)).toBeNull();
    expect(normalizeCatalog([{ code: 'sqs' }]).services[0]).toMatchObject({ name: 'sqs', category: 'Other', isDefault: false });
  });

  test('groups options by category with the code as label and the name as description', () => {
    const groups = serviceOptionGroups(normalizeCatalog(data), ['zzz-custom']);
    expect(groups.map((group) => group.label)).toEqual(['Compute', 'Database', 'Other']);
    expect(groups[0].options[0]).toMatchObject({ value: 'ec2', label: 'ec2', description: 'Amazon EC2' });
    expect(groups[2].options[0].value).toBe('zzz-custom');
  });

  test('the fallback offers the original services and the preset only names services the catalog has', () => {
    expect(defaultServiceCodes(FALLBACK_CATALOG)).toEqual(['lambda', 'elasticloadbalancing', 'dynamodb']);
    expect(presetCodes(normalizeCatalog(data), ['lambda', 'elasticloadbalancing', 'dynamodb'])).toEqual(['lambda', 'dynamodb']);
  });
});

describe('plugins', () => {
  test('normalizes the list and reports health', () => {
    const plugins = normalizePlugins({
      plugins: [
        { id: 'bedrock_usage', version: '1.0', kind: 'usage_provider', enabled: true, healthy: true },
        { id: 'slack_notifier', kind: 'notifier', enabled: false },
        { id: 'module:x:Y', kind: 'tool', healthy: false, error: 'ImportError: no module named x' },
        { version: 'no id' },
      ],
    });
    expect(plugins.map((plugin) => plugin.id)).toEqual(['bedrock_usage', 'slack_notifier', 'module:x:Y']);
    expect(pluginState(plugins[0])).toEqual({ type: 'success', label: 'Healthy' });
    expect(pluginState(plugins[1])).toEqual({ type: 'stopped', label: 'Disabled' });
    expect(pluginState(plugins[2])).toEqual({ type: 'error', label: 'Error' });
    expect(pluginState({ enabled: true, healthy: null, error: '' })).toEqual({ type: 'pending', label: 'Unknown' });
    expect(normalizePlugins(undefined)).toEqual([]);
  });
});

describe('runs', () => {
  test('normalizeRunList reads the flat summaries of GET /pipeline/runs, with the status the server reports', () => {
    const runs = normalizeRunList({
      runs: [
        {
          pipeline_id: 'p-flat-1', correlation_id: 'c-flat-1', status: 'interrupted', severity: 'WARNING', services: ['ec2', 'lambda'], quotas_found: 12,
          accounts: ['self', '222222222222'], regions: ['us-east-1'], started_at: '2026-10-09T10:00:00Z', completed_at: null, ts: '2026-10-09T10:00:00Z',
        },
        { pipeline_id: 'p-flat-2', correlation_id: 'c-flat-2', status: 'complete', severity: 'HEALTHY', services: [], quotas_found: 0, accounts: [], regions: [],
          started_at: '2026-10-09T09:00:00Z', completed_at: '2026-10-09T09:00:20Z', ts: '2026-10-09T09:00:20Z' },
        { pipeline_id: 'p-flat-3', correlation_id: 'c-flat-3', status: 'failed', started_at: '2026-10-08T09:00:00Z', ts: '2026-10-08T09:00:00Z' },
      ],
    });
    expect(runs.map((run) => [run.pipeline_id, run.status])).toEqual([
      ['p-flat-1', 'interrupted'],
      ['p-flat-2', 'complete'],
      ['p-flat-3', 'failed'],
    ]);
    expect(runs[0]).toMatchObject({
      correlation_id: 'c-flat-1',
      summary: { severity: 'WARNING', found: 12, services: ['ec2', 'lambda'], accounts: ['self', '222222222222'], regions: ['us-east-1'] },
    });
    expect(runs[1].completed_at).toBe('2026-10-09T09:00:20Z');
    expect(runs[1].ts).toBe(Date.parse('2026-10-09T09:00:20Z'));
  });

  test('normalizeRunList reads audit events, newest first, and skips entries without a pipeline id', () => {
    const runs = normalizeRunList({
      runs: [
        { correlation_id: 'c-1', details: { pipeline_id: 'p-old', severity: 'HEALTHY', quotas_found: 2, started_at: '2026-10-08T10:00:00Z', ended_at: '2026-10-08T10:00:20Z', services: ['ec2'] } },
        { pipeline_id: 'p-new', severity: 'CRITICAL', quotas_found: 7, ended_at: '2026-10-09T10:00:00Z' },
        { details: {} },
        null,
      ],
    });
    expect(runs.map((run) => run.pipeline_id)).toEqual(['p-new', 'p-old']);
    expect(runs[0]).toMatchObject({ summaryOnly: true, summary: { severity: 'CRITICAL', found: 7, services: [] } });
    expect(runs[1]).toMatchObject({ correlation_id: 'c-1', summary: { found: 2, services: ['ec2'] } });
    expect(runs[0].ts).toBe(Date.parse('2026-10-09T10:00:00Z'));
  });

  test('normalizeRunDetail merges START and STEP records into a pipeline result', () => {
    const run = normalizeRunDetail(
      {
        pipeline_id: 'p-1',
        correlation_id: 'c-1',
        steps: [
          { sk: 'START#META', config: { threshold_pct: 60, services: ['ec2'] }, started_at: '2026-10-09T10:00:00Z', correlation_id: 'c-1' },
          { sk: 'START#detect', status: 'running' },
          { sk: 'STEP#detect', status: 'complete', data: JSON.stringify({ quotas: [{ quota_code: 'L-1' }], quotas_found: 1 }) },
          { sk: 'STEP#predict', status: 'failed', data: '{}' },
          { sk: 'STEP#report', status: 'complete', data: { severity: 'WARNING', summary: 'ok' } },
          { sk: 'STEP#META', status: 'complete', ended_at: '2026-10-09T10:00:21Z', data: '{"final_status":"complete"}' },
        ],
      },
      'p-1'
    );
    expect(run).toMatchObject({ pipeline_id: 'p-1', status: 'complete', completed_at: '2026-10-09T10:00:21Z', config: { threshold_pct: 60 } });
    expect(run.steps.detect.quotas_found).toBe(1);
    expect(run.steps.predict).toMatchObject({ error: 'Failed' });
    expect(run.steps.report.severity).toBe('WARNING');
    expect(run.ts).toBe(Date.parse('2026-10-09T10:00:21Z'));
  });

  test('normalizeRunDetail accepts an object of steps and tolerates garbage', () => {
    const run = normalizeRunDetail({ pipeline_id: 'p-2', status: 'complete', steps: { detect: { quotas: [] } }, completed_at: '2026-10-09T10:00:00Z' });
    expect(run.steps.detect).toEqual({ quotas: [] });
    expect(normalizeRunDetail(null, 'p-3')).toMatchObject({ pipeline_id: 'p-3', steps: {}, status: 'running' });
    expect(normalizeRunDetail({ steps: [{ sk: 'STEP#detect', data: '{broken' }, null] }, 'p-4').steps.detect).toEqual({});
  });

  test('mergeRuns keeps the full result of a run held in this tab and orders by time', () => {
    const server = normalizeRunList([
      { correlation_id: 'srv-1', details: { pipeline_id: 'p-a', ended_at: '2026-10-09T09:00:00Z' } },
      { details: { pipeline_id: 'p-b', ended_at: '2026-10-09T08:00:00Z' } },
    ]);
    const session = [{ pipeline_id: 'p-a', ts: Date.parse('2026-10-09T09:00:01Z'), steps: { detect: {} } }, { pipeline_id: 'p-c', ts: Date.parse('2026-10-09T10:00:00Z'), steps: {} }];
    const merged = mergeRuns(session, server);
    expect(merged.map((run) => run.pipeline_id)).toEqual(['p-c', 'p-a', 'p-b']);
    expect(merged[1].summaryOnly).toBeUndefined();
    expect(merged[1].correlation_id).toBe('srv-1');
    expect(mergeRuns(undefined, undefined)).toEqual([]);
  });
});
