// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Loads the service catalog once per page load and shares it between pages. When GET /catalog fails the built-in fallback list is
// used and the failure is reported, so the picker is never empty.
import { useEffect, useState } from 'react';
import { friendlyNetworkMessage } from './api';
import { FALLBACK_CATALOG } from './catalog';
import { fetchCatalog } from './endpoints';

let pending = null;

function loadOnce() {
  if (!pending) {
    pending = fetchCatalog().then((catalog) => {
      if (!catalog) throw new Error('The catalog was empty.');
      return catalog;
    });
    pending.catch(() => {
      pending = null; // try again the next time a page asks
    });
  }
  return pending;
}

export function useCatalog() {
  const [state, setState] = useState({ catalog: FALLBACK_CATALOG, loading: true, error: '' });
  useEffect(() => {
    let active = true;
    loadOnce().then(
      (catalog) => active && setState({ catalog, loading: false, error: '' }),
      (err) => active && setState({ catalog: FALLBACK_CATALOG, loading: false, error: friendlyNetworkMessage(err) })
    );
    return () => {
      active = false;
    };
  }, []);
  return state;
}
