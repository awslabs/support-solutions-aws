# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Who sees which workload and which part of its snapshot.

Approvers manage workloads and read everything. Everyone else reads: a workload grants no account access, `allowed_groups`
only narrows who sees it, and a snapshot is cut down to the accounts the viewer may use. Nothing sent to a viewer is
computed from, or counts, an account the viewer may not use: counts, the worst quota, the coverage, the cost and the
number of accounts are all recomputed from the viewer's own entries, and the by-service table and the trend (which
cannot be sliced by account) are withheld unless the viewer may use every account of the snapshot.
"""

import copy
from dataclasses import dataclass, replace
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from accounts import authz, selection
from workloads import scope
from workloads.models import MAX_ROWS_RESPONSE, Workload, utc_iso
from workloads.snapshot import C_ACCOUNT, C_SCANNED, C_STALE, Snapshot, health_for, totals_of

HUB_ALIAS = 'This account'


@dataclass(frozen=True)
class Viewer:
    sub: str
    groups: Tuple[str, ...]
    is_approver: bool
    accessible_ids: Optional[FrozenSet[str]]        # None for an approver: every account
    aliases: Mapping[str, str]
    index: Optional[Any] = None                     # one accounts.selection.AccessIndex for the whole request
    registry: Any = None
    ctx: Any = None


def build_viewer(ctx: Any, registry: Any, *, need_accounts: bool = True) -> Viewer:
    """The viewer of this request. One AccessIndex is built from the cached account listing; an approver who needs
    neither aliases nor account counts (the workload list) skips the listing."""
    approver = authz.is_approver(ctx)
    common = dict(sub=authz.actor_sub(ctx), groups=authz.actor_groups(ctx), is_approver=approver, registry=registry, ctx=ctx)
    if approver and not need_accounts:
        return Viewer(accessible_ids=None, aliases={}, index=None, **common)
    index = selection.build_index(registry, ctx)
    aliases = {account_id: view.alias for account_id, view in index.views.items()}
    return Viewer(accessible_ids=None if approver else frozenset(index.ids), aliases=aliases, index=index, **common)


def can_view(workload: Workload, viewer: Viewer) -> bool:
    """Approvers see every workload. Others see it unless its groups exclude them, and only when at least one selector
    of its scope resolves to an account they may use (the hub makes `*` and `self` always resolve)."""
    if viewer.is_approver:
        return True
    if workload.allowed_groups and not set(workload.allowed_groups) & set(viewer.groups):
        return False
    return scope.any_resolves(viewer.registry, viewer.ctx, workload.accounts, viewer.index)


def alias_for(account_id: str, viewer: Viewer) -> str:
    """The name shown for an account. An id that is no longer registered shows its last four digits to approvers."""
    alias = viewer.aliases.get(account_id)
    if alias:
        return alias
    if account_id == 'self':
        return HUB_ALIAS
    return f'Account ...{account_id[-4:]}'


def entry_dict(entry: Sequence[Any], viewer: Viewer) -> Dict[str, Any]:
    """One by-account entry as the API sends it: scanned_at as an ISO time (null when never scanned) and stale as a bool."""
    names = ('account_id', 'critical', 'warning', 'watch', 'inspected', 'trackable', 'measured', 'queries', 'max_pct',
             'errors', 'scanned_at', 'stale')
    out = dict(zip(names, entry))
    out['scanned_at'] = utc_iso(entry[C_SCANNED]) if entry[C_SCANNED] else None
    out['stale'] = bool(entry[C_STALE])
    out['alias'] = alias_for(entry[C_ACCOUNT], viewer)
    return out


def _may_use(viewer: Viewer, account_id: str) -> bool:
    return viewer.accessible_ids is None or account_id in viewer.accessible_ids


def reduced_coverage(entries: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    """The only coverage a viewer receives, recomputed from the entries they may use: partial only when one of those
    entries is stale or was never scanned, never from fleet-wide numbers."""
    never = sum(1 for e in entries if e[C_SCANNED] is None)
    carried = sum(1 for e in entries if e[C_STALE] and e[C_SCANNED] is not None)
    return {'partial': bool(never or carried), 'targets_expected': len(entries), 'targets_carried': carried,
            'targets_never_scanned': never}


def _kept(entries: Sequence[Sequence[Any]], viewer: Viewer) -> List[List[Any]]:
    return [list(e) for e in entries if _may_use(viewer, e[C_ACCOUNT])]


def restrict_summary(summary: Snapshot, viewer: Viewer) -> Snapshot:
    """A SUMMARY item as the viewer may see it: counts, health and the highest utilization recomputed from the entries
    of the accounts they may use, no `closest`, a reduced coverage. Approvers get the item as stored."""
    if viewer.is_approver:
        return summary
    entries = _kept(summary.by_account_rows, viewer)
    counts, highest = totals_of(entries)
    return replace(summary, counts=counts, health=health_for(counts), max_utilization_pct=highest, closest=None,
                   coverage=reduced_coverage(entries), by_account_rows=entries, accounts_n=len(entries))


def is_restricted(summary: Snapshot, restricted: Snapshot, viewer: Viewer) -> bool:
    """True when the viewer keeps fewer accounts than the snapshot has (or may not be able to tell)."""
    return not viewer.is_approver and len(restricted.by_account_rows) < summary.accounts_n


def restrict(snapshot: Snapshot, viewer: Viewer) -> Tuple[Snapshot, bool]:
    """The snapshot as the viewer may see it, and whether the viewer may use every account of it.

    For a non-approver: only the by-account entries, rows and errors of accounts they may use; counts, health, highest
    utilization and coverage recomputed from those entries; at most 200 rows; no cost; and no by-service table
    unless the viewer may use every account. The result holds no field computed from an account the viewer may not use."""
    data = snapshot.data or {}
    table = data.get('by_account', {}).get('rows', snapshot.by_account_rows)
    complete_table = data.get('by_account_total', len(table)) == len(table)
    if viewer.is_approver:
        return snapshot, True
    entries = _kept(table, viewer)
    full = complete_table and len(entries) == len(table)
    counts, highest = totals_of(entries)
    rows = [r for r in data.get('rows', []) if _may_use(viewer, r['account_id'])][:MAX_ROWS_RESPONSE]
    closest = None
    if rows:
        top = rows[0]
        closest = {'account_id': top['account_id'], 'service': top['service'], 'quota_name': top['quota_name'],
                   'utilization_pct': top['utilization_pct']}
    restricted_data = {
        'v': data.get('v'), 'rows': rows, 'rows_total': counts['critical'] + counts['warning'] + counts['watch'],
        'by_account': {'cols': list(data.get('by_account', {}).get('cols', [])), 'rows': entries},
        'by_account_total': len(entries),
        'by_service': copy.deepcopy(data.get('by_service')) if full else None,
        'errors': [e for e in data.get('errors', []) if _may_use(viewer, e['account_id'])],
    }
    return (replace(snapshot, counts=counts, health=health_for(counts), max_utilization_pct=highest,
                    coverage=reduced_coverage(entries), data=restricted_data, by_account_rows=entries, closest=closest,
                    accounts_n=len(entries)), full)
