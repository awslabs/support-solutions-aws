// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The registered organizations, for approvers. Nothing is fetched while `active` is false, so a user who is not an approver never
// calls an /organizations route (the routes answer them with an empty list or a uniform 404 anyway).
import { useCallback, useEffect, useRef, useState } from 'react';
import { friendlyNetworkMessage } from '../../lib/api';
import { fetchOrganizations } from '../../lib/endpoints';

const EMPTY = { organizations: [], enabled: false, limit: 10 };

export default function useOrganizations(active) {
  const [data, setData] = useState(EMPTY);
  const [loading, setLoading] = useState(Boolean(active));
  const [error, setError] = useState('');
  const latest = useRef(0);

  const reload = useCallback(async () => {
    if (!active) return EMPTY;
    const attempt = ++latest.current;
    setLoading(true);
    try {
      const loaded = await fetchOrganizations();
      if (attempt !== latest.current) return loaded;
      setData(loaded || EMPTY);
      setError('');
      return loaded;
    } catch (err) {
      if (attempt === latest.current) setError(friendlyNetworkMessage(err));
      return EMPTY;
    } finally {
      if (attempt === latest.current) setLoading(false);
    }
  }, [active]);

  useEffect(() => {
    if (active) reload();
  }, [active, reload]);

  // Puts a newer copy of one organization into the list (added when it is new), without another request.
  const replace = useCallback((organization) => {
    if (!organization) return;
    setData((previous) => {
      const known = previous.organizations.some((candidate) => candidate.orgId === organization.orgId);
      return {
        ...previous,
        organizations: known
          ? previous.organizations.map((candidate) => (candidate.orgId === organization.orgId ? organization : candidate))
          : [...previous.organizations, organization],
      };
    });
  }, []);

  return { ...data, loading, error, reload, replace };
}
