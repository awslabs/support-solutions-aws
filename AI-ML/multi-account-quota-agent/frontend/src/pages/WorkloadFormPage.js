// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Create or edit a workload (#/workloads/new and #/workloads/<id>/edit). Approvers only: the API refuses everyone else, so the
// page says so instead of showing a form that cannot be saved.
import { useCallback, useEffect, useMemo, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Header from '@cloudscape-design/components/header';
import Link from '@cloudscape-design/components/link';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { useWorkloadDirectory } from '../components/workloads/WorkloadDirectory';
import WorkloadWizard, { BuiltInWorkloadForm } from '../components/workloads/WorkloadWizard';
import { WORKLOADS_PAGE, hashFor } from '../lib/routes';
import { ALL_WORKLOAD_ID } from '../lib/workloads';

const LIST_ROUTE = { page: WORKLOADS_PAGE, view: 'list', workloadId: '' };

/**
 * @param {string} workloadId The workload to edit, or '' to create one.
 */
export default function WorkloadFormPage({ workloadId = '', approver = false, notify, onNavigate }) {
  const { workloads, limits, reload, loading } = useWorkloadDirectory();
  const editing = Boolean(workloadId);
  // An edit starts from a fresh read, so the revision it sends is the current one.
  const [fresh, setFresh] = useState(!editing);
  const [formKey, setFormKey] = useState(0);
  const goTo = useCallback((target) => onNavigate && onNavigate(target), [onNavigate]);

  useEffect(() => {
    if (!editing || !approver) return undefined;
    let active = true;
    reload().then(() => active && setFresh(true));
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing, approver, workloadId]);

  const workload = editing ? workloads.find((candidate) => candidate.workloadId === workloadId) || null : null;
  const otherNames = useMemo(
    () => workloads.filter((candidate) => !candidate.virtual && candidate.workloadId !== workloadId).map((candidate) => candidate.name),
    [workloads, workloadId]
  );

  const saved = useCallback(
    async ({ workload: result, warnings }) => {
      const name = result ? result.name : '';
      const verb = editing ? 'Saved' : 'Created';
      const warningText = warnings.map((warning) => warning.message).filter(Boolean).join(' ');
      if (notify) notify({ type: warningText ? 'warning' : 'success', content: `${verb} ${name}.${warningText ? ` ${warningText}` : ''}` });
      await reload();
      goTo(result ? { page: WORKLOADS_PAGE, view: 'detail', workloadId: result.workloadId } : LIST_ROUTE);
    },
    [editing, notify, reload, goTo]
  );
  const cancel = useCallback(() => goTo(editing ? { page: WORKLOADS_PAGE, view: 'detail', workloadId } : LIST_ROUTE), [goTo, editing, workloadId]);
  const reloadAfterConflict = useCallback(async () => {
    await reload();
    setFormKey((key) => key + 1);
  }, [reload]);
  const toList = (event) => {
    event.preventDefault();
    goTo(LIST_ROUTE);
  };

  const title = editing ? (workload ? `Edit ${workload.name}` : 'Edit workload') : 'Create workload';
  const header = <Header variant="h1">{title}</Header>;

  let content;
  if (!approver) {
    content = (
      <Alert type="info" header="Only approvers can change workloads">
        Ask an approver to create or edit workloads. You can read every workload you can see on the{' '}
        <Link href={hashFor(LIST_ROUTE)} onFollow={toList}>
          Workloads page
        </Link>
        .
      </Alert>
    );
  } else if (editing && (!fresh || (loading && !workload))) {
    content = (
      <Box textAlign="center" padding={{ vertical: 'xl' }}>
        <StatusIndicator type="loading">Loading the workload</StatusIndicator>
      </Box>
    );
  } else if (editing && !workload) {
    content = (
      <Alert type="error" header="Workload not found" action={<Button onClick={() => goTo(LIST_ROUTE)}>Back to Workloads</Button>}>
        This workload does not exist, or you cannot see it.
      </Alert>
    );
  } else if (editing && workload.workloadId === ALL_WORKLOAD_ID) {
    content = <BuiltInWorkloadForm key={formKey} workload={workload} limits={limits} onCancel={cancel} onSaved={saved} onReload={reloadAfterConflict} />;
  } else {
    content = (
      <WorkloadWizard
        key={formKey}
        workload={workload}
        limits={limits}
        otherNames={otherNames}
        approver={approver}
        onCancel={cancel}
        onSaved={saved}
        onReload={reloadAfterConflict}
      />
    );
  }

  return (
    <ContentLayout header={header}>
      <SpaceBetween size="l">{content}</SpaceBetween>
    </ContentLayout>
  );
}
