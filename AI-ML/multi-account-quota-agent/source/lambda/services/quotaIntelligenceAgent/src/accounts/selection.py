# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Account selectors: the grammar that lets a request name accounts, organizations and OUs without listing every id.

    selector := hub | account | all | org | ou
    hub      := "self" | ""            ("" is accepted on input and normalised to "self")
    account  := [0-9]{12}
    all      := "*"                    the hub plus every accessible registered account that is active or in error
    org      := "o-" [a-z0-9]{10,32}   every accessible member with that org_id that is active or in error
    ou       := org "/" ouid           every accessible member whose ou_path contains ouid (descendants included)

A selector is resolved against what the caller may use, never against everything that exists: an expansion intersects
the caller's accessible accounts, and a selector that yields no accessible account makes the whole request fail with
the same AccountNotFound as an unknown id. Nothing here lists accounts for the caller: the index is
built from `registry.list_accessible(ctx)` in one pass.

Handles. The deployment notes of the chat call an account by its alias, `alias (…1234)` or, for a member of an
organization, `organization / unit (…1234)`; a request that is written in those words has to reach the account. A handle is
a name of that kind: the label exactly as the notes print it, the alias, `…1234` or the bare last four digits (in that order of
preference, each case-insensitive). It is looked for among the accounts the caller may use only, and it names an account only
when it matches exactly one of them; a name that fits none is the same AccountNotFound as an unknown id, and one that fits
several is an AmbiguousHandle that lists the matching accounts of the caller. Handles are for the tools the model calls
(`allow_handles`); the API still takes the grammar above and nothing else.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from accounts.models import (
    ACCOUNT_ID_RE, HUB_ACCOUNT_ID, ORG_ID_RE, OU_ID_RE, STATUS_ACTIVE, STATUS_ERROR, STATUS_PENDING_ROLE,
    AccountNotFound, AccountView, AmbiguousHandle, account_label,
)

MAX_SELECTORS = 25
MAX_RESOLVED_ACCOUNTS = 25      # the interactive cap, the same as tools/_fanout.MAX_ACCOUNTS and the pipeline
MAX_SELECTOR_LENGTH = 80
SELECT_ALL = '*'

KIND_HUB = 'hub'
KIND_ACCOUNT = 'account'
KIND_ALL = 'all'
KIND_ORG = 'org'
KIND_OU = 'ou'
KIND_HANDLE = 'handle'              # an alias, a label of the notes, or the last four digits: see the module docstring
MAX_HANDLE_LENGTH = 160             # a label is an alias of 64 characters, an organization alias and an OU id, and `(…1234)`
GENERIC_ALIAS = 'account'           # what the notes call an account they cannot name: `account (…1234)`

SYNTAX_MESSAGE = 'must be an account ID, "self", "*", an organization ID (o-...) or an OU path (o-.../ou-...)'

# Statuses that "*", organization and OU expansions include. pending_role is added only on request; disabled never.
EXPANDABLE_STATUSES = (STATUS_ACTIVE, STATUS_ERROR)

_WHITESPACE_RE = re.compile(r'\s')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_SUFFIX_RE = re.compile(r'^(?:\u2026|\.{2,3})?(?P<suffix>[0-9]{4})\Z')                   # `…1234`, `...1234`, `1234`
_LABEL_RE = re.compile(r'^(?P<name>.*?)\s*\((?:\u2026|\.{3})(?P<suffix>[0-9]{4})\)\Z', re.DOTALL)   # `name (…1234)`


@dataclass(frozen=True)
class Selector:
    kind: str           # hub | account | all | org | ou
    value: str          # the normalised text: "self", the 12 digits, "*", the organization id or "o-.../ou-..."
    org_id: str = ''
    ou_id: str = ''


@dataclass(frozen=True)
class Resolution:
    account_ids: Tuple[str, ...]            # at most the cap; the hub is 'self'
    matched: int                            # counts the hub, before the cap
    truncated: bool
    per_selector: Mapping[str, int]         # selector text -> accessible accounts it matched

    def summary(self) -> Dict[str, Any]:
        return {'matched': self.matched, 'used': len(self.account_ids), 'truncated': self.truncated}


@dataclass(frozen=True)
class AccessIndex:
    """One pass over the accounts a caller may use, so many selectors cost O(matches) and not O(accounts).

    `ids` holds every accessible id (the hub as 'self', any status); `by_org` and `by_ou` list the members that an
    expansion includes (status active or error), already in listing order; `pending_ids` are the pending_role ones,
    which an expansion adds only when asked to; `expandable` is what "*" means.
    """
    ids: FrozenSet[str]
    by_org: Dict[str, Tuple[str, ...]]
    by_ou: Dict[Tuple[str, str], Tuple[str, ...]]
    pending_ids: FrozenSet[str]
    views: Dict[str, AccountView]
    expandable: Tuple[str, ...] = ()
    # account id -> the label the notes print for it; read only when a handle is looked up (it may need the organization names)
    labels: Optional[Callable[[], Mapping[str, str]]] = field(default=None, compare=False, repr=False)

    def label_map(self) -> Mapping[str, str]:
        if self.labels is not None:
            return self.labels()
        return {account_id: account_label(view.alias, account_id) for account_id, view in self.views.items()}


