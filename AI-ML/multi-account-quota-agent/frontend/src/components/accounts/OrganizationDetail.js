// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The detail of one organization: the progress of its sync (announced politely), the counts, the alerts that need an approver's
// decision (held departures, group changes that would widen access, the first import), the scope and the OU rules.
import { useEffect, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { departuresHeld, dryRunSummary, importCount, isSyncActive, syncState } from '../../lib/accounts';
import { fetchOus } from '../../lib/endpoints';
import { formatDateTime, formatNumber, plural } from '../../lib/format';
import { OuRulesTable } from './OuRulesEditor';
import SyncChip from './SyncChip';
import { SYNC_TIMEOUT_TEXT } from './useOrgSync';

function Value({ label, children }) {
  return (
    <SpaceBetween size="xxxs">
      <Box variant="awsui-key-label">{label}</Box>
      <div>{children}</div>
    </SpaceBetween>
  );
}

const list = (items, empty) => (items.length > 0 ? items.join(', ') : empty);

export const heldGroupsText = (n) =>
  `${n} ${plural(n, 'account')} moved to an OU, or the OU rules changed, so that ${plural(n, 'it', 'they')} would gain access for more groups. Review the OU rules, then choose Sync and apply group changes.`;

/**
 * @param {object} organization The normalized organization.
 * @param {object} sync The state and actions of useOrgSync for this organization.
 */
export default function OrganizationDetail({ organization, sync, approverActions = true }) {
  const [ous, setOus] = useState([]);
  const state = syncState(organization);
  const { counts, sync: status, scope, defaults, discovery } = organization;
  const active = isSyncActive(organization);
  const heldDepartures = departuresHeld(organization);
  const firstImport = !status.importConfirmed && (state === 'not_imported' || state === 'ok' || state === 'partial');
  const progress = status.status ? `Sync ${status.status}${active && status.phase ? `: ${status.phase}` : ''}` : 'No sync has run yet';

  // Names for the rules and the include list; failing to read the tree only leaves the ids.
  useEffect(() => {
    let current = true;
    Promise.resolve()
      .then(() => fetchOus(organization.orgId))
      .then((tree) => {
        if (current && Array.isArray(tree)) setOus(tree);
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [organization.orgId, status.syncId]);

  return (
    <Container header={<Header variant="h2" description={`Organization ${organization.orgId}`}>{organization.alias}</Header>}>
      <SpaceBetween size="l">
        <div aria-live="polite">
          <Box variant="h3">{progress}</Box>
        </div>
        {sync.timedOut && (
          <Alert type="warning" statusIconAriaLabel="Warning">
            {SYNC_TIMEOUT_TEXT}
          </Alert>
        )}
        {Boolean(sync.error) && (
          <Alert
            type={sync.pollFailed ? 'warning' : 'error'}
            header={sync.pollFailed ? 'The progress of the sync could not be read' : undefined}
            statusIconAriaLabel={sync.pollFailed ? 'Warning' : 'Error'}
            action={sync.pollFailed ? <Button onClick={sync.retryPolling}>Retry</Button> : undefined}
          >
            {sync.error}
          </Alert>
        )}
        {Boolean(sync.notice) && (
          <Alert type="info" statusIconAriaLabel="Info">
            {sync.notice}
          </Alert>
        )}
        {(state === 'error' || state === 'interrupted') && (
          <Alert type="error" header={state === 'error' ? 'The last sync failed' : 'The last sync was interrupted'} statusIconAriaLabel="Error">
            {status.error || 'Choose Sync to run it again.'}
          </Alert>
        )}

        {firstImport && !active && (
          <Alert
            type="info"
            header="The accounts are not imported yet"
            statusIconAriaLabel="Info"
            action={
              approverActions && (
                <Button variant="primary" disabled={importCount(organization) === 0} loading={sync.starting} onClick={() => sync.start({ import: true })}>
                  {`Import ${formatNumber(importCount(organization))} ${plural(importCount(organization), 'account')}`}
                </Button>
              )
            }
          >
            {dryRunSummary(organization)}
          </Alert>
        )}

        {heldDepartures && !active && (
          <Alert
            type="warning"
            header="Departures held back"
            statusIconAriaLabel="Warning"
            action={
              approverActions && (
                <Button loading={sync.starting} onClick={() => sync.start({ confirmDepartures: true })}>
                  Sync and confirm departures
                </Button>
              )
            }
          >
            {status.error ||
              `${formatNumber(counts.departuresHeld)} ${plural(counts.departuresHeld, 'account')} no longer ${plural(counts.departuresHeld, 'appears', 'appear')} in the organization listing. The departures are held back until you confirm them.`}
          </Alert>
        )}

        {counts.groupsWideningHeld > 0 && (
          <Alert
            type="warning"
            header="Group changes held back"
            statusIconAriaLabel="Warning"
            action={
              approverActions && (
                <Button loading={sync.starting} disabled={active} onClick={() => sync.start({ confirmGroupWidening: true })}>
                  Sync and apply group changes
                </Button>
              )
            }
          >
            {heldGroupsText(counts.groupsWideningHeld)}
          </Alert>
        )}

        <ColumnLayout columns={4} variant="text-grid">
          <Value label="Last sync">
            <SpaceBetween size="xxs">
              <SyncChip organization={organization} />
              <Box variant="small" color="text-body-secondary">
                {status.finishedAt ? formatDateTime(status.finishedAt) : 'Not finished'}
              </Box>
            </SpaceBetween>
          </Value>
          <Value label="Accounts in scope">{formatNumber(counts.inScope)}</Value>
          <Value label="Imported">{formatNumber(counts.imported)}</Value>
          <Value label="Active">{formatNumber(counts.active)}</Value>
          <Value label="Pending role">{formatNumber(counts.pendingRole)}</Value>
          <Value label="Disabled">{formatNumber(counts.disabled)}</Value>
          <Value label="Error">{formatNumber(counts.error)}</Value>
          <Value label="Left the organization">{formatNumber(counts.departed)}</Value>
          <Value label="Excluded">{formatNumber(counts.excluded)}</Value>
          <Value label="Organizational units">{formatNumber(counts.ous)}</Value>
          <Value label="Listed in the organization">{formatNumber(counts.listed)}</Value>
          <Value label="Scheduled sync">{status.enabled ? 'On' : 'Off'}</Value>
        </ColumnLayout>

        <ColumnLayout columns={3} variant="text-grid">
          <Value label="Organization read from">
            {discovery.kind === 'hub' ? 'This account' : discovery.accountId || '-'}
            {discovery.isManagementAccount === true ? ' (management account)' : discovery.isManagementAccount === false ? ' (delegated administrator)' : ''}
          </Value>
          <Value label="Included organizational units">{list(scope.includeOuIds.map((id) => (id === '*' ? 'The whole organization' : id)), 'None')}</Value>
          <Value label="Excluded organizational units">{list(scope.excludeOuIds, 'None')}</Value>
          <Value label="Excluded accounts">{list(scope.excludeAccountIds, 'None')}</Value>
          <Value label="Management account">{scope.includeManagementAccount ? 'Included' : 'Not included'}</Value>
          <Value label="Default Regions">{list(defaults.regions, 'This deployment\'s Region')}</Value>
          <Value label="Default groups">{list(defaults.allowedGroups, 'Approvers only')}</Value>
        </ColumnLayout>

        <OuRulesTable rules={organization.rules} ous={ous} />
      </SpaceBetween>
    </Container>
  );
}
