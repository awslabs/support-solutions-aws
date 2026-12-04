// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The accounts the signed-in user may use, and which of them are selected for pipeline runs, chat and the dashboard.
// The selection is remembered per user in localStorage. The hub account is always in the list, so a deployment without
// spoke accounts behaves as it did before accounts existed.
//
// With organizations a user may reach 1,000 accounts, so this state never holds them all: `accounts` is a SAMPLE (the first
// page of the registry, at most 100, hub first), `summary` counts the accessible accounts by organization and OU, and a
// selection is a list of selectors (an account id, self, an organization id or an OU path, or '*' for everything) that the API
// expands. Code that needs the accounts a selection stands for asks the API (resolveSelectors) and never expands it here.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { friendlyNetworkMessage } from '../../lib/api';
import {
  isAccountId,
  isSelector,
  isSelectionRefusalError,
  loadSelection,
  normalizeSelectionNote,
  requestSelectors,
  resolveSelection,
  saveSelection,
  selectionFromSelectors,
  selectorLabel,
  splitSelectors,
} from '../../lib/accounts';
import { isApprover } from '../../lib/auth';
import { fetchAccountSummary, fetchAccountsPage, fetchAccounts, resolveSelectors } from '../../lib/endpoints';

// The interactive cap of a run or a question; the API uses the first accounts that a selection matches.
export const INTERACTIVE_ACCOUNT_CAP = 25;
// The most account ids resolveSelectors is asked for when the dashboard filters by the selection.
const EXPAND_LIMIT = 1000;

export const EMPTY_SUMMARY = Object.freeze({ total: 0, standalone: 0, organizations: Object.freeze([]) });

const DEFAULT_VALUE = {
  accounts: [],
  total: 0,
  summary: EMPTY_SUMMARY,
  loading: false,
  error: '',
  reload: async () => [],
  approver: false,
  selection: { mode: 'all', selectors: [] },
  setSelection: () => undefined,
  selectedIds: [],
  // Selector strings sent as `accounts` with a question or a run: ['*'] for every accessible account once a provider is mounted.
  // Without a provider (no sign-in yet) nothing is named and the server applies its default (the hub account for a run).
  requestAccounts: [],
  // The accounts a run or question will cover, for size warnings: at most the interactive cap.
  selectedCount: 0,
  lookup: () => null,
  selectionNote: null,
  reportSelection: () => undefined,
  // The labels of organizations and units that were taken out of the saved selection because no account in them can be used.
  removedSelectors: [],
  dismissRemovedSelectors: () => undefined,
};

const AccountDirectoryContext = createContext(DEFAULT_VALUE);

export const useAccountDirectory = () => useContext(AccountDirectoryContext);

