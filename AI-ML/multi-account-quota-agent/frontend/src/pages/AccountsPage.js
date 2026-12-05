// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Accounts: the registry of AWS accounts Multi-Account Quota Agent may read, individual accounts and whole AWS organizations. Approvers add,
// verify and remove accounts and manage organizations; everyone else sees the accounts they are allowed to use.
//
// An installation may hold 1,000 accounts, so the list is paged and filtered by the server and the page keeps at most a few
// hundred rows (see components/accounts/useAccountsListing.js).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import ContentLayout from '@cloudscape-design/components/content-layout';
import Grid from '@cloudscape-design/components/grid';
import Header from '@cloudscape-design/components/header';
import Modal from '@cloudscape-design/components/modal';
import Select from '@cloudscape-design/components/select';
import SpaceBetween from '@cloudscape-design/components/space-between';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Table from '@cloudscape-design/components/table';
import Tabs from '@cloudscape-design/components/tabs';
import TextFilter from '@cloudscape-design/components/text-filter';
import { useAccountDirectory } from '../components/accounts/AccountDirectory';
import AddAccountWizard from '../components/accounts/AddAccountWizard';
import AddOrganizationWizard from '../components/accounts/AddOrganizationWizard';
import AddTargetDialog from '../components/accounts/AddTargetDialog';
import OrganizationsPanel from '../components/accounts/OrganizationsPanel';
import useAccountsListing, { MAX_ROWS } from '../components/accounts/useAccountsListing';
import useOrganizations from '../components/accounts/useOrganizations';
import { TableEmptyState } from '../components/pipeline/ResultsTable';
import { HUB_ID, accountLabel, isOrgMember, statusLabel } from '../lib/accounts';
import { friendlyNetworkMessage } from '../lib/api';
import { fetchAccountsPage, fetchOus, removeAccount, verifyAccount } from '../lib/endpoints';
import { compareBy, formatDateTime, formatNumber, plural } from '../lib/format';

const STATUS_TYPES = { active: 'success', pending_role: 'pending', disabled: 'stopped', error: 'error' };

function AccountStatus({ account }) {
  return <StatusIndicator type={STATUS_TYPES[account.status] || 'pending'}>{statusLabel(account.status)}</StatusIndicator>;
}

export const ROLE_EXPLANATION =
  'In each account you add, a read-only IAM role named MultiAccountQuotaAgentSpokeRole lets this deployment read Service Quotas and CloudWatch usage. ' +
  'Reading CloudTrail events and running CloudWatch Logs Insights queries are optional parts of the role; they are off by default for accounts that an organization rolls out. ' +
  'The role trusts only this deployment\'s agent role and its scheduled scan role, requires a one-time external ID, and names the person who asked in the session, so CloudTrail in that account shows who used it.';

const ALL_ORGANIZATIONS = { value: '', label: 'All organizations' };
const ALL_OUS = { value: '', label: 'All organizational units' };
const ALL_STATUSES = { value: '', label: 'All statuses' };
const STATUS_OPTIONS = [
  ALL_STATUSES,
  { value: 'active', label: 'Active' },
  { value: 'pending_role', label: 'Pending role' },
  { value: 'disabled', label: 'Disabled' },
  { value: 'error', label: 'Error' },
];
const SELECT_I18N = { selectedAriaLabel: 'Selected' };
const OU_OPTION_LIMIT = 200;

// Approvers can deploy the role and sync; everyone else can only be told that the accounts cannot be used yet.
export const pendingRoleText = (n, alias, approver = true) => {
  const head = `${formatNumber(n)} ${plural(n, 'account')} in ${alias} ${plural(n, 'is', 'are')} waiting for the Multi-Account Quota Agent role`;
  return approver ? `${head}. Deploy the onboarding stack, then choose Sync.` : `${head} and cannot be used yet. Ask an approver.`;
};

/**
 * @param {boolean} approver Whether the signed-in user is in the quota-approvers group.
 * @param {Function} notify notify({ type, content }) shows a Flashbar item.
 */
