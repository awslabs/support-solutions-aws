// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Plug-ins: what GET /plugins reports for the deployment, with each plug-in's health. A failing plug-in is shown, not hidden.
import { useCallback, useEffect, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Table from '@cloudscape-design/components/table';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchPlugins } from '../../lib/endpoints';
import { humanize } from '../../lib/format';
import { pluginState } from '../../lib/plugins';

const COLUMNS = [
  { id: 'id', header: 'Plug-in', cell: (plugin) => plugin.id, isRowHeader: true, minWidth: 180 },
  { id: 'kind', header: 'Kind', cell: (plugin) => (plugin.kind ? humanize(plugin.kind) : '-'), minWidth: 130 },
  { id: 'version', header: 'Version', cell: (plugin) => plugin.version || '-', minWidth: 90 },
  {
    id: 'state',
    header: 'Status',
    cell: (plugin) => {
      const state = pluginState(plugin);
      return <StatusIndicator type={state.type}>{state.label}</StatusIndicator>;
    },
    minWidth: 120,
  },
  { id: 'error', header: 'Detail', cell: (plugin) => plugin.error || '-', minWidth: 260 },
];

export default function PluginsPanel() {
  const [state, setState] = useState({ loading: true, error: '', plugins: [] });

  const load = useCallback(async () => {
    setState((previous) => ({ ...previous, loading: true, error: '' }));
    try {
      setState({ loading: false, error: '', plugins: await fetchPlugins() });
    } catch (err) {
      setState({ loading: false, error: friendlyNetworkMessage(err), plugins: [] });
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <Container
      header={
        <Header
          variant="h2"
          description="Add usage sources, tools and notifiers without changing the agent. A plug-in that fails is isolated and shown here."
          counter={state.loading ? undefined : `(${state.plugins.length})`}
          actions={<Button iconName="refresh" ariaLabel="Refresh plug-ins" onClick={load} loading={state.loading} />}
        >
          Plug-ins
        </Header>
      }
    >
      {state.error && (
        <Alert type="error" header="Plug-ins could not be loaded" statusIconAriaLabel="Error" action={<Button onClick={load}>Retry</Button>}>
          {state.error}
        </Alert>
      )}
      {!state.error && (
        <Table
          variant="embedded"
          loading={state.loading}
          loadingText="Loading plug-ins"
          items={state.plugins}
          trackBy="id"
          columnDefinitions={COLUMNS}
          wrapLines
          ariaLabels={{ tableLabel: 'Installed plug-ins' }}
          empty={
            <Box textAlign="center" color="inherit">
              No plug-ins are configured.
            </Box>
          }
        />
      )}
    </Container>
  );
}
