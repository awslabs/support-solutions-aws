// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Workloads: the list of saved scopes (#/workloads). Approvers create, edit, delete and scan; everyone else reads.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Header from '@cloudscape-design/components/header';
import Link from '@cloudscape-design/components/link';
import Modal from '@cloudscape-design/components/modal';
import SpaceBetween from '@cloudscape-design/components/space-between';
import CollectionTable from '../components/runs/CollectionTable';
import HealthIndicator from '../components/workloads/HealthIndicator';
import ScanNowButton from '../components/workloads/ScanNowButton';
import { useWorkloadDirectory } from '../components/workloads/WorkloadDirectory';
import { friendlyNetworkMessage } from '../lib/api';
import { deleteWorkload } from '../lib/endpoints';
import { compareBy, formatNumber } from '../lib/format';
import { WORKLOADS_PAGE, hashFor } from '../lib/routes';
import { accountsText, ageText, healthRank, lastScanText } from '../lib/workloads';

export const PAGE_DESCRIPTION =
  'A workload is a saved scope of services, accounts and Regions with its own dashboard, fed by the scheduled scan. This is not a Well-Architected workload review, and it is not the CloudWatch dashboard.';
const ALL_ACCOUNTS_NOTE = 'Until then, the All accounts workload covers the default services in every account you can use.';

const detailRoute = (workloadId) => ({ page: WORKLOADS_PAGE, view: 'detail', workloadId });
const countOf = (key) => (workload) => (workload.summary ? workload.summary.counts[key] : null);
const countCell = (key) => (workload) => (workload.summary ? formatNumber(workload.summary.counts[key]) : '-');

