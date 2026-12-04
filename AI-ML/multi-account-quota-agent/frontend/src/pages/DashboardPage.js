// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Dashboard: the overview of all workloads (server data from the scheduled scan, so it survives a reload) and, below it, the
// newest pipeline run in this browser session at a glance, with a trend across recent runs. Without workloads it is the second
// part alone.
import { useCallback, useEffect, useMemo } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import ExpandableSection from '@cloudscape-design/components/expandable-section';
import Grid from '@cloudscape-design/components/grid';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { useAccountDirectory } from '../components/accounts/AccountDirectory';
import AccountSelector from '../components/accounts/AccountSelector';
import { RemovedSelectionNotice } from '../components/accounts/SelectionNotice';
import ClosestQuotasTable from '../components/dashboard/ClosestQuotasTable';
import FleetScanButton from '../components/dashboard/FleetScanButton';
import LatestRunSummary from '../components/dashboard/LatestRunSummary';
import WorkloadOverview from '../components/dashboard/WorkloadOverview';
import StatusDistributionChart from '../components/dashboard/StatusDistributionChart';
import StatusTrendChart from '../components/dashboard/StatusTrendChart';
import AccountSummaryTable from '../components/shared/AccountSummaryTable';
import EmptyState from '../components/shared/EmptyState';
import QuotaUtilizationChart from '../components/shared/QuotaUtilizationChart';
import useStatusColors from '../components/shared/useStatusColors';
import { useWorkloadDirectory } from '../components/workloads/WorkloadDirectory';
import WorkloadSelector from '../components/workloads/WorkloadSelector';
import { filterRunByAccounts } from '../lib/accounts';
import { getRunStats, getStepProblems } from '../lib/runData';
import { WORKLOADS_PAGE } from '../lib/routes';

const CHART_GRID = [{ colspan: { default: 12, s: 7 } }, { colspan: { default: 12, s: 5 } }];

export default function DashboardPage({ runHistory, onNavigate, approver = false, notify }) {
  const { accounts, selectedIds } = useAccountDirectory();
  const { workloads, scan, error: workloadsError, reload: reloadWorkloads, refresh: refreshWorkloads } = useWorkloadDirectory();
  const hasWorkloads = workloads.length > 0;
  // The overview shows the scans that have run since the directory was read last, when that was a while ago.
  useEffect(() => {
    refreshWorkloads();
  }, [refreshWorkloads]);
  const runs = Array.isArray(runHistory) ? runHistory : [];
  const newest = runs[0];
  // The charts and tables cover the accounts chosen in the header; the run itself is unchanged.
  const latest = useMemo(() => (newest ? filterRunByAccounts(newest, selectedIds, accounts) : newest), [newest, selectedIds, accounts]);
  const stats = useMemo(() => getRunStats(latest), [latest]);
  const problems = useMemo(() => (latest ? getStepProblems(latest) : []), [latest]);
  const goToPipeline = useCallback(() => {
    if (onNavigate) onNavigate('pipeline');
  }, [onNavigate]);
  const chartStatus = stats.detectOk ? 'finished' : 'error';
  const { colors, probe } = useStatusColors();
  const openWorkload = useCallback(
    (workloadId) => {
      if (onNavigate && workloadId) onNavigate({ page: WORKLOADS_PAGE, view: 'detail', workloadId });
    },
    [onNavigate]
  );

  // The sections of the latest run, as a keyed list so SpaceBetween can space them (it flattens fragments in React 18 but not from React 19 on).
  const runContent = [];
  if (!latest) {
    runContent.push(
      <EmptyState
        key="empty"
        heading="No pipeline runs yet"
        description="Run the pipeline to populate this dashboard."
        actionText="Go to Pipeline"
        onAction={goToPipeline}
      />
    );
  }
  if (latest && problems.length > 0) {
    runContent.push(
      <Alert key="problems" type="warning" header="Some steps in the latest run did not return data">
        <SpaceBetween size="xxs">
          {problems.map((problem) => (
            <Box key={problem.id} color="inherit">
              {`${problem.label}: ${problem.text}`}
            </Box>
          ))}
        </SpaceBetween>
      </Alert>
    );
  }
  if (latest) runContent.push(<LatestRunSummary key="summary" run={latest} stats={stats} />);
  if (latest && stats.detectOk) {
    runContent.push(
      <AccountSummaryTable
        key="fleet"
        quotas={stats.quotas}
        accounts={accounts}
        title="Fleet"
        description="Every account in the latest run, most critical first."
      />
    );
  }
  if (latest) {
    runContent.push(
      <Grid key="charts" gridDefinition={CHART_GRID}>
        <Container
          fitHeight
          header={
            <Header variant="h2" description="The ten quotas with the highest utilization in the latest run.">
              Quota utilization
            </Header>
          }
        >
          <QuotaUtilizationChart quotas={stats.quotas} statusColors={colors} statusType={chartStatus} onRecover={goToPipeline} />
        </Container>
        <Container fitHeight header={<Header variant="h2">Quotas by status</Header>}>
          <StatusDistributionChart counts={stats.counts} statusColors={colors} statusType={chartStatus} onRecover={goToPipeline} />
        </Container>
      </Grid>
    );
  }
  if (runs.length >= 2) {
    runContent.push(
      <Container
        key="trend"
        header={
          <Header variant="h2" description="Quota counts for up to the ten most recent runs, oldest to newest.">
            Status over recent runs
          </Header>
        }
      >
        <StatusTrendChart runHistory={runs} statusColors={colors} />
      </Container>
    );
  }
  if (latest) runContent.push(<ClosestQuotasTable key="closest" quotas={stats.quotas} detectOk={stats.detectOk} />);

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description={
            hasWorkloads
              ? 'Every workload from the scheduled scan, and the latest pipeline run in this browser session.'
              : 'The latest pipeline run in this browser session, for the accounts you choose.'
          }
          actions={
            <SpaceBetween direction="horizontal" size="xs" alignItems="center">
              <WorkloadSelector selectedId="" onChange={openWorkload} />
              <AccountSelector />
              {approver && <FleetScanButton notify={notify} onRefresh={reloadWorkloads} />}
              <Button variant="primary" onClick={goToPipeline}>
                Run pipeline
              </Button>
            </SpaceBetween>
          }
        >
          Dashboard
        </Header>
      }
    >
      <SpaceBetween size="l">
        <RemovedSelectionNotice />
        {!hasWorkloads && Boolean(workloadsError) && (
          <Alert type="warning" header="The workloads could not be loaded" action={<Button onClick={reloadWorkloads}>Retry</Button>}>
            {workloadsError}
          </Alert>
        )}
        {hasWorkloads && (
          <WorkloadOverview
            workloads={workloads}
            scan={scan}
            error={workloadsError}
            onReload={reloadWorkloads}
            onOpen={openWorkload}
          />
        )}
        {hasWorkloads ? (
          <ExpandableSection variant="container" headerText="Latest pipeline run in this browser" defaultExpanded={Boolean(newest)}>
            <SpaceBetween size="l">{runContent}</SpaceBetween>
          </ExpandableSection>
        ) : null}
        {!hasWorkloads && runContent}
      </SpaceBetween>
      {probe}
    </ContentLayout>
  );
}
