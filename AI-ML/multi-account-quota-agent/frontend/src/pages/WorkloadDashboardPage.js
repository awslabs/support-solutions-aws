// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// One workload's dashboard (#/workloads/<id>): the numbers of the last scheduled or manual scan, read from the server, so the page
// is the same after a reload. Charts and the closest-quotas table are the ones the Dashboard uses, fed by statsFromSnapshot.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Grid from '@cloudscape-design/components/grid';
import Header from '@cloudscape-design/components/header';
import Link from '@cloudscape-design/components/link';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import ClosestQuotasTable from '../components/dashboard/ClosestQuotasTable';
import StatusDistributionChart from '../components/dashboard/StatusDistributionChart';
import StatusTrendChart from '../components/dashboard/StatusTrendChart';
import QuotaUtilizationChart from '../components/shared/QuotaUtilizationChart';
import useStatusColors from '../components/shared/useStatusColors';
import CoveragePanel from '../components/workloads/CoveragePanel';
import ScanNowButton from '../components/workloads/ScanNowButton';
import { useWorkloadDirectory } from '../components/workloads/WorkloadDirectory';
import WorkloadAccountsTable, { entryLabel } from '../components/workloads/WorkloadAccountsTable';
import WorkloadBanners from '../components/workloads/WorkloadBanners';
import WorkloadSelector from '../components/workloads/WorkloadSelector';
import WorkloadServicesTable from '../components/workloads/WorkloadServicesTable';
import WorkloadSummary from '../components/workloads/WorkloadSummary';
import { ApiError, friendlyNetworkMessage } from '../lib/api';
import { fetchWorkloadDashboard } from '../lib/endpoints';
import { formatNumber, plural } from '../lib/format';
import { WORKLOADS_PAGE, hashFor } from '../lib/routes';
import { statsFromSnapshot } from '../lib/workloads';

const CHART_GRID = [{ colspan: { default: 12, s: 7 } }, { colspan: { default: 12, s: 5 } }];
const TREND_DAYS = 7;
const NOTHING_AT_WATCH_LEVEL = 'Nothing at or above the watch level in the last scan.';
const SCAN_DATA_UNAVAILABLE = 'Quota data is not available for the last scan.';
const SERVICES_SHOWN = 12;
const LIST_ROUTE = { page: WORKLOADS_PAGE, view: 'list', workloadId: '' };
const LIST_HREF = hashFor(LIST_ROUTE);

const listText = (items, limit) => (items.length > limit ? `${items.slice(0, limit).join(', ')} and ${items.length - limit} more` : items.join(', '));

// The number of accounts the workload covers, for the read-only line under the title; null when nothing says.
function accountsInWorkload(dashboard) {
  if (!dashboard) return null;
  const { view, snapshot } = dashboard;
  if (view && !view.full) return view.accountsVisible;
  if (snapshot && snapshot.coverage.targetsExpected > 0) return snapshot.coverage.targetsExpected;
  return view ? view.accountsVisible : null;
}

/**
 * @param {string} workloadId The workload of the route.
 * @param {boolean} approver Approvers may scan now and edit.
 * @param {Function} onNavigate onNavigate(page id or route) changes the route.
 */