export default function AccountsPage({ approver, notify }) {
  const directory = useAccountDirectory();
  const { summary, error, reload } = directory;
  const orgs = useOrganizations(approver);

  const [tab, setTab] = useState('accounts');
  const [dialog, setDialog] = useState(false);
  const [adding, setAdding] = useState(null);
  const [busy, setBusy] = useState({});
  const [removing, setRemoving] = useState(null);
  const [text, setText] = useState('');
  const [orgId, setOrgId] = useState('');
  const [ouId, setOuId] = useState('');
  const [status, setStatus] = useState('');
  const [tree, setTree] = useState([]);
  // Asks the Organizations tab to open the edit form of an organization that was typed into the Add dialog.
  const [editRequest, setEditRequest] = useState(null);
  const editCount = useRef(0);
  // Focus follows the wizard: into it when it opens, back to the Add button when it closes, and to the refresh button when the row that
  // held the focus (a removed account) is gone.
  const addButton = useRef(null);
  const wizardRegion = useRef(null);
  const refreshButton = useRef(null);
  const wasAdding = useRef(false);
  // Counts the removals that finished: each one asks for the focus on the refresh button once the page has been drawn without the dialog.
  const [removedCount, setRemovedCount] = useState(0);

  const listing = useAccountsListing({ q: text.trim(), orgId, ouId, status });
  const { refresh } = listing;
  const refreshAll = useCallback(async () => {
    refresh();
    await reload();
  }, [refresh, reload]);
  const refreshAfterOrganizationChange = useCallback(() => {
    refresh();
    reload();
  }, [refresh, reload]);

  useEffect(() => {
    if (adding) {
      if (wizardRegion.current) wizardRegion.current.focus();
    } else if (wasAdding.current && addButton.current) {
      addButton.current.focus();
    }
    wasAdding.current = Boolean(adding);
  }, [adding]);

  // The Remove button that opened the dialog is gone with its row, and the dialog gives the focus back to it when it closes. An effect runs
  // after that hand-back in the same or a later commit, so the refresh button keeps the focus whatever the order of the timers.
  useEffect(() => {
    if (removedCount > 0 && refreshButton.current) refreshButton.current.focus();
  }, [removedCount]);

  const markBusy = useCallback((id, value) => setBusy((previous) => ({ ...previous, [id]: value })), []);

  // The organizational units of the chosen organization: the whole tree for approvers, the top units of the summary for others.
  useEffect(() => {
    setOuId('');
    setTree([]);
    if (!orgId || !approver) return undefined;
    let current = true;
    Promise.resolve()
      .then(() => fetchOus(orgId))
      .then((ous) => {
        if (current && Array.isArray(ous)) setTree(ous);
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [orgId, approver]);

  const orgAlias = useMemo(() => new Map(summary.organizations.map((org) => [org.orgId, org.alias])), [summary]);
  const organizationOptions = useMemo(
    () => [ALL_ORGANIZATIONS, ...summary.organizations.map((org) => ({ value: org.orgId, label: org.alias, description: `${formatNumber(org.accounts)} ${plural(org.accounts, 'account')}` }))],
    [summary]
  );
  const ouOptions = useMemo(() => {
    const names = new Map(tree.map((ou) => [ou.ouId, ou.name]));
    const fromTree = tree.slice(0, OU_OPTION_LIMIT).map((ou) => ({
      value: ou.ouId,
      label: ou.name,
      description: `${ou.path.map((id) => names.get(id) || id).join(' / ')}, ${formatNumber(ou.accounts)} ${plural(ou.accounts, 'account')}`,
    }));
    const org = summary.organizations.find((candidate) => candidate.orgId === orgId);
    const fromSummary = org ? org.ous.map((ou) => ({ value: ou.ouId, label: ou.name, description: `${formatNumber(ou.accounts)} ${plural(ou.accounts, 'account')}` })) : [];
    return [ALL_OUS, ...(fromTree.length > 0 ? fromTree : fromSummary)];
  }, [tree, summary, orgId]);

  const handleVerify = useCallback(
    async (account) => {
      markBusy(account.id, 'verify');
      try {
        const result = await verifyAccount(account.id);
        notify({
          type: result.ok ? 'success' : 'error',
          content: result.ok ? `${account.alias} is reachable.` : `${account.alias} could not be reached.${result.message ? ` ${result.message}` : ''}`,
        });
        await refreshAll();
      } catch (err) {
        notify({ type: 'error', content: friendlyNetworkMessage(err) });
      } finally {
        markBusy(account.id, null);
      }
    },
    [markBusy, notify, refreshAll]
  );

  const confirmRemove = useCallback(async () => {
    const account = removing;
    if (!account) return;
    markBusy(account.id, 'remove');
    try {
      await removeAccount(account.id);
      notify({ type: 'success', content: `${account.alias} was removed. Multi-Account Quota Agent can no longer read it.` });
      setRemoving(null);
      await refreshAll();
      setRemovedCount((count) => count + 1);
    } catch (err) {
      notify({ type: 'error', content: friendlyNetworkMessage(err) });
    } finally {
      markBusy(account.id, null);
    }
  }, [markBusy, notify, refreshAll, removing]);

  // An organization manages its members: they are excluded or removed there. A member that left or whose account is closed
  // can be removed by hand, and so can a member of an organization that no longer exists.
  const managedBy = useCallback(
    (account) => {
      if (!isOrgMember(account) || ['LEFT', 'CLOSED'].includes(account.orgState)) return '';
      if (orgs.organizations.length > 0 || orgs.enabled) {
        if (!orgs.organizations.some((org) => org.orgId === account.orgId)) return '';
      }
      return orgAlias.get(account.orgId) || account.orgId;
    },
    [orgAlias, orgs.organizations, orgs.enabled]
  );

  const columns = useMemo(() => {
    const base = [
      { id: 'alias', header: 'Account', cell: (account) => account.alias, isRowHeader: true, sortingComparator: compareBy((account) => account.alias), minWidth: 160 },
      { id: 'id', header: 'Account ID', cell: (account) => (account.id === HUB_ID ? '-' : account.id), minWidth: 130 },
      { id: 'organization', header: 'Organization', cell: (account) => (account.orgId ? orgAlias.get(account.orgId) || account.orgId : '-'), minWidth: 150 },
      { id: 'status', header: 'Status', cell: (account) => <AccountStatus account={account} />, minWidth: 120 },
      { id: 'regions', header: 'Regions', cell: (account) => (account.regions.length > 0 ? account.regions.join(', ') : 'Default Region'), minWidth: 160 },
      { id: 'verified', header: 'Last verified', cell: (account) => (account.isHub ? 'Not needed' : formatDateTime(account.lastVerifiedAt)), minWidth: 170 },
    ];
    if (!approver) return base;
    return [
      ...base,
      {
        id: 'actions',
        header: 'Actions',
        minWidth: 190,
        cell: (account) => {
          if (account.isHub) return '-';
          const managed = managedBy(account);
          return (
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="inline-link"
                loading={busy[account.id] === 'verify'}
                disabled={Boolean(busy[account.id])}
                ariaLabel={`Verify ${account.alias}`}
                onClick={() => handleVerify(account)}
              >
                Verify
              </Button>
              <Button
                variant="inline-link"
                disabled={Boolean(busy[account.id]) || Boolean(managed)}
                disabledReason={managed ? `Managed by organization ${managed}` : undefined}
                ariaLabel={`Remove ${account.alias}`}
                onClick={() => setRemoving(account)}
              >
                Remove
              </Button>
            </SpaceBetween>
          );
        },
      },
    ];
  }, [approver, busy, handleVerify, managedBy, orgAlias]);

  const failed = listing.rows.filter((account) => account.status === 'error' && account.lastError);
  const filtering = Boolean(text.trim() || orgId || ouId || status);
  // The summary counts only the accounts the user may use, so this names no organization or count that the user cannot see.
  const waiting = summary.organizations.filter((org) => org.byStatus.pendingRole > 0);

  // An id that is already registered is never put through the Add wizard: registering it again would replace its configuration
  // (alias, scope, groups, rules) with the blank form. The user is taken to the existing entry instead.
  const registeredOrganization = async (id) => {
    const known = orgs.organizations.find((organization) => organization.orgId === id);
    if (known || (!orgs.loading && !orgs.error)) return known || null;
    // The list is not there yet (still loading, or it failed): ask again before deciding.
    const loaded = await orgs.reload();
    return (loaded && Array.isArray(loaded.organizations) ? loaded.organizations : []).find((organization) => organization.orgId === id) || null;
  };

  const registeredAccount = async (id) => {
    const inSample = directory.accounts.find((account) => account.id === id);
    if (inSample) return inSample;
    try {
      const page = await fetchAccountsPage({ q: id, limit: 5 });
      return (page && Array.isArray(page.accounts) ? page.accounts : []).find((account) => account.id === id) || null;
    } catch {
      // The check could not be made. The wizard still tells the user when the API reports that the account existed.
      return null;
    }
  };

  const startAdding = async ({ kind, id }) => {
    setDialog(false);
    if (kind === 'organization') {
      const existing = await registeredOrganization(id);
      setTab('organizations');
      if (existing) {
        setEditRequest({ orgId: id, nonce: ++editCount.current });
        notify({ type: 'info', content: `${existing.alias} is already registered. Its settings are open for editing.` });
        return;
      }
    } else {
      const existing = await registeredAccount(id);
      if (existing) {
        setTab('accounts');
        setText(id);
        notify({ type: 'info', content: `${accountLabel(existing)} is already registered. It is shown in the list.` });
        return;
      }
    }
    setAdding({ kind, id });
  };

  const accountsTab = (
    <SpaceBetween size="l">
      {waiting.length > 0 && (
        <Alert type="warning" header="Accounts are waiting for the role" statusIconAriaLabel="Warning">
          <SpaceBetween size="xxs">
            {waiting.map((org) => (
              <Box key={org.orgId} color="inherit">
                {pendingRoleText(org.byStatus.pendingRole, org.alias, approver)}
              </Box>
            ))}
          </SpaceBetween>
        </Alert>
      )}
      {failed.length > 0 && (
        <Alert type="warning" header="Some accounts could not be reached" statusIconAriaLabel="Warning">
          <SpaceBetween size="xxs">
            {failed.slice(0, 20).map((account) => (
              <Box key={account.id} color="inherit">{`${account.alias}: ${account.lastError}`}</Box>
            ))}
            {failed.length > 20 && <Box color="inherit">{`and ${failed.length - 20} more. Filter by status Error to see them all.`}</Box>}
          </SpaceBetween>
        </Alert>
      )}
      {Boolean(listing.error) && (
        <Alert type="error" header="The account list could not be loaded" action={<Button onClick={listing.refresh}>Retry</Button>} statusIconAriaLabel="Error">
          {listing.error}
        </Alert>
      )}
      <Container>
        <Table
          variant="embedded"
          loading={listing.loading && listing.rows.length === 0}
          loadingText="Loading accounts"
          items={listing.rows}
          trackBy="id"
          columnDefinitions={columns}
          wrapLines
          ariaLabels={{ tableLabel: 'Registered accounts' }}
          filter={
            <Grid gridDefinition={[{ colspan: { default: 12, xs: 6, s: 4 } }, { colspan: { default: 12, xs: 6, s: 3 } }, { colspan: { default: 12, xs: 6, s: 3 } }, { colspan: { default: 12, xs: 6, s: 2 } }]}>
              <TextFilter
                filteringText={text}
                filteringPlaceholder="Search by name or account ID"
                filteringAriaLabel="Search accounts"
                filteringClearAriaLabel="Clear search"
                onChange={({ detail }) => setText(detail.filteringText)}
              />
              <Select
                selectedOption={organizationOptions.find((option) => option.value === orgId) || ALL_ORGANIZATIONS}
                options={organizationOptions}
                onChange={({ detail }) => setOrgId(detail.selectedOption.value)}
                ariaLabel="Organization"
                filteringType="auto"
                filteringAriaLabel="Search organizations"
                i18nStrings={SELECT_I18N}
              />
              <Select
                selectedOption={ouOptions.find((option) => option.value === ouId) || ALL_OUS}
                options={ouOptions}
                onChange={({ detail }) => setOuId(detail.selectedOption.value)}
                disabled={!orgId}
                ariaLabel="Organizational unit"
                filteringType="auto"
                filteringAriaLabel="Search organizational units"
                i18nStrings={SELECT_I18N}
              />
              <Select
                selectedOption={STATUS_OPTIONS.find((option) => option.value === status) || ALL_STATUSES}
                options={STATUS_OPTIONS}
                onChange={({ detail }) => setStatus(detail.selectedOption.value)}
                ariaLabel="Status"
                i18nStrings={SELECT_I18N}
              />
            </Grid>
          }
          header={
            <Header
              variant="h2"
              counter={`(${formatNumber(listing.total)})`}
              actions={<Button ref={refreshButton} iconName="refresh" ariaLabel="Refresh accounts" onClick={refreshAll} loading={listing.loading} />}
            >
              Registered accounts
            </Header>
          }
          footer={
            listing.rows.length > 0 ? (
              <SpaceBetween direction="horizontal" size="s" alignItems="center">
                <Box color="text-body-secondary">{`Showing ${formatNumber(listing.rows.length)} of ${formatNumber(listing.total)}`}</Box>
                {listing.canLoadMore && (
                  <Button onClick={listing.loadMore} loading={listing.loadingMore} loadingText="Loading">
                    Load more
                  </Button>
                )}
                {listing.capped && (
                  <Box color="text-body-secondary">{`The table shows at most ${formatNumber(MAX_ROWS)} accounts. Narrow the search or the filters to see the rest.`}</Box>
                )}
              </SpaceBetween>
            ) : undefined
          }
          empty={
            filtering ? (
              <TableEmptyState title="No accounts match" body="Change the search or the filters." />
            ) : (
              <TableEmptyState title="No accounts" body="No account is available to you yet." />
            )
          }
        />
      </Container>
    </SpaceBetween>
  );

  const organizationsTab = <OrganizationsPanel orgs={orgs} notify={notify} onAccountsChanged={refreshAfterOrganizationChange} editRequest={editRequest} />;

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description="The AWS accounts Multi-Account Quota Agent can read: individual accounts and whole AWS organizations."
          actions={
            approver && !adding ? (
              <Button ref={addButton} variant="primary" iconName="add-plus" onClick={() => setDialog(true)}>
                Add account or organization
              </Button>
            ) : undefined
          }
        >
          Accounts
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Alert type="info" header="How an account is connected">
          {ROLE_EXPLANATION}
        </Alert>

        {!approver && (
          <Alert type="info">You can see the accounts you are allowed to use. Members of the quota-approvers group add, verify and remove accounts and organizations.</Alert>
        )}

        {Boolean(error) && !listing.error && (
          <Alert type="error" header="The account list could not be loaded" action={<Button onClick={reload}>Retry</Button>} statusIconAriaLabel="Error">
            {error}
          </Alert>
        )}

        {approver && adding && (
          <div ref={wizardRegion} tabIndex={-1} role="region" aria-label={adding.kind === 'account' ? 'Add account' : 'Add organization'}>
            {adding.kind === 'account' ? (
              <AddAccountWizard
                initialAccountId={adding.id}
                notify={notify}
                onClose={() => setAdding(null)}
                onRegistered={refreshAll}
                onVerified={refreshAll}
              />
            ) : (
              <AddOrganizationWizard
                orgId={adding.id}
                notify={notify}
                onClose={() => {
                  setAdding(null);
                  refreshAll();
                }}
                onChanged={(organization) => {
                  orgs.replace(organization);
                }}
              />
            )}
          </div>
        )}

        {approver ? (
          <Tabs
            activeTabId={tab}
            onChange={({ detail }) => setTab(detail.activeTabId)}
            tabs={[
              { id: 'accounts', label: 'Accounts', content: accountsTab },
              { id: 'organizations', label: 'Organizations', content: organizationsTab },
            ]}
          />
        ) : (
          accountsTab
        )}
      </SpaceBetween>

      <AddTargetDialog
        visible={dialog}
        onDismiss={() => setDialog(false)}
        onContinue={startAdding}
        organizationsEnabled={orgs.loading || orgs.error ? null : orgs.enabled}
      />

      <Modal
        visible={Boolean(removing)}
        onDismiss={() => setRemoving(null)}
        header={`Remove ${removing ? removing.alias : 'account'}?`}
        closeAriaLabel="Close"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setRemoving(null)}>
                Cancel
              </Button>
              <Button variant="primary" loading={removing ? busy[removing.id] === 'remove' : false} onClick={confirmRemove}>
                Remove
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        Multi-Account Quota Agent will stop reading this account. The external ID stored for it is deleted, unless an organization shares that ID with its other
        accounts. The IAM role in the account is not touched; delete its CloudFormation stack there to remove it.
      </Modal>
    </ContentLayout>
  );
}
