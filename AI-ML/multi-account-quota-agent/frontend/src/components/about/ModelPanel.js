// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// AI model: the models this deployment calls on Amazon Bedrock, from GET /model (no Bedrock call, so it is cheap and safe to
// show to everyone). It states the routing of each id, whether prompt caching is on, and whether a price is known.
import { useCallback, useEffect, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Spinner from '@cloudscape-design/components/spinner';
import Table from '@cloudscape-design/components/table';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchModel } from '../../lib/endpoints';
import { cachingLabel, priceLabel, routingLabel } from '../../lib/model';

// The scan summary never sends a cache point (the API reports prompt_caching false for it), also for a model that supports caching.
export const SCAN_NO_CACHE_TEXT = 'Off (the scan summary does not use it)';

function cachingCell(row) {
  const { role } = row;
  if (row.key === 'scan' && role.status === 'ok' && role.family === 'claude' && !role.promptCaching && !role.degraded.includes('cache')) return SCAN_NO_CACHE_TEXT;
  return cachingLabel(role);
}

const DESCRIPTION =
  'The models this deployment calls on Amazon Bedrock. An administrator changes them with the ModelId and ProactiveModelId stack parameters.';
const DATA_LOCATION =
  'Data location: a global inference profile may process requests in any supported commercial Region; see docs/MODELS.md.';
const GEOGRAPHY_HINT = 'To keep processing inside one geography, set ModelId to a profile with a geography prefix such as us., eu., au. or jp.';
const NO_PRICE_INFO =
  'Answers show no cost estimate for a model without a price. Set InputUsdPerMillion and OutputUsdPerMillion to see one.';
const TEMPERATURE_NOTE = 'A model rejected the temperature setting, so requests to it are sent without one.';

// The two rows: chat and analysis, then the summary written by the scheduled scan.
function rowsOf(model) {
  return [
    { key: 'chat', label: 'Chat and analysis', role: model.chat },
    { key: 'scan', label: 'Fleet scan summary', role: model.scan },
  ];
}

const COLUMNS = [
  { id: 'role', header: 'Role', cell: (row) => row.label, isRowHeader: true, minWidth: 160 },
  {
    id: 'model',
    header: 'Model id',
    cell: (row) => {
      if (row.role.status !== 'ok') return 'Not available';
      if (row.key === 'scan' && row.role.sameAsChat) return 'Same as chat';
      return <Box variant="code">{row.role.modelId}</Box>;
    },
    minWidth: 260,
  },
  { id: 'routing', header: 'Routing', cell: (row) => (row.role.status === 'ok' ? routingLabel(row.role.routing) : '-'), minWidth: 220 },
  { id: 'caching', header: 'Prompt caching', cell: cachingCell, minWidth: 190 },
  { id: 'price', header: 'Price', cell: (row) => (row.role.status === 'ok' ? priceLabel(row.role.price) : '-'), minWidth: 240 },
];

export default function ModelPanel() {
  const [state, setState] = useState({ loading: true, error: '', model: null });
  const attempt = useRef(0);

  const load = useCallback(async () => {
    const mine = ++attempt.current;
    setState((previous) => ({ ...previous, loading: true, error: '' }));
    try {
      const model = await fetchModel();
      if (!model || !model.chat || !model.scan) throw new Error('The model settings were empty.');
      if (mine === attempt.current) setState({ loading: false, error: '', model });
    } catch (err) {
      if (mine === attempt.current) setState({ loading: false, error: friendlyNetworkMessage(err), model: null });
    }
  }, []);

  useEffect(() => {
    load();
    return () => {
      attempt.current += 1;
    };
  }, [load]);

  const { loading, error, model } = state;
  const rows = model ? rowsOf(model) : [];
  const problems = rows.filter((row) => row.role.status !== 'ok');
  const messages = [...new Set(problems.map((row) => row.role.message).filter(Boolean))];
  const working = rows.filter((row) => row.role.status === 'ok');
  const priceMissing = model && model.chat.status === 'ok' && model.chat.priceStatus === 'not_set';
  const global = working.some((row) => row.role.routing === 'global');
  const temperatureDegraded = working.some((row) => row.role.degraded.includes('temperature'));

  return (
    <Container header={<Header variant="h2" description={DESCRIPTION}>AI model</Header>}>
      {loading && !model && (
        <Box color="text-status-inactive">
          <Spinner /> Loading model settings
        </Box>
      )}
      {error && (
        <Alert type="error" header="Could not load the model settings." statusIconAriaLabel="Error" action={<Button onClick={load}>Try again</Button>}>
          {error}
        </Alert>
      )}
      {model && (
        <SpaceBetween size="s">
          {problems.length > 0 && (
            <Alert type="error" header="The model is not configured correctly" statusIconAriaLabel="Error">
              {messages.length > 0 ? messages.join(' ') : 'The model settings of this deployment are not valid.'}
            </Alert>
          )}
          {working.length > 0 && (
            <Table
              variant="embedded"
              items={rows}
              trackBy="key"
              columnDefinitions={COLUMNS}
              wrapLines
              ariaLabels={{ tableLabel: 'Models used by this deployment' }}
            />
          )}
          {priceMissing && (
            <Alert type="info" statusIconAriaLabel="Information">
              {NO_PRICE_INFO}
            </Alert>
          )}
          {temperatureDegraded && (
            <Box variant="small" color="text-body-secondary">
              {TEMPERATURE_NOTE}
            </Box>
          )}
          {global && (
            <Box variant="small" color="text-body-secondary">
              {DATA_LOCATION} {GEOGRAPHY_HINT}
            </Box>
          )}
        </SpaceBetween>
      )}
    </Container>
  );
}
