// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Runs: your pipeline runs, loaded from the audit log so they survive a reload, with the selected run's details beside the list.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Button from '@cloudscape-design/components/button';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Grid from '@cloudscape-design/components/grid';
import Header from '@cloudscape-design/components/header';
import Spinner from '@cloudscape-design/components/spinner';
import { pageHref } from '../components/AppShell';
import RunDetails from '../components/runs/RunDetails';
import RunListTable from '../components/runs/RunListTable';
import EmptyState from '../components/shared/EmptyState';
import useIsWide from '../components/shared/useIsWide';
import { friendlyNetworkMessage } from '../lib/api';
import { fetchRunDetail, fetchRunList } from '../lib/endpoints';
import { mergeRuns } from '../lib/runs';
import { runKey } from '../lib/runData';

// The list and the details sit side by side when the content area is wide enough for the whole list to show.
// Otherwise they stack. The content is measured instead of the window because the side navigation can be open or closed.
const SIDE_BY_SIDE_MIN_WIDTH = 1040;
const SIDE_BY_SIDE = [{ colspan: 5 }, { colspan: 7 }];
const STACKED = [{ colspan: 12 }, { colspan: 12 }];
const LIST_LIMIT = 20;

// Until a row is chosen, the newest run is selected and follows new runs.
export default function RunsPage({ runHistory }) {
  const [serverRuns, setServerRuns] = useState([]);
  const [listState, setListState] = useState({ loading: true, error: '' });
  const [chosenKey, setChosenKey] = useState(null);
  const [detail, setDetail] = useState({ id: '', loading: false, error: '', run: null });
  const detailCache = useRef(new Map());
  const [contentRef, sideBySide] = useIsWide(SIDE_BY_SIDE_MIN_WIDTH);

  const loadList = useCallback(async () => {
    setListState({ loading: true, error: '' });
    try {
      setServerRuns(await fetchRunList(LIST_LIMIT));
      setListState({ loading: false, error: '' });
    } catch (err) {
      setListState({ loading: false, error: friendlyNetworkMessage(err) });
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  const runs = useMemo(() => mergeRuns(runHistory, serverRuns), [runHistory, serverRuns]);
  const selected = runs.find((run) => runKey(run) === chosenKey) || runs[0];
  const selectedId = selected && selected.summaryOnly ? selected.pipeline_id : '';

  const loadDetail = useCallback(async (pipelineId) => {
    if (detailCache.current.has(pipelineId)) {
      setDetail({ id: pipelineId, loading: false, error: '', run: detailCache.current.get(pipelineId) });
      return;
    }
    setDetail({ id: pipelineId, loading: true, error: '', run: null });
    try {
      const run = await fetchRunDetail(pipelineId);
      detailCache.current.set(pipelineId, run);
      setDetail((current) => (current.id === pipelineId ? { id: pipelineId, loading: false, error: '', run } : current));
    } catch (err) {
      setDetail((current) => (current.id === pipelineId ? { id: pipelineId, loading: false, error: friendlyNetworkMessage(err), run: null } : current));
    }
  }, []);

  useEffect(() => {
    if (selectedId) loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  let details = null;
  if (selected) {
    if (!selected.summaryOnly) {
      details = <RunDetails run={selected} />;
    } else if (detail.id === selectedId && detail.run) {
      details = <RunDetails run={{ ...detail.run, correlation_id: detail.run.correlation_id || selected.correlation_id }} />;
    } else if (detail.id === selectedId && detail.error) {
      details = (
        <Alert type="error" header="The run could not be loaded" action={<Button onClick={() => loadDetail(selectedId)}>Retry</Button>} statusIconAriaLabel="Error">
          {detail.error}
        </Alert>
      );
    } else {
      details = <Spinner size="large" />;
    }
  }

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="Your pipeline runs, read from the audit log, so they are still here after a reload."
          actions={<Button iconName="refresh" ariaLabel="Refresh runs" onClick={loadList} loading={listState.loading} />}
        >
          Runs
        </Header>
      }
    >
      <div ref={contentRef}>
        {listState.error && (
          <Alert type="error" header="Saved runs could not be loaded" action={<Button onClick={loadList}>Retry</Button>} statusIconAriaLabel="Error">
            {listState.error}
          </Alert>
        )}
        {selected ? (
          <Grid gridDefinition={sideBySide ? SIDE_BY_SIDE : STACKED}>
            <RunListTable runs={runs} selectedRun={selected} onSelect={(run) => setChosenKey(runKey(run))} />
            {details}
          </Grid>
        ) : (
          !listState.loading && (
            <EmptyState
              heading="No pipeline runs yet"
              description="Run the pipeline to see its results here."
              actionText="Go to Pipeline"
              actionHref={pageHref('pipeline')}
            />
          )
        )}
        {!selected && listState.loading && <Spinner size="large" />}
      </div>
    </ContentLayout>
  );
}