export default function WorkloadsPage({ approver = false, notify, onNavigate }) {
  const { workloads, limits, scan, loading, error, reload, refresh, selectedId, setSelectedId } = useWorkloadDirectory();
  useEffect(() => {
    refresh();
  }, [refresh]);
  const [selected, setSelected] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const [deleteState, setDeleteState] = useState({ busy: false, error: '' });
  // A ref, not state, so a second click in the same tick cannot send a second DELETE.
  const deleteInFlight = useRef(false);

  const custom = workloads.filter((workload) => !workload.virtual);
  const atLimit = custom.length >= limits.maxWorkloads;
  const current = selected ? workloads.find((workload) => workload.workloadId === selected.workloadId) || null : null;

  const open = useCallback((workloadId) => onNavigate && onNavigate(detailRoute(workloadId)), [onNavigate]);

  const columns = useMemo(
    () => [
      {
        id: 'name',
        header: 'Name',
        cell: (workload) => (
          <Link
            href={hashFor(detailRoute(workload.workloadId))}
            onFollow={(event) => {
              event.preventDefault();
              open(workload.workloadId);
            }}
          >
            {workload.name}
          </Link>
        ),
        isRowHeader: true,
        sortingComparator: compareBy((workload) => workload.name.toLowerCase()),
        minWidth: 180,
      },
      {
        id: 'health',
        header: 'Health',
        cell: (workload) => <HealthIndicator health={workload.summary ? workload.summary.health : 'NO_DATA'} stale={Boolean(workload.summary && workload.summary.stale)} />,
        sortingComparator: compareBy((workload) => healthRank(workload.summary ? workload.summary.health : 'NO_DATA')),
        minWidth: 150,
      },
      { id: 'critical', header: 'Critical', cell: countCell('critical'), sortingComparator: compareBy((w) => countOf('critical')(w) ?? -1), minWidth: 90 },
      { id: 'warning', header: 'Warning', cell: countCell('warning'), sortingComparator: compareBy((w) => countOf('warning')(w) ?? -1), minWidth: 90 },
      { id: 'watch', header: 'Watch', cell: countCell('watch'), sortingComparator: compareBy((w) => countOf('watch')(w) ?? -1), minWidth: 90 },
      { id: 'services', header: 'Services', cell: (workload) => formatNumber(workload.services.length), sortingComparator: compareBy((w) => w.services.length), minWidth: 90 },
      { id: 'accounts', header: 'Accounts', cell: (workload) => accountsText(workload), minWidth: 110 },
      {
        id: 'regions',
        header: 'Regions',
        cell: (workload) => (workload.regions.length > 0 ? workload.regions.join(', ') : "Each account's own"),
        minWidth: 160,
      },
      {
        id: 'scheduled',
        header: 'Scheduled scan',
        cell: (workload) => (workload.scanEnabled ? 'On' : 'Off'),
        minWidth: 120,
      },
      { id: 'lastScan', header: 'Last scan', cell: (workload) => lastScanText(workload.summary), minWidth: 130 },
    ],
    [open]
  );

  const confirmDelete = async () => {
    if (!deleting || deleteInFlight.current) return;
    deleteInFlight.current = true;
    setDeleteState({ busy: true, error: '' });
    try {
      await deleteWorkload(deleting.workloadId);
      const name = deleting.name;
      // The workload that Chat is scoped to stays chosen unless it is the one that was deleted.
      if (selectedId === deleting.workloadId) setSelectedId('');
      setDeleting(null);
      setSelected(null);
      setDeleteState({ busy: false, error: '' });
      if (notify) notify({ type: 'success', content: `Deleted ${name}.` });
      await reload();
    } catch (err) {
      setDeleteState({ busy: false, error: friendlyNetworkMessage(err) });
    } finally {
      deleteInFlight.current = false;
    }
  };

  const interval = scan && scan.intervalSeconds ? ageText(scan.intervalSeconds) : '';
  const tableDescription = interval ? `The scheduled scan runs every ${interval}.` : 'Health comes from the last scan of each workload.';

  const actions = approver ? (
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      {current && <ScanNowButton key={current.workloadId} workloadId={current.workloadId} workloadName={current.name} notify={notify} onFinished={reload} />}
      <Button disabled={!current} onClick={() => onNavigate && onNavigate({ page: WORKLOADS_PAGE, view: 'edit', workloadId: current.workloadId })}>
        Edit
      </Button>
      <Button
        disabled={!current || current.virtual}
        onClick={() => {
          setDeleteState({ busy: false, error: '' });
          setDeleting(current);
        }}
      >
        Delete
      </Button>
      <Button
        variant="primary"
        disabled={atLimit}
        onClick={() => onNavigate && onNavigate({ page: WORKLOADS_PAGE, view: 'new', workloadId: '' })}
      >
        Create workload
      </Button>
    </SpaceBetween>
  ) : undefined;

  return (
    <ContentLayout header={<Header variant="h1" description={PAGE_DESCRIPTION}>Workloads</Header>}>
      <SpaceBetween size="l">
        {Boolean(error) && (
          <Alert type="error" header="The workloads could not be loaded" action={<Button onClick={reload}>Retry</Button>}>
            {error}
          </Alert>
        )}
        {approver && atLimit && (
          <Alert type="info" header={`You reached the limit of ${limits.maxWorkloads} workloads`}>
            Delete a workload before you create another.
          </Alert>
        )}
        {!loading && !error && custom.length === 0 && (
          <Container>
            <Box textAlign="center" color="inherit" padding={{ vertical: 'l' }}>
              <Box variant="strong" display="block" color="inherit">
                No workloads yet
              </Box>
              <Box variant="p" color="inherit">
                {approver ? 'Create a workload to see its dashboard here.' : 'Ask an approver to create one.'} {ALL_ACCOUNTS_NOTE}
              </Box>
              {approver && (
                <Button onClick={() => onNavigate && onNavigate({ page: WORKLOADS_PAGE, view: 'new', workloadId: '' })}>Create workload</Button>
              )}
            </Box>
          </Container>
        )}
        <CollectionTable
          items={workloads}
          columnDefinitions={columns}
          trackBy="workloadId"
          ariaLabel="Workloads"
          variant="container"
          pageSize={60}
          loading={loading && workloads.length === 0}
          loadingText="Loading workloads"
          emptyText="No workloads to show."
          selectionType={approver ? 'single' : undefined}
          selectedItems={current ? [current] : []}
          onSelectionChange={({ detail }) => setSelected(detail.selectedItems[0] || null)}
          ariaLabels={{
            tableLabel: 'Workloads',
            selectionGroupLabel: 'Workload selection',
            itemSelectionLabel: (_, workload) => `Select ${workload.name}`,
          }}
          header={
            <Header variant="h2" counter={`(${workloads.length})`} description={tableDescription} actions={actions}>
              Workloads
            </Header>
          }
        />
      </SpaceBetween>

      <Modal
        visible={Boolean(deleting)}
        onDismiss={() => !deleteState.busy && setDeleting(null)}
        header="Delete workload?"
        closeAriaLabel="Close"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" disabled={deleteState.busy} onClick={() => setDeleting(null)}>
                Cancel
              </Button>
              <Button variant="primary" loading={deleteState.busy} onClick={confirmDelete}>
                Delete
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Box>{`Delete ${deleting ? deleting.name : ''}? Its dashboard and history are removed. No account, quota or alert changes.`}</Box>
          {Boolean(deleteState.error) && <Alert type="error">{deleteState.error}</Alert>}
        </SpaceBetween>
      </Modal>
    </ContentLayout>
  );
}