export default function WorkloadDashboardPage({ workloadId, approver = false, notify, onNavigate }) {
  const { reload: reloadDirectory, setSelectedId } = useWorkloadDirectory();
  const [state, setState] = useState({ status: 'loading', dashboard: null, error: '', notFound: false });
  const { colors, probe } = useStatusColors();
  const latest = useRef(0);

  const load = useCallback(async () => {
    const attempt = ++latest.current;
    setState((previous) => ({ ...previous, status: previous.dashboard ? 'refreshing' : 'loading', error: '', notFound: false }));
    try {
      const dashboard = await fetchWorkloadDashboard(workloadId, { trendDays: TREND_DAYS });
      if (attempt === latest.current) setState({ status: 'ready', dashboard, error: '', notFound: false });
    } catch (err) {
      if (attempt !== latest.current) return;
      setState({ status: 'error', dashboard: null, error: friendlyNetworkMessage(err), notFound: err instanceof ApiError && err.status === 404 });
    }
  }, [workloadId]);

  useEffect(() => {
    load();
    return () => {
      latest.current += 1; // an answer that arrives after leaving the page is dropped
    };
  }, [load]);

  const { dashboard, status } = state;
  const workload = dashboard ? dashboard.workload : null;
  const snapshot = dashboard ? dashboard.snapshot : null;
  const stats = useMemo(() => statsFromSnapshot(snapshot), [snapshot]);
  const name = workload ? workload.name : workloadId;
  const accountCount = accountsInWorkload(dashboard);

  const goTo = useCallback((target) => onNavigate && onNavigate(target), [onNavigate]);
  const chooseWorkload = useCallback(
    (id) => goTo(id ? { page: WORKLOADS_PAGE, view: 'detail', workloadId: id } : 'dashboard'),
    [goTo]
  );
  const backToList = useCallback(
    (event) => {
      event.preventDefault();
      goTo(LIST_ROUTE);
    },
    [goTo]
  );
  const askAboutIt = useCallback(() => {
    setSelectedId(workloadId);
    goTo('chat');
  }, [goTo, setSelectedId, workloadId]);
  const scanFinished = useCallback(
    (next) => {
      setState({ status: 'ready', dashboard: next, error: '', notFound: false });
      reloadDirectory();
    },
    [reloadDirectory]
  );
  const accountLabelFor = useCallback(
    (accountId) => {
      const entry = snapshot ? snapshot.byAccount.find((candidate) => candidate.accountId === accountId) : null;
      return entry ? entryLabel(entry) : accountId === 'self' ? 'This account' : accountId ? `Account …${String(accountId).slice(-4)}` : '-';
    },
    [snapshot]
  );

  const header = (
    <Header
      variant="h1"
      description={workload && workload.description ? workload.description : undefined}
      actions={
        <SpaceBetween direction="horizontal" size="xs" alignItems="center">
          <WorkloadSelector selectedId={workloadId} onChange={chooseWorkload} />
          {approver && workload && (
            <ScanNowButton workloadId={workloadId} workloadName={name} notify={notify} onFinished={scanFinished} />
          )}
          {approver && workload && <Button onClick={() => goTo({ page: WORKLOADS_PAGE, view: 'edit', workloadId })}>Edit</Button>}
          {workload && <Button onClick={askAboutIt}>Ask about this workload</Button>}
        </SpaceBetween>
      }
    >
      {name}
    </Header>
  );

  if (status === 'loading' || (status === 'error' && !dashboard)) {
    return (
      <ContentLayout header={header}>
        {status === 'loading' ? (
          <Box textAlign="center" padding={{ vertical: 'xl' }}>
            <StatusIndicator type="loading">Loading the workload dashboard</StatusIndicator>
          </Box>
        ) : state.notFound ? (
          <Alert type="error" header="Workload not found">
            This workload does not exist, or you cannot see it.{' '}
            <Link href={LIST_HREF} onFollow={backToList}>
              Back to Workloads
            </Link>
          </Alert>
        ) : (
          <Alert type="error" header="The workload dashboard could not be loaded" action={<Button onClick={load}>Retry</Button>}>
            {state.error}
          </Alert>
        )}
        {probe}
      </ContentLayout>
    );
  }

  const chartStatus = stats.detectOk ? 'finished' : 'error';
  return (
    <ContentLayout header={header}>
      <SpaceBetween size="l">
        {accountCount !== null && (
          <Box color="text-body-secondary">{`${formatNumber(accountCount)} ${plural(accountCount, 'account')} in this workload`}</Box>
        )}
        <WorkloadBanners dashboard={dashboard} canScan={approver} />

        {workload && (
          <Container header={<Header variant="h2">Scope</Header>}>
            <SpaceBetween size="xxs">
              <Box>{`Services: ${listText(workload.services, SERVICES_SHOWN) || '-'}`}</Box>
              <Box>{`Regions: ${workload.regions.length > 0 ? workload.regions.join(', ') : "each account's own Regions"}`}</Box>
              <Box>{`Watch level: ${workload.watchThresholdPct}% and above`}</Box>
              {!workload.scanEnabled && <Box>This workload is not included in the scheduled scan.</Box>}
            </SpaceBetween>
          </Container>
        )}

        <WorkloadSummary snapshot={snapshot} />

        {snapshot && (
          <Grid gridDefinition={CHART_GRID}>
            <Container
              fitHeight
              header={
                <Header variant="h2" description="The ten quotas with the highest utilization in the last scan.">
                  Quota utilization
                </Header>
              }
            >
              <QuotaUtilizationChart
                quotas={stats.quotas}
                statusColors={colors}
                statusType={chartStatus}
                emptyText={NOTHING_AT_WATCH_LEVEL}
                errorText={SCAN_DATA_UNAVAILABLE}
              />
            </Container>
            <Container fitHeight header={<Header variant="h2">Quotas by status</Header>}>
              <StatusDistributionChart
                counts={stats.counts}
                statusColors={colors}
                statusType={chartStatus}
                emptyText={NOTHING_AT_WATCH_LEVEL}
                errorText={SCAN_DATA_UNAVAILABLE}
                ariaLabel="Quotas by status in the last scan"
              />
            </Container>
          </Grid>
        )}

        {snapshot && dashboard.trend && (
          <Container
            header={
              <Header variant="h2" description={`Quota counts at each scan of the last ${TREND_DAYS} days, oldest to newest.`}>
                Status over recent scans
              </Header>
            }
          >
            <StatusTrendChart points={dashboard.trend} statusColors={colors} />
          </Container>
        )}

        {snapshot && <WorkloadAccountsTable entries={snapshot.byAccount} total={snapshot.byAccountTotal} />}

        {snapshot && (
          <ClosestQuotasTable
            quotas={stats.quotas}
            detectOk={stats.detectOk}
            limit={10}
            description="Highest utilization in the last scan."
            emptyText={NOTHING_AT_WATCH_LEVEL}
            unavailableText={SCAN_DATA_UNAVAILABLE}
            accountLabel={accountLabelFor}
          />
        )}

        {snapshot && snapshot.byService !== null && <WorkloadServicesTable services={snapshot.byService} />}

        {snapshot && <CoveragePanel snapshot={snapshot} detailed={approver} />}
      </SpaceBetween>
      {probe}
    </ContentLayout>
  );
}
