// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The Organizations tab (approvers only): the registered organizations, what each sync did, and the actions on them. The table
// is short (an installation holds at most 10 organizations); the selected organization opens in a detail container below.
import { useCallback, useEffect, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Table from '@cloudscape-design/components/table';
import { isSyncActive } from '../../lib/accounts';
import { friendlyNetworkMessage } from '../../lib/api';
import { removeOrganization, verifyOrganization } from '../../lib/endpoints';
import { compareBy, formatDateTime, formatNumber, plural } from '../../lib/format';
import { TableEmptyState } from '../pipeline/ResultsTable';
import OrganizationDetail from './OrganizationDetail';
import OrganizationEditForm from './OrganizationEditForm';
import RemoveOrganizationModal from './RemoveOrganizationModal';
import SyncChip from './SyncChip';
import useBackgroundOrgSync from './useBackgroundOrgSync';
import useOrgSync from './useOrgSync';

export const ORGANIZATIONS_OFF_BODY = 'Set the stack parameter AllowedOrganizationIds to the organization ID and update the stack (docs/IMPLEMENTATION_GUIDE.md, section 4).';

/**
 * @param {object} orgs The state of useOrganizations: organizations, enabled, limit, loading, error, reload, replace.
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 * @param {Function} onAccountsChanged Called after a sync, a removal or an edit changed the accounts, so the lists can refresh.
 * @param {{orgId: string, nonce: number}|null} editRequest Opens the edit form of an organization when it changes.
 */
export default function OrganizationsPanel({ orgs, notify, onAccountsChanged, editRequest = null }) {
  const { organizations, enabled, loading, error, reload, replace } = orgs;
  const [selectedId, setSelectedId] = useState('');
  const [editing, setEditing] = useState(null);
  const [removing, setRemoving] = useState(null);
  const [busy, setBusy] = useState({});

  const selected = organizations.find((org) => org.orgId === selectedId) || null;
  // The Add dialog found that the organization is registered already: show it and open its edit form.
  useEffect(() => {
    if (!editRequest) return;
    setSelectedId(editRequest.orgId);
    setEditing(editRequest.orgId);
  }, [editRequest]);
  useEffect(() => {
    if (!selected && organizations.length > 0) setSelectedId(organizations[0].orgId);
  }, [selected, organizations]);

  // A newer copy of the organization arrives while a sync runs; when it finishes the accounts have changed too, also for a
  // sync that was already running when the page opened.
  const wasActive = useRef(false);
  if (selected && isSyncActive(selected)) wasActive.current = true;
  const changed = useCallback(
    (latest) => {
      replace(latest);
      if (wasActive.current && !isSyncActive(latest)) onAccountsChanged();
      wasActive.current = isSyncActive(latest);
    },
    [replace, onAccountsChanged, wasActive]
  );
  const sync = useOrgSync(selected, changed);
  // A sync started on another row is still followed after the selection moved on.
  useBackgroundOrgSync(organizations, selectedId, replace, onAccountsChanged);

  const markBusy = (id, value) => setBusy((previous) => ({ ...previous, [id]: value }));

  const runSync = (org) => {
    setSelectedId(org.orgId);
    wasActive.current = true;
    sync.start(org.sync.importConfirmed ? {} : { import: false }, org.orgId);
  };

  const verify = async (org) => {
    markBusy(org.orgId, 'verify');
    try {
      const result = await verifyOrganization(org.orgId);
      if (result.organization) replace(result.organization);
      const ok = result.verify && result.verify.ok;
      notify({
        type: ok ? 'success' : 'error',
        content: ok
          ? `${org.alias} can be read.`
          : `${org.alias} could not be read.${result.verify && result.verify.message ? ` ${result.verify.message}` : ''}`,
      });
    } catch (err) {
      notify({ type: 'error', content: friendlyNetworkMessage(err) });
    } finally {
      markBusy(org.orgId, null);
    }
  };

  const confirmRemove = async (members) => {
    const org = removing;
    if (!org) return;
    markBusy(org.orgId, 'remove');
    try {
      const result = await removeOrganization(org.orgId, members);
      const affected = `${formatNumber(result.membersAffected)} ${plural(result.membersAffected, 'account')} ${result.members === 'remove' ? 'removed' : 'disabled'}`;
      notify({
        type: 'success',
        content: `${org.alias} was removed. ${affected}.${result.externalIdRetained ? ' The external ID was kept because an account converted from this organization still uses it.' : ''}`,
      });
      setRemoving(null);
      if (selectedId === org.orgId) setSelectedId('');
      await reload();
      onAccountsChanged();
    } catch (err) {
      notify({ type: 'error', content: friendlyNetworkMessage(err) });
    } finally {
      markBusy(org.orgId, null);
    }
  };

  const columns = [
    { id: 'alias', header: 'Alias', cell: (org) => org.alias, isRowHeader: true, sortingComparator: compareBy((org) => org.alias), minWidth: 140 },
    { id: 'orgId', header: 'Organization ID', cell: (org) => org.orgId, minWidth: 160 },
    {
      id: 'accounts',
      header: 'Accounts',
      cell: (org) => `${formatNumber(org.counts.active)} active, ${formatNumber(org.counts.pendingRole)} pending`,
      minWidth: 170,
    },
    {
      id: 'sync',
      header: 'Last sync',
      cell: (org) => (
        <SpaceBetween size="xxs">
          <SyncChip organization={org} />
          {Boolean(org.sync.finishedAt) && (
            <Box variant="small" color="text-body-secondary">
              {formatDateTime(org.sync.finishedAt)}
            </Box>
          )}
        </SpaceBetween>
      ),
      minWidth: 170,
    },
    {
      id: 'discovery',
      header: 'Discovery',
      cell: (org) => (org.discovery.kind === 'hub' ? 'This account' : org.discovery.accountId || '-'),
      minWidth: 130,
    },
    {
      id: 'actions',
      header: 'Actions',
      minWidth: 330,
      cell: (org) => {
        const working = Boolean(busy[org.orgId]) || isSyncActive(org);
        return (
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="inline-link" disabled={working} loading={sync.starting && selectedId === org.orgId} ariaLabel={`${org.sync.importConfirmed ? 'Sync' : 'Check accounts of'} ${org.alias}`} onClick={() => runSync(org)}>
              {org.sync.importConfirmed ? 'Sync' : 'Check accounts'}
            </Button>
            <Button variant="inline-link" disabled={Boolean(busy[org.orgId])} loading={busy[org.orgId] === 'verify'} ariaLabel={`Verify ${org.alias}`} onClick={() => verify(org)}>
              Verify
            </Button>
            <Button variant="inline-link" disabled={Boolean(busy[org.orgId])} ariaLabel={`Edit ${org.alias}`} onClick={() => { setSelectedId(org.orgId); setEditing(org.orgId); }}>
              Edit
            </Button>
            <Button variant="inline-link" disabled={Boolean(busy[org.orgId])} ariaLabel={`Remove ${org.alias}`} onClick={() => setRemoving(org)}>
              Remove
            </Button>
          </SpaceBetween>
        );
      },
    },
  ];

  const editedOrganization = editing ? organizations.find((org) => org.orgId === editing) : null;

  return (
    <SpaceBetween size="l">
      {Boolean(error) && (
        <Alert type="error" header="The organizations could not be loaded" action={<Button onClick={reload}>Retry</Button>} statusIconAriaLabel="Error">
          {error}
        </Alert>
      )}
      {!enabled && !loading && !error && (
        <Alert type="info" header="Organization onboarding is off" statusIconAriaLabel="Info">
          {ORGANIZATIONS_OFF_BODY}
        </Alert>
      )}
      <Table
        variant="embedded"
        loading={loading && organizations.length === 0}
        loadingText="Loading organizations"
        items={organizations}
        trackBy="orgId"
        columnDefinitions={columns}
        selectionType="single"
        selectedItems={selected ? [selected] : []}
        onSelectionChange={({ detail }) => setSelectedId(detail.selectedItems[0] ? detail.selectedItems[0].orgId : '')}
        wrapLines
        ariaLabels={{
          tableLabel: 'Registered organizations',
          selectionGroupLabel: 'Organization selection',
          itemSelectionLabel: (_, item) => `Select ${item.alias}`,
        }}
        header={
          <Header variant="h2" counter={`(${organizations.length}/${orgs.limit})`} actions={<Button iconName="refresh" ariaLabel="Refresh organizations" onClick={reload} loading={loading} />}>
            Registered organizations
          </Header>
        }
        empty={
          <TableEmptyState
            title="No organizations"
            body={enabled ? 'Choose Add account or organization and enter an organization ID that starts with o-.' : ORGANIZATIONS_OFF_BODY}
          />
        }
      />
      {editedOrganization ? (
        <OrganizationEditForm
          key={editedOrganization.orgId}
          organization={editedOrganization}
          onCancel={() => setEditing(null)}
          onSaved={(result) => {
            replace(result.organization);
            setEditing(null);
            notify({
              type: 'success',
              content: result.syncRecommended
                ? `${editedOrganization.alias} was saved. Choose Sync to apply the change to the imported accounts.`
                : `${editedOrganization.alias} was saved.`,
            });
          }}
        />
      ) : (
        selected && <OrganizationDetail organization={selected} sync={sync} />
      )}
      <RemoveOrganizationModal organization={removing} busy={removing ? busy[removing.orgId] === 'remove' : false} onConfirm={confirmRemove} onDismiss={() => setRemoving(null)} />
    </SpaceBetween>
  );
}
