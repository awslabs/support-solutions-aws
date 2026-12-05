// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Multi-select for the accounts a pipeline run, chat question or dashboard view covers. Defaults to every accessible account.
//
// The list is filtered on the server (filteringType="manual"), never in the browser, because a user may reach 1,000 accounts:
// the options are "All accessible accounts", the organizations and their top organizational units (from the account summary,
// which holds only what the user may use), and at most 100 accounts that match the text typed (GET /accounts?q=).
import { useEffect, useMemo, useRef, useState } from 'react';
import Multiselect from '@cloudscape-design/components/multiselect';
import { friendlyNetworkMessage } from '../../lib/api';
import { MAX_SELECTORS, ORGANIZATION_WAITING_REASON, SELECT_ALL, accountLabel, isAccountId, organizationUsable, selectorLabel } from '../../lib/accounts';
import { fetchAccountsPage, fetchOus } from '../../lib/endpoints';
import { useAccountDirectory } from './AccountDirectory';

const I18N = { tokenLimitShowFewer: 'Show fewer accounts', tokenLimitShowMore: 'Show more accounts' };
// The server is asked 300 ms after the last keystroke. The Cloudscape input reports typed text after 200 ms of its own, so this
// component waits the rest.
export const SEARCH_DEBOUNCE_MS = 300;
export const INPUT_REPORT_DELAY_MS = 200;
export const SEARCH_LIMIT = 100;
const OU_OPTIONS_PER_ORGANIZATION = 20;
export const SELECTOR_LIMIT_REASON = `At most ${MAX_SELECTORS} entries. Remove one first, or choose All accessible accounts to replace the list.`;

const plural = (n, one, many) => (n === 1 ? one : many);
const accountsText = (n) => `${n} ${plural(n, 'account', 'accounts')}`;

const accountOption = (account) => ({
  value: account.id,
  label: accountLabel(account),
  description: account.isHub ? 'Account this stack runs in' : account.regions.join(', ') || undefined,
  disabled: account.status === 'disabled',
  disabledReason: account.status === 'disabled' ? 'This account is disabled.' : undefined,
  tags: account.status === 'error' ? ['Access error'] : account.status === 'pending_role' ? ['Pending role'] : undefined,
});

const matches = (text, ...fields) => {
  const needle = text.trim().toLowerCase();
  return !needle || fields.some((field) => String(field || '').toLowerCase().includes(needle));
};

