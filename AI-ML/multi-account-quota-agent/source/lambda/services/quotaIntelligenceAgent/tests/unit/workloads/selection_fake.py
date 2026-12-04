# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A second implementation of accounts.selection and a registry fake for the workloads tests.

The functions below follow the selection grammar exactly (grammar, status rules, union order, the cap, AccountNotFound on a
selector with no accessible match). They were written before the real module existed and now serve as an independent
oracle: tests/unit/test_r2_selection_parity.py runs both against the same scenarios, so a drift between the real module and
the grammar reads as a difference. `FakeRegistry` is the part of AccountRegistry the workloads
code reads."""

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from accounts import selection as real
from accounts.authz import can_use
from accounts.models import (
    ACCOUNT_ID_RE, ORG_ID_RE, OU_ID_RE, STATUS_ACTIVE, STATUS_ERROR, STATUS_PENDING_ROLE, AccountNotFound, AccountView)

MAX_LENGTH = 80
SYNTAX = 'must be an account ID, "self", "*", an organization ID (o-...) or an OU path (o-.../ou-...)'
_LIVE = (STATUS_ACTIVE, STATUS_ERROR)


def parse_selector(text: str) -> real.Selector:
    if not isinstance(text, str) or len(text) > MAX_LENGTH or text != text.strip() or re.search(r'\s', text):
        raise ValueError(SYNTAX)
    if text in ('', 'self'):
        return real.Selector('hub', 'self')
    if text == '*':
        return real.Selector('all', '*')
    if ACCOUNT_ID_RE.match(text):
        return real.Selector('account', text)
    if ORG_ID_RE.match(text):
        return real.Selector('org', text, org_id=text)
    org, _, ou = text.partition('/')
    if ou and ORG_ID_RE.match(org) and OU_ID_RE.match(ou):
        return real.Selector('ou', text, org_id=org, ou_id=ou)
    raise ValueError(SYNTAX)


def parse_selectors(values: Sequence[str], limit: int = real.MAX_SELECTORS) -> List[real.Selector]:
    if len(values) > limit:
        raise ValueError(f'accounts accepts at most {limit} entries')
    parsed = []
    for position, value in enumerate(values):
        try:
            parsed.append(parse_selector(value))
        except ValueError as exc:
            raise ValueError(f'accounts[{position}] {exc}') from exc
    return parsed


def build_index(registry: Any, ctx: Any) -> real.AccessIndex:
    views: Dict[str, AccountView] = {v.account_id: v for v in registry.list_accessible(ctx)}
    by_org: Dict[str, List[str]] = {}
    by_ou: Dict[Tuple[str, str], List[str]] = {}
    for view in views.values():
        if view.status not in _LIVE or not view.org_id:
            continue
        by_org.setdefault(view.org_id, []).append(view.account_id)
        for ou in view.ou_path:
            by_ou.setdefault((view.org_id, ou), []).append(view.account_id)
    return real.AccessIndex(
        ids=frozenset(views), by_org={k: tuple(v) for k, v in by_org.items()},
        by_ou={k: tuple(v) for k, v in by_ou.items()},
        pending_ids=frozenset(i for i, v in views.items() if v.status == STATUS_PENDING_ROLE), views=views)


def _matches(selector: real.Selector, index: real.AccessIndex, include_pending: bool) -> List[str]:
    if selector.kind == 'hub':
        return ['self']
    if selector.kind == 'account':
        return [selector.value] if selector.value in index.ids else []
    pending = [i for i in index.pending_ids if not index.views[i].is_hub] if include_pending else []
    if selector.kind == 'all':
        live = [i for i, v in index.views.items() if not v.is_hub and v.status in _LIVE]
        return ['self'] + live + pending
    if selector.kind == 'org':
        return list(index.by_org.get(selector.org_id, ())) + [i for i in pending if index.views[i].org_id == selector.org_id]
    return list(index.by_ou.get((selector.org_id, selector.ou_id), ())) + [
        i for i in pending if index.views[i].org_id == selector.org_id and selector.ou_id in index.views[i].ou_path]


def resolve(registry: Any, ctx: Any, selectors: Sequence[real.Selector], *, cap: Optional[int] = real.MAX_RESOLVED_ACCOUNTS,
            include_pending: bool = False, index: Optional[real.AccessIndex] = None) -> real.Resolution:
    index = index or build_index(registry, ctx)
    union: Dict[str, None] = {}
    per_selector: Dict[str, int] = {}
    for selector in selectors:
        found = list(dict.fromkeys(_matches(selector, index, include_pending)))
        if not found:
            raise AccountNotFound(selector.value)
        per_selector[selector.value] = len(found)
        union.update(dict.fromkeys(found))
    ordered = sorted(union, key=lambda i: (i != 'self', index.views[i].alias.lower(), i))
    used = ordered if cap is None else ordered[:cap]
    return real.Resolution(account_ids=tuple(used), matched=len(ordered),
                           truncated=cap is not None and len(ordered) > cap, per_selector=per_selector)


class FakeRegistry:
    """The part of AccountRegistry the workloads code reads: list_accessible(ctx) with the real can_use rule."""

    def __init__(self, views: Sequence[AccountView] = ()):
        self.views = list(views)
        self.list_calls = 0

    def list_accessible(self, ctx: Any) -> List[AccountView]:
        self.list_calls += 1
        hub = AccountView(account_id='self', alias='This account')
        return [hub] + sorted((v for v in self.views if can_use(ctx, v)), key=lambda v: v.alias.lower())
