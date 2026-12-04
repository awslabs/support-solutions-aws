// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The paged, filtered list of accounts behind the Accounts table. The server filters and pages (GET /accounts); this hook holds
// the pages that were loaded and never more than MAX_ROWS of them, so the page cannot render a thousand rows however often
// "Load more" is chosen: the user narrows the search instead.
import { useCallback, useEffect, useRef, useState } from 'react';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchAccountsPage } from '../../lib/endpoints';

export const PAGE_SIZE = 50;
export const MAX_ROWS = 500;
export const SEARCH_DELAY_MS = 300;

const EMPTY = { rows: [], total: 0, nextToken: '', loading: true, loadingMore: false, error: '' };

/**
 * @param {{q: string, orgId: string, ouId: string, status: string}} filters
 */
export default function useAccountsListing({ q, orgId, ouId, status }) {
  const [state, setState] = useState(EMPTY);
  const [nonce, setNonce] = useState(0);
  const attempt = useRef(0);
  const token = useRef('');
  token.current = state.nextToken;

  // A new first page for the filters: after a pause in typing for the search text, at once for the other filters.
  useEffect(() => {
    const mine = ++attempt.current;
    const controller = new AbortController();
    setState((previous) => ({ ...previous, loading: true, error: '' }));
    const run = async () => {
      try {
        const page = await fetchAccountsPage({ limit: PAGE_SIZE, q, orgId, ouId, status, signal: controller.signal });
        if (mine !== attempt.current) return;
        setState({ rows: page.accounts, total: page.total, nextToken: page.nextToken, loading: false, loadingMore: false, error: '' });
      } catch (err) {
        if (mine !== attempt.current || (err && err.name === 'AbortError')) return;
        setState((previous) => ({ ...previous, loading: false, loadingMore: false, error: friendlyNetworkMessage(err) }));
      }
    };
    let timer;
    if (q) timer = setTimeout(run, SEARCH_DELAY_MS);
    else run();
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [q, orgId, ouId, status, nonce]);

  const loadMore = useCallback(async () => {
    if (!token.current) return;
    const mine = attempt.current;
    setState((previous) => ({ ...previous, loadingMore: true, error: '' }));
    try {
      const page = await fetchAccountsPage({ limit: PAGE_SIZE, nextToken: token.current, q, orgId, ouId, status });
      if (mine !== attempt.current) return;
      setState((previous) => {
        const known = new Set(previous.rows.map((row) => row.id));
        const rows = [...previous.rows, ...page.accounts.filter((row) => !known.has(row.id))].slice(0, MAX_ROWS);
        return { rows, total: page.total, nextToken: page.nextToken, loading: false, loadingMore: false, error: '' };
      });
    } catch (err) {
      if (mine !== attempt.current) return;
      setState((previous) => ({ ...previous, loadingMore: false, error: friendlyNetworkMessage(err) }));
    }
  }, [q, orgId, ouId, status]);

  const refresh = useCallback(() => setNonce((value) => value + 1), []);

  const capped = state.rows.length >= MAX_ROWS && Boolean(state.nextToken);
  return { ...state, canLoadMore: Boolean(state.nextToken) && !capped, capped, loadMore, refresh };
}
