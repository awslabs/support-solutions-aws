# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared account/region fan-out used by compare_accounts and fleet_overview."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from accounts import authz, selection
from accounts.factory import get_client_factory
from accounts.models import HUB_ACCOUNT_ID, NOT_AVAILABLE_REASON, AccountNotFound, AccountView, AmbiguousHandle

MAX_ACCOUNTS = selection.MAX_RESOLVED_ACCOUNTS
MAX_UNITS = 100
TOTAL_WORKERS = 8


@dataclass
class Selected:
    """The accounts a fan-out will read: at most MAX_ACCOUNTS views, what could not be used, and how many matched."""
    views: List[AccountView]
    errors: List[Dict] = field(default_factory=list)
    truncated: bool = False
    matched: int = 0


def select(account_ids: Optional[Sequence[str]]) -> Selected:
    """Accessible accounts to use for the entries of `account_ids`, which are selectors (an account id, "self", "*", an
    organization id or an OU path) or names of accounts (an alias, or a label as the deployment notes print it).

    An empty list means the accounts the user selected for this chat turn when there was a selection, and every account the
    caller may use when there was none.

    A selector without an accessible match is reported with one message, whether it is unknown or forbidden, and the
    others are still used; a name that fits several accounts the caller may use says so and lists them. The result holds at most
    MAX_ACCOUNTS accounts; `matched` says how many the selectors found.
    """
    registry = get_client_factory().registry
    ctx = authz.current_context()
    index = selection.build_index(registry, ctx)
    errors: List[Dict] = []
    chosen: List[selection.Selector] = []
    chat_selection = list(getattr(ctx, 'selected_accounts', ()) or ())
    entries = list(dict.fromkeys((a or HUB_ACCOUNT_ID) if isinstance(a, str) or a is None else a
                                 for a in (account_ids or chat_selection or ['*'])))
    for entry in entries:
        try:
            parsed = selection.parse_selector(entry, allow_handles=True)
            selection.resolve(registry, ctx, [parsed], cap=None, index=index)
        except AmbiguousHandle as exc:
            errors.append({'account_id': exc.account_id, 'error_type': 'AccountAccessError', 'message': exc.reason})
            continue
        except (ValueError, AccountNotFound):
            errors.append({'account_id': str(entry)[:selection.MAX_SELECTOR_LENGTH], 'error_type': 'AccountAccessError',
                           'message': NOT_AVAILABLE_REASON})
            continue
        chosen.append(parsed)
    if not chosen:
        return Selected(views=[], errors=errors, truncated=False, matched=0)
    resolution = selection.resolve(registry, ctx, chosen, cap=MAX_ACCOUNTS, index=index)
    return Selected(views=[index.views[i] for i in resolution.account_ids], errors=errors,
                    truncated=resolution.truncated, matched=resolution.matched)


def select_accounts(account_ids: Optional[Sequence[str]]) -> Tuple[List[AccountView], List[Dict], bool]:
    """(views, errors for unusable ids, truncated): `select` without the match count."""
    selected = select(account_ids)
    return selected.views, selected.errors, selected.truncated


def units_for(views: Sequence[AccountView], regions: Optional[Sequence[str]]) -> Tuple[List[Tuple[AccountView, str]], bool]:
    """(account, region) pairs: the given regions for every account, else each account's own regions."""
    default = get_client_factory().default_region
    units = [(v, r) for v in views for r in (list(dict.fromkeys(regions)) if regions
                                             else (list(v.regions) or [default]))]
    return units[:MAX_UNITS], len(units) > MAX_UNITS


def worker_split(units: int) -> Tuple[int, int]:
    """(outer, inner) thread counts so that outer * inner stays near TOTAL_WORKERS."""
    outer = max(1, min(units, TOTAL_WORKERS))
    return outer, max(1, TOTAL_WORKERS // outer)