export function AccountDirectoryProvider({ user, children }) {
  const sub = user ? user.sub : '';
  const approver = isApprover(user);
  const [accounts, setAccounts] = useState([]);
  const [summary, setSummary] = useState(EMPTY_SUMMARY);
  const [loading, setLoading] = useState(Boolean(sub));
  const [error, setError] = useState('');
  const [selection, setSelectionState] = useState(() => loadSelection(sub));
  const [expanded, setExpanded] = useState({ key: '', ids: [] });
  const [selectionNote, setSelectionNote] = useState(null);
  const [summaryLoaded, setSummaryLoaded] = useState(false);
  const [removedSelectors, setRemovedSelectors] = useState([]);
  const [lookupVersion, setLookupVersion] = useState(0);
  const latest = useRef(0);
  const sample = useRef(new Map());
  const lookups = useRef(new Map());

  const reload = useCallback(async () => {
    const attempt = ++latest.current;
    setLoading(true);
    // The summary is the cheap description of everything the user may use; without it the sample alone still works.
    const summaryRequest = Promise.resolve()
      .then(() => fetchAccountSummary())
      .then((loaded) => loaded || null)
      .catch(() => null);
    try {
      const loaded = await fetchAccounts();
      const counts = await summaryRequest;
      if (attempt !== latest.current) return loaded;
      sample.current = new Map(loaded.map((account) => [account.id, account]));
      lookups.current = new Map();
      setAccounts(loaded);
      setSummary(counts || EMPTY_SUMMARY);
      setSummaryLoaded(Boolean(counts));
      setError('');
      return loaded;
    } catch (err) {
      if (attempt === latest.current) setError(friendlyNetworkMessage(err));
      return [];
    } finally {
      if (attempt === latest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!sub) return;
    setSelectionState(loadSelection(sub));
    // A summary that belongs to the previous user must not be used to judge this user's saved selection.
    setSummaryLoaded(false);
    setRemovedSelectors([]);
    reload();
  }, [sub, reload]);

  // The registry entry for an id: from the sample, else from a cached search (GET /accounts?q=<id>). Unknown ids read null
  // until the search answers; the lookup then re-renders whoever reads it.
  const lookup = useCallback((id) => {
    if (!isAccountId(id)) return sample.current.get(id) || null;
    if (sample.current.has(id)) return sample.current.get(id);
    const cache = lookups.current;
    if (cache.has(id)) return cache.get(id);
    cache.set(id, null);
    Promise.resolve()
      .then(() => fetchAccountsPage({ q: id, limit: 5 }))
      .then((page) => {
        const found = page && Array.isArray(page.accounts) ? page.accounts.find((account) => account.id === id) : null;
        if (found && lookups.current === cache) {
          cache.set(id, found);
          setLookupVersion((version) => version + 1);
        }
      })
      .catch(() => undefined);
    return null;
  }, []);

  const setSelection = useCallback(
    (selectors) => {
      const next = selectionFromSelectors(selectors);
      setSelectionState(next);
      saveSelection(sub, next);
    },
    [sub]
  );

  // Takes selectors that match no usable account out of the saved selection and remembers them for the notice. Effects call it
  // through a ref, so a reload of the summary does not restart them.
  const dropSelectors = (removed, kept) => {
    if (removed.length === 0) return;
    setRemovedSelectors((previous) => [...new Set([...previous, ...removed])]);
    setSelection(kept);
  };
  const dropRef = useRef(dropSelectors);
  dropRef.current = dropSelectors;

  // A saved selection can name an organization or unit that has since been removed, or whose accounts are all waiting for their role
  // or disabled; a question or run with it would be refused with 404. Once the summary is known, such selectors are dropped.
  useEffect(() => {
    if (!summaryLoaded || selection.mode !== 'some') return;
    const { kept, removed } = splitSelectors(selection.selectors, summary);
    dropRef.current(removed, kept);
  }, [summaryLoaded, summary, selection]);

  const total = summary.total > 0 ? Math.max(summary.total, accounts.length) : accounts.length;
  const sampleIsComplete = total <= accounts.length;
  const selectionKey = selection.mode === 'some' ? selection.selectors.join(',') : '';
  const needsExpansion = selection.mode === 'some' && selection.selectors.some((selector) => isSelector(selector) && !isAccountId(selector) && selector !== 'self');

  // Organization and OU selectors become account ids through the API, for the views that filter results by the selection. When the API
  // refuses the whole list (one selector matches no usable account) each selector is asked alone, and the ones it refuses are dropped.
  useEffect(() => {
    if (!needsExpansion) return undefined;
    let current = true;
    const expand = async () => {
      try {
        const resolved = await resolveSelectors(selection.selectors, EXPAND_LIMIT);
        if (current && resolved) setExpanded({ key: selectionKey, ids: resolved.accountIds });
      } catch (err) {
        if (!current) return;
        if (isSelectionRefusalError(err)) {
          const expandable = selection.selectors.filter((selector) => isSelector(selector) && !isAccountId(selector) && selector !== 'self');
          const refused = [];
          await Promise.all(
            expandable.map((selector) =>
              resolveSelectors([selector], 1).catch((single) => {
                if (isSelectionRefusalError(single)) refused.push(selector);
              })
            )
          );
          if (current && refused.length > 0) {
            dropRef.current(refused, selection.selectors.filter((selector) => !refused.includes(selector)));
            return;
          }
        }
        if (current) setExpanded({ key: selectionKey, ids: [] });
      }
    };
    expand();
    return () => {
      current = false;
    };
  }, [needsExpansion, selection.selectors, selectionKey]);

  // The ids that results can be filtered by. Everything selected over a sample that is not the whole list means "do not filter"
  // (an empty list), because an account outside the sample would otherwise be dropped from the results.
  const selectedIds = useMemo(() => {
    if (selection.mode !== 'some') return sampleIsComplete ? resolveSelection(selection, accounts) : [];
    const explicit = selection.selectors.filter((selector) => isAccountId(selector) || selector === 'self');
    if (!needsExpansion) return explicit;
    return expanded.key === selectionKey ? [...new Set([...explicit, ...expanded.ids])] : explicit;
  }, [selection, accounts, sampleIsComplete, needsExpansion, expanded, selectionKey]);

  const requestAccounts = useMemo(() => requestSelectors(selection), [selection]);

  const selectedCount = useMemo(() => {
    if (selection.mode !== 'some') return Math.min(total, INTERACTIVE_ACCOUNT_CAP);
    if (needsExpansion && expanded.key === selectionKey) return Math.min(selectedIds.length, INTERACTIVE_ACCOUNT_CAP);
    return Math.min(selection.selectors.length, INTERACTIVE_ACCOUNT_CAP);
  }, [selection, total, needsExpansion, expanded, selectionKey, selectedIds]);

  // Pages report the `selection` block of a /query or /pipeline answer here; the notice reads it back.
  const reportSelection = useCallback((raw) => setSelectionNote(normalizeSelectionNote(raw)), []);
  const dismissRemovedSelectors = useCallback(() => setRemovedSelectors([]), []);
  // Named when shown, from the summary of that moment (the saved selection can be judged before the summary has arrived).
  const removedLabels = useMemo(() => removedSelectors.map((selector) => selectorLabel(selector, { summary, lookup })), [removedSelectors, summary, lookup]);

  const value = useMemo(
    () => ({
      accounts,
      total,
      summary,
      loading,
      error,
      reload,
      approver,
      selection,
      setSelection,
      selectedIds,
      requestAccounts,
      selectedCount,
      lookup,
      lookupVersion,
      selectionNote,
      reportSelection,
      removedSelectors: removedLabels,
      dismissRemovedSelectors,
    }),
    [
      accounts,
      total,
      summary,
      loading,
      error,
      reload,
      approver,
      selection,
      setSelection,
      selectedIds,
      requestAccounts,
      selectedCount,
      lookup,
      lookupVersion,
      selectionNote,
      reportSelection,
      removedLabels,
      dismissRemovedSelectors,
    ]
  );
  return <AccountDirectoryContext.Provider value={value}>{children}</AccountDirectoryContext.Provider>;
}
