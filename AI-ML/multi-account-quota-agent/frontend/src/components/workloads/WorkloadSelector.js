// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Select that picks the workload a page or a chat is about. The first option stands for none (or for all, on the Dashboard):
// `allLabel` names it. onChange receives the workload id, or '' for the first option. With no workloads to choose from it
// renders nothing, so a deployment without any shows the pages it showed before.
import { useMemo } from 'react';
import Select from '@cloudscape-design/components/select';
import { healthLabel } from '../../lib/workloads';
import { useWorkloadDirectory } from './WorkloadDirectory';

const FILTER_FROM = 8;

export default function WorkloadSelector({ selectedId = '', onChange = () => undefined, allLabel = 'All workloads', disabled = false, ariaLabel = 'Workload' }) {
  const { workloads, loading, error, reload } = useWorkloadDirectory();
  const options = useMemo(
    () => [
      { value: '', label: allLabel },
      ...workloads.map((workload) => ({
        value: workload.workloadId,
        label: workload.name,
        description: workload.summary ? healthLabel(workload.summary.health) : undefined,
      })),
    ],
    [workloads, allLabel]
  );
  const selectedOption = options.find((option) => option.value === selectedId) || options[0];

  if (!loading && !error && workloads.length === 0) return null;

  return (
    <Select
      options={options}
      selectedOption={selectedOption}
      onChange={({ detail }) => onChange(detail.selectedOption.value)}
      // Opening the list does not retry a failed load; the Retry button (samePage) does.
      onLoadItems={({ detail }) => (error && detail.samePage ? reload() : undefined)}
      disabled={disabled}
      statusType={loading ? 'loading' : error ? 'error' : 'finished'}
      loadingText="Loading workloads"
      errorText={error}
      recoveryText="Retry"
      filteringType={workloads.length >= FILTER_FROM ? 'auto' : 'none'}
      filteringPlaceholder="Find a workload"
      filteringAriaLabel="Find a workload"
      ariaLabel={ariaLabel}
      selectedAriaLabel="Selected"
      expandToViewport
    />
  );
}