def parse_selector(text: str, *, allow_handles: bool = False) -> Selector:
    """Parse one selector; ValueError on bad syntax. With `allow_handles` text that is not in the grammar but could name an
    account (a label, an alias, the last four digits) is a handle selector instead of a syntax error."""
    try:
        return _parse_grammar(text)
    except ValueError:
        handle = _handle_text(text) if allow_handles else None
        if handle is None:
            raise
        return Selector(KIND_HANDLE, handle)


def _handle_text(text: Any) -> Optional[str]:
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped or len(stripped) > MAX_HANDLE_LENGTH or _CONTROL_RE.search(stripped):
        return None
    return stripped


def _parse_grammar(text: str) -> Selector:
    if not isinstance(text, str) or len(text) > MAX_SELECTOR_LENGTH or _WHITESPACE_RE.search(text):
        raise ValueError(SYNTAX_MESSAGE)
    if text in ('', HUB_ACCOUNT_ID):
        return Selector(KIND_HUB, HUB_ACCOUNT_ID)
    if text == SELECT_ALL:
        return Selector(KIND_ALL, SELECT_ALL)
    if ACCOUNT_ID_RE.match(text):
        return Selector(KIND_ACCOUNT, text)
    if ORG_ID_RE.match(text):
        return Selector(KIND_ORG, text, org_id=text)
    org_id, slash, ou_id = text.partition('/')
    if slash and ORG_ID_RE.match(org_id) and OU_ID_RE.match(ou_id):
        return Selector(KIND_OU, text, org_id=org_id, ou_id=ou_id)
    raise ValueError(SYNTAX_MESSAGE)


def parse_selectors(values: Sequence[str], limit: int = MAX_SELECTORS, *, field: str = 'accounts',
                    allow_handles: bool = False) -> List[Selector]:
    """Parse a list of selectors (at most `limit`); ValueError on bad syntax, naming the field and the entry."""
    values = list(values)
    if len(values) > limit:
        raise ValueError(f'{field} accepts at most {limit} entries')
    parsed: List[Selector] = []
    for position, value in enumerate(values):
        try:
            parsed.append(parse_selector(value, allow_handles=allow_handles))
        except ValueError:
            raise ValueError(f'{field}[{position}] {SYNTAX_MESSAGE}') from None
    return parsed


def order_key(view: AccountView) -> Tuple[str, str]:
    """Listing order of everything but the hub: alias without case, then the account id."""
    return (view.alias.lower(), view.account_id)


def build_index(registry: Any, ctx: Any) -> AccessIndex:
    """Index registry.list_accessible(ctx) once."""
    views = list(registry.list_accessible(ctx))
    by_id: Dict[str, AccountView] = {}
    pending: Set[str] = set()
    expandable: List[AccountView] = []
    org_members: Dict[str, List[AccountView]] = {}
    ou_members: Dict[Tuple[str, str], List[AccountView]] = {}
    for view in views:
        by_id[view.account_id] = view
        status = getattr(view, 'status', STATUS_ACTIVE)
        if status == STATUS_PENDING_ROLE:
            pending.add(view.account_id)
        if status not in EXPANDABLE_STATUSES:
            continue
        expandable.append(view)
        org_id = getattr(view, 'org_id', '')
        if org_id:
            org_members.setdefault(org_id, []).append(view)
            for ou_id in getattr(view, 'ou_path', ()) or ():
                ou_members.setdefault((org_id, ou_id), []).append(view)

    def ids_in_order(members: Iterable[AccountView]) -> Tuple[str, ...]:
        return tuple(v.account_id for v in sorted(members, key=order_key))

    labels_for = getattr(registry, 'labels_for', None)
    return AccessIndex(
        ids=frozenset(by_id), by_org={k: ids_in_order(v) for k, v in org_members.items()},
        by_ou={k: ids_in_order(v) for k, v in ou_members.items()}, pending_ids=frozenset(pending), views=by_id,
        expandable=tuple(v.account_id for v in sorted(expandable, key=order_key)),
        labels=_once(lambda: labels_for(views)) if labels_for is not None else None)


def _once(compute: Callable[[], Mapping[str, str]]) -> Callable[[], Mapping[str, str]]:
    cache: Dict[str, Mapping[str, str]] = {}

    def read() -> Mapping[str, str]:
        if 'value' not in cache:
            cache['value'] = compute()
        return cache['value']
    return read


