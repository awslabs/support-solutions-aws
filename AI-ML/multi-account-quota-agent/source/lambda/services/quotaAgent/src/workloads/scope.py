# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload scope: account selector entries, their resolution against the registry, and the scope chat is given.

An entry is a selector string of the grammar in accounts.selection (`self`, a 12-digit id, `*`, `o-...`, `o-.../ou-...`),
stored as typed and resolved at scan time and at read time, so a workload that names an organization or an OU follows
the membership without being edited. A selector with no match is a note, never an error."""

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from accounts import selection
from accounts.models import AccountNotFound
from workloads.models import MAX_ACCOUNT_ENTRIES, WorkloadScope, not_found

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Resolved:
    ids: Tuple[str, ...]            # 'self' is the hub; every other id is 12 digits; no duplicates
    unmatched: Tuple[str, ...]      # the entries that resolved to no account


def validate_entries(values: Sequence[str]) -> List[str]:
    """The entries as they will be stored: '' becomes 'self' and duplicates drop, the order stays.

    Raises ValueError with a readable message when an entry is not a selector or there are more than 200."""
    entries = ['self' if value == '' else value for value in values]
    selection.parse_selectors(entries, limit=MAX_ACCOUNT_ENTRIES)
    return list(dict.fromkeys(entries))


def resolve_entries(registry: Any, ctx: Any, entries: Sequence[str], *, include_pending: bool = False,
                    cap: Optional[int] = None, index: Optional[Any] = None) -> Resolved:
    """Account ids of all entries: one selection.resolve call per distinct entry, and one index for all of them.

    An entry with zero matches (AccountNotFound) or an unreadable stored entry goes to `unmatched`."""
    distinct = list(dict.fromkeys(entries))
    if not distinct:
        return Resolved((), ())
    if index is None:
        index = selection.build_index(registry, ctx)
    ids: Dict[str, None] = {}
    unmatched: List[str] = []
    for text in distinct:
        try:
            resolution = selection.resolve(registry, ctx, [selection.parse_selector(text)], cap=cap,
                                           include_pending=include_pending, index=index)
        except (AccountNotFound, ValueError):
            unmatched.append(text)
            continue
        ids.update(dict.fromkeys(resolution.account_ids))
    return Resolved(tuple(ids), tuple(unmatched))


class ScanResolver:
    """Resolves workload entries for one scan: one AccessIndex built on first use, each distinct selector resolved once
    per pending flag however many workloads name it. Called as resolver(ctx, entries, include_pending=False)."""

    def __init__(self, registry: Any, ctx: Any):
        self._registry = registry
        self._ctx = ctx
        self._index: Optional[Any] = None
        self._memo: Dict[Tuple[str, bool], Optional[Tuple[str, ...]]] = {}

    def __call__(self, ctx: Any, entries: Sequence[str], include_pending: bool = False) -> Resolved:
        if self._index is None:
            self._index = selection.build_index(self._registry, self._ctx)
        ids: Dict[str, None] = {}
        unmatched: List[str] = []
        for text in dict.fromkeys(entries):
            key = (text, include_pending)
            if key not in self._memo:
                try:
                    resolution = selection.resolve(self._registry, self._ctx, [selection.parse_selector(text)], cap=None,
                                                   include_pending=include_pending, index=self._index)
                    self._memo[key] = tuple(resolution.account_ids)
                except (AccountNotFound, ValueError):
                    self._memo[key] = None
            matched = self._memo[key]
            if matched is None:
                unmatched.append(text)
            else:
                ids.update(dict.fromkeys(matched))
        return Resolved(tuple(ids), tuple(unmatched))


def any_resolves(registry: Any, ctx: Any, entries: Sequence[str], index: Optional[Any]) -> bool:
    """True as soon as one entry resolves to an account the caller may use (the hub counts for `*` and `self`)."""
    for text in dict.fromkeys(entries):
        try:
            selection.resolve(registry, ctx, [selection.parse_selector(text)], cap=1, index=index)
        except (AccountNotFound, ValueError):
            continue
        return True
    return False


def for_request(ctx: Any, workload_id: Optional[str], *, store: Any = None, registry: Any = None
                ) -> Optional[WorkloadScope]:
    """The scope chat works in, or None when the request names no workload.

    Raises WorkloadError(404, 'workload_not_found') for an unknown id and for a workload the caller may not see: the two
    are indistinguishable."""
    if not workload_id:
        return None
    import workloads
    from workloads import access

    store = store or workloads.workload_store()
    if registry is None:
        from accounts.factory import get_account_registry
        registry = get_account_registry()
    workload = store.get(workload_id)
    if workload is None:
        raise not_found()
    viewer = access.build_viewer(ctx, registry)
    if not access.can_view(workload, viewer):
        raise not_found()
    resolved = resolve_entries(registry, ctx, workload.accounts, cap=None, index=viewer.index)
    return WorkloadScope(workload_id=workload.workload_id, name=workload.name, services=workload.services,
                         accounts_in_scope=resolved.ids, regions=workload.regions)