export default function AccountSelector({ disabled = false }) {
  const { accounts, summary, selection, setSelection, loading, error, reload, lookup, lookupVersion, approver } = useAccountDirectory();
  const [text, setText] = useState('');
  const [search, setSearch] = useState({ text: '', accounts: [], status: 'finished', error: '' });
  const [trees, setTrees] = useState({});
  const [retries, setRetries] = useState(0);
  const requested = useRef(new Set());

  // Accounts matching the text, from the server after a pause in typing. Without text the first page (the sample) is used.
  useEffect(() => {
    const query = text.trim();
    if (!query) return undefined;
    let current = true;
    const controller = new AbortController();
    setSearch((previous) => ({ ...previous, status: 'loading', error: '' }));
    const timer = setTimeout(() => {
      Promise.resolve()
        .then(() => fetchAccountsPage({ q: query, limit: SEARCH_LIMIT, signal: controller.signal }))
        .then((page) => {
          if (current) setSearch({ text: query, accounts: page ? page.accounts : [], status: 'finished', error: '' });
        })
        .catch((err) => {
          if (current && !(err && err.name === 'AbortError')) setSearch({ text: query, accounts: [], status: 'error', error: friendlyNetworkMessage(err) });
        });
    }, Math.max(0, SEARCH_DEBOUNCE_MS - INPUT_REPORT_DELAY_MS));
    return () => {
      current = false;
      clearTimeout(timer);
      controller.abort();
    };
  }, [text, retries]);

  // Approvers can read the whole OU tree of an organization; it is fetched once for an organization when the text is not empty.
  useEffect(() => {
    if (!approver || !text.trim()) return;
    summary.organizations.forEach((org) => {
      if (requested.current.has(org.orgId)) return;
      requested.current.add(org.orgId);
      Promise.resolve()
        .then(() => fetchOus(org.orgId))
        .then((ous) => setTrees((previous) => ({ ...previous, [org.orgId]: Array.isArray(ous) ? ous : [] })))
        .catch(() => setTrees((previous) => ({ ...previous, [org.orgId]: [] })));
    });
  }, [approver, text, summary]);

  // Tokens of chosen account ids need their names; the directory looks them up once and caches them.
  const accountIdsChosen = selection.mode === 'some' ? selection.selectors.filter(isAccountId) : [];
  useEffect(() => {
    accountIdsChosen.forEach((id) => lookup(id));
  }, [accountIdsChosen.join(','), lookup]); // eslint-disable-line react-hooks/exhaustive-deps

  const labelOf = (selector) => selectorLabel(selector, { summary, lookup });

  const selectedOptions = useMemo(
    () => {
      if (selection.mode !== 'some') return [{ value: SELECT_ALL, label: labelOf(SELECT_ALL) }];
      return selection.selectors.map((selector) => ({ value: selector, label: labelOf(selector) }));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [selection, summary, lookup, lookupVersion, accounts]
  );

  const atLimit = selection.mode === 'some' && selection.selectors.length >= MAX_SELECTORS;
  const chosen = new Set(selectedOptions.map((option) => option.value));

  const options = useMemo(() => {
    const query = text.trim();
    // "All accessible accounts" replaces the whole list, so it stays available at the limit; the rest is greyed out with the reason.
    const limited = (option) =>
      atLimit && !option.disabled && !chosen.has(option.value) && option.value !== SELECT_ALL ? { ...option, disabled: true, disabledReason: SELECTOR_LIMIT_REASON } : option;
    // An organization with no active account (all waiting for the role, or disabled) cannot be asked about: the API refuses the request.
    const waiting = (option, org) => (organizationUsable(org) ? option : { ...option, disabled: true, disabledReason: ORGANIZATION_WAITING_REASON });
    const top = [];
    const groups = [];
    if (matches(query, 'all accessible accounts')) {
      top.push({ value: SELECT_ALL, label: 'All accessible accounts', description: 'Includes accounts that are added later' });
    }
    summary.organizations.forEach((org) => {
      const full = trees[org.orgId];
      const tops = org.ous.map((ou) => ({ ...ou }));
      const deeper = query && full ? full.filter((ou) => !tops.some((known) => known.ouId === ou.ouId)).map((ou) => ({ ouId: ou.ouId, name: ou.name, accounts: ou.accounts })) : [];
      const group = [];
      if (matches(query, org.alias, org.orgId)) group.push(waiting({ value: org.orgId, label: org.alias, description: `${org.orgId}, ${accountsText(org.accounts)}` }, org));
      [...tops, ...deeper]
        .filter((ou) => matches(query, ou.name, ou.ouId, org.alias))
        .slice(0, OU_OPTIONS_PER_ORGANIZATION)
        .forEach((ou) => group.push(waiting({ value: `${org.orgId}/${ou.ouId}`, label: `${org.alias} / ${ou.name}`, description: accountsText(ou.accounts) }, org)));
      if (group.length > 0) groups.push({ label: org.alias, options: group.map(limited) });
    });
    const accountSource = query ? (search.text === query ? search.accounts : []) : accounts;
    const accountOptions = accountSource.slice(0, SEARCH_LIMIT).map(accountOption);
    if (accountOptions.length > 0) groups.push({ label: 'Accounts', options: accountOptions.map(limited) });
    return [...top.map(limited), ...groups];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, summary, trees, search, accounts, atLimit, selection]);

  const searching = Boolean(text.trim()) && (search.text !== text.trim() || search.status === 'loading') && search.status !== 'error';
  const failed = Boolean(error) || (Boolean(text.trim()) && search.status === 'error');
  const statusType = loading || searching ? 'loading' : failed ? 'error' : 'finished';

  const handleChange = ({ detail }) => {
    const values = detail.selectedOptions.map((option) => option.value);
    const hadAll = selection.mode !== 'some';
    // Choosing "All accessible accounts" replaces the rest; choosing anything else while it is selected narrows the choice.
    if (values.includes(SELECT_ALL) && (hadAll ? values.length === 1 : true)) {
      setSelection([SELECT_ALL]);
      return;
    }
    setSelection(values.filter((value) => value !== SELECT_ALL));
  };

  return (
    <Multiselect
      options={options}
      selectedOptions={selectedOptions}
      onChange={handleChange}
      filteringType="manual"
      onLoadItems={({ detail }) => {
        if (typeof detail.filteringText === 'string') setText(detail.filteringText);
        // Choosing Retry asks again: the account list when it failed to load, otherwise the search.
        if (error) reload();
        else if (search.status === 'error') setRetries((count) => count + 1);
      }}
      filteringPlaceholder="Search by name, account ID or organization"
      filteringAriaLabel="Search accounts"
      filteringClearAriaLabel="Clear search"
      filteringResultsText={(matched) => `${matched} ${plural(matched, 'match', 'matches')}`}
      disabled={disabled}
      statusType={statusType}
      loadingText="Loading accounts"
      errorText={error || search.error}
      recoveryText="Retry"
      empty="No matching accounts"
      placeholder="Choose accounts"
      selectedAriaLabel="Selected"
      deselectAriaLabel={(option) => `Remove ${option.label}`}
      ariaLabel="Accounts"
      i18nStrings={I18N}
      tokenLimit={2}
      expandToViewport
    />
  );
}