def match_handle(index: AccessIndex, text: str) -> Tuple[str, ...]:
    """The accounts, in listing order, that the handle `text` names among those the caller may use.

    The first kind that matches anything decides, so a name never falls through to a looser one: the label as the notes print
    it, then the alias, then the last four digits (with or without the `…`). An account of any status counts, as for an
    explicit ID: the factory says why it cannot be used. The hub (`self`) is found by its alias and label like the others."""
    wanted = text.strip().casefold()
    if not wanted:
        return ()

    def listed(ids: Iterable[str]) -> Tuple[str, ...]:
        return tuple(sorted(ids, key=lambda i: (i != HUB_ACCOUNT_ID,) + order_key(index.views[i])))

    labelled = [i for i, label in index.label_map().items() if label.casefold() == wanted]
    if labelled:
        return listed(labelled)
    named = [i for i, view in index.views.items() if view.alias.casefold() == wanted]
    if named:
        return listed(named)

    def ending(suffix: str) -> Tuple[str, ...]:
        return listed(i for i in index.views if i != HUB_ACCOUNT_ID and i.endswith(suffix))

    label = _LABEL_RE.match(text.strip())
    if label and label.group('name').strip().casefold() == GENERIC_ALIAS:
        return ending(label.group('suffix'))                      # `account (…1234)`: how the notes write an account they cannot name
    bare = _SUFFIX_RE.match(text.strip())
    return ending(bare.group('suffix')) if bare else ()


def resolve_handle(registry: Any, ctx: Any, text: Any, *, index: Optional[AccessIndex] = None) -> str:
    """The ID (`self` for the hub) of the one account the caller may use that the handle `text` names.

    AccountNotFound, the same as for an unknown ID, when it names none (or is not text at all); AmbiguousHandle (an
    AccountNotFound) when it names several, listing them as the notes write them."""
    handle = _handle_text(text)
    if handle is None:
        raise AccountNotFound(str(text)[:80])
    index = index or build_index(registry, ctx)
    ids = match_handle(index, handle)
    if len(ids) == 1:
        return ids[0]
    if len(ids) > 1:
        labels = index.label_map()
        raise AmbiguousHandle(handle, [(labels.get(i, account_label(index.views[i].alias, i)), i) for i in ids])
    raise AccountNotFound(handle[:80])


def _pending_matches(index: AccessIndex, selector: Selector) -> Set[str]:
    found: Set[str] = set()
    for account_id in index.pending_ids:
        view = index.views[account_id]
        if selector.kind == KIND_ALL:
            found.add(account_id)
        elif getattr(view, 'org_id', '') == selector.org_id:
            if selector.kind == KIND_ORG or selector.ou_id in (getattr(view, 'ou_path', ()) or ()):
                found.add(account_id)
    return found


def _expand(index: AccessIndex, selector: Selector, include_pending: bool) -> Set[str]:
    if selector.kind == KIND_HUB:
        return {HUB_ACCOUNT_ID} if HUB_ACCOUNT_ID in index.ids else set()
    if selector.kind == KIND_ACCOUNT:
        return {selector.value} if selector.value in index.ids else set()     # any status: the factory says why not
    if selector.kind == KIND_HANDLE:
        ids = match_handle(index, selector.value)
        if len(ids) > 1:
            labels = index.label_map()
            raise AmbiguousHandle(selector.value, [(labels.get(i, account_label(index.views[i].alias, i)), i) for i in ids])
        return set(ids)
    if selector.kind == KIND_ALL:
        found = set(index.expandable)
        if HUB_ACCOUNT_ID in index.ids:
            found.add(HUB_ACCOUNT_ID)
    elif selector.kind == KIND_ORG:
        found = set(index.by_org.get(selector.org_id, ()))
    else:
        found = set(index.by_ou.get((selector.org_id, selector.ou_id), ()))
    if include_pending:
        found |= _pending_matches(index, selector)
    return found


def _as_selector(value: Any) -> Selector:
    return value if isinstance(value, Selector) else parse_selector(value)


def resolve(registry: Any, ctx: Any, selectors: Sequence[Selector], *, cap: Optional[int] = MAX_RESOLVED_ACCOUNTS,
            include_pending: bool = False, index: Optional[AccessIndex] = None) -> Resolution:
    """Expand selectors into account ids; AccountNotFound when any selector yields no accessible account.

    The result is the union, de-duplicated, hub first and then in listing order (alias without case, account id).
    `cap` bounds the ids returned (None: no bound, for the scheduled scan); `matched` counts the union before the cap.
    Pass a prebuilt `index` when evaluating many selectors of one caller.
    """
    if not selectors:
        return Resolution(account_ids=(), matched=0, truncated=False, per_selector={})
    if index is None:
        index = build_index(registry, ctx)
    union: Set[str] = set()
    per_selector: Dict[str, int] = {}
    for item in selectors:
        selector = _as_selector(item)
        found = _expand(index, selector, include_pending)
        if not found:
            raise AccountNotFound(selector.value)
        per_selector[selector.value] = len(found)
        union |= found
    ordered = sorted(union, key=lambda i: (i != HUB_ACCOUNT_ID,) + order_key(index.views[i]))
    limit = None if cap is None else max(0, int(cap))
    used = ordered if limit is None else ordered[:limit]
    return Resolution(account_ids=tuple(used), matched=len(ordered), truncated=len(used) < len(ordered),
                      per_selector=per_selector)
