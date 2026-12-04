// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Detected quotas: a chart of the highest utilization plus a table of every quota found by the Detect step.
import { useMemo } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { accountIndex, quotaAccountLabel, spansSeveralAccounts } from '../../lib/accounts';
import {
  STEP_DESCRIPTIONS,
  compareBy,
  formatNumber,
  formatPct,
  isNumber,
  plural,
  quotaStatusLabel,
  quotaStatusRank,
} from '../../lib/format';
import QuotaUtilizationChart, { plottedQuotas } from '../shared/QuotaUtilizationChart';
import { QuotaStatusIndicator } from '../shared/StatusIndicators';
import useStatusColors from '../shared/useStatusColors';
import ResultsTable, { TableEmptyState } from './ResultsTable';
import { withRowIds } from './pipelineHelpers';

// minWidth keeps a status label or a header from breaking inside a word when the table is tight.
const COLUMNS = [
  { id: 'service', header: 'Service', cell: (quota) => quota.service, sortingField: 'service', minWidth: 160 },
  { id: 'quota', header: 'Quota', cell: (quota) => quota.quota_name, sortingField: 'quota_name', isRowHeader: true, minWidth: 240 },
  { id: 'usage', header: 'Usage', cell: (quota) => formatNumber(quota.current_usage), sortingField: 'current_usage', minWidth: 100 },
  { id: 'limit', header: 'Limit', cell: (quota) => formatNumber(quota.limit), sortingField: 'limit', minWidth: 100 },
  { id: 'utilization', header: 'Utilization', cell: (quota) => formatPct(quota.utilization_pct), sortingField: 'utilization_pct', minWidth: 125 },
  {
    id: 'status',
    header: 'Status',
    cell: (quota) => <QuotaStatusIndicator status={quota.status} />,
    sortingComparator: compareBy((quota) => quotaStatusRank(quota.status)),
    minWidth: 130,
  },
  {
    id: 'adjustable',
    header: 'Adjustable',
    cell: (quota) => (quota.adjustable ? 'Yes' : 'No'),
    sortingComparator: compareBy((quota) => Number(Boolean(quota.adjustable))),
    minWidth: 125,
  },
];
const UTILIZATION_COLUMN = COLUMNS[4];
// Shown only when the quotas come from more than one account.
const ACCOUNT_COLUMN = { id: 'account', header: 'Account', cell: (quota) => quota.accountLabel, sortingField: 'accountLabel', minWidth: 170 };
const COLUMNS_WITH_ACCOUNT = [ACCOUNT_COLUMN, ...COLUMNS];

// The filter searches what the user sees, so the status word is a field of its own.
const FILTER_FIELDS = ['service', 'quota_name', 'quota_code', 'statusLabel', 'accountLabel'];

/**
 * @param {object} detect The Detect step: { quotas, quotas_found, ... }. Failed and skipped steps are handled by the caller.
 * @param {number} [threshold] threshold_pct the run used, for the empty message.
 * @param {object[]|Map} [accounts] The account registry (an array, or a Map from id to account), for aliases.
 */
export default function DetectedQuotas({ detect, threshold, accounts = [] }) {
  const quotas = useMemo(() => (detect && Array.isArray(detect.quotas) ? detect.quotas : []), [detect]);
  // One lookup table for the whole run, so a quota costs a constant lookup however many accounts the registry holds.
  const index = useMemo(() => accountIndex(accounts), [accounts]);
  const multiAccount = useMemo(() => spansSeveralAccounts(quotas, index), [quotas, index]);
  const rows = useMemo(
    () =>
      withRowIds(
        quotas.map((quota) => ({
          ...quota,
          statusLabel: quotaStatusLabel(quota.status),
          accountLabel: quotaAccountLabel(quota, index),
        }))
      ),
    [quotas, index]
  );
  const plotted = useMemo(() => plottedQuotas(quotas).length, [quotas]);
  const { colors, probe } = useStatusColors();

  return (
    <Container header={<Header variant="h2" counter={`(${rows.length})`} description={STEP_DESCRIPTIONS.detect}>Detected quotas</Header>}>
      {rows.length === 0 ? (
        <TableEmptyState
          title="No quotas found"
          body={
            isNumber(threshold) && threshold > 0
              ? `No quota reached ${formatPct(threshold)} utilization. Lower the threshold and run again.`
              : 'No quota reported usage for the selected services. Check the services and run again.'
          }
        />
      ) : (
        <SpaceBetween size="l">
          {plotted > 0 && (
            <SpaceBetween size="s">
              <Header
                variant="h3"
                description={`Showing the ${plotted} ${plural(plotted, 'quota')} with the highest utilization. Reference lines mark 80 and 95 percent.`}
              >
                Highest utilization
              </Header>
              <QuotaUtilizationChart quotas={quotas} statusColors={colors} />
            </SpaceBetween>
          )}
          <ResultsTable
            title="All detected quotas"
            headingVariant="h3"
            variant="embedded"
            items={rows}
            columnDefinitions={multiAccount ? COLUMNS_WITH_ACCOUNT : COLUMNS}
            ariaLabel="Detected quotas"
            defaultSortColumn={UTILIZATION_COLUMN}
            defaultSortDescending
            filterFields={FILTER_FIELDS}
            filterLabel="Filter detected quotas"
            filterPlaceholder="Find quotas"
            emptyTitle="No quotas found"
          />
        </SpaceBetween>
      )}
      {probe}
    </Container>
  );
}
