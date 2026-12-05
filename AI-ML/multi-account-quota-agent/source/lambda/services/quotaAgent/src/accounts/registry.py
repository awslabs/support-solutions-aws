# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Account registry stored in the state table.

Layout (all string attributes except lists/maps), one item per account:
  pk=REGISTRY, sk=ACCOUNT#<12-digit id>

Organizations live in the same partition under other prefixes (sk=ORG#<o-id>, sk=ORGOU#<o-id>), which never start with
ACCOUNT#, so listing accounts is a Query on pk=REGISTRY with that prefix and the agent role needs no Scan permission.
The hub account is not stored: it is addressed as '' or 'self' and is always available.

The external id for the spoke role lives only in SSM Parameter Store (SecureString);
the table holds the parameter name, never the value.

Two caches, with different jobs:
  * the listing (all ACCOUNT# items) lives REGISTRY_LIST_CACHE_SECONDS (code default 10, the stack sets 60) plus a random
    0 to 2 s per container; it serves list_accessible, list_page and the summaries;
  * a single account read by `get` lives REGISTRY_CACHE_SECONDS (10) and is always counted from the time it was read,
    also when it was primed from a listing, so the revocation window of allowed_groups and `disabled` stays 10 s.
"""

import base64
import binascii
import bisect
import dataclasses
import json
import logging
import os
import random
import re
import shlex
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

import boto3
from botocore.exceptions import ClientError

from accounts import selection
from accounts.authz import actor_sub, can_use, is_approver
from catalog import default_regions
from accounts.models import (
    ACCOUNT_ID_RE, EXTERNAL_ID_RE, HUB_ACCOUNT_ID, HUB_ADDRESSES, HUB_ALIAS, ORG_STATE_LEFT, REASON_ACCOUNT_NOT_ALLOWED,
    REASON_ORG_NOT_ALLOWED, SOURCE_ORG, STATUS_ACTIVE, STATUS_DISABLED, STATUS_ERROR, STATUS_PENDING_ROLE,
    VALID_STATUSES, AccountAccessError, AccountForbidden, AccountNotAllowed, AccountNotFound, AccountView,
    DirectorySummary, InvalidCursor, OrgDirectoryEntry, OrgManaged, RegistrationResult, VerifyResult, account_label,
    clean_name, decode_ou_tree, is_valid_region,
)

logger = logging.getLogger(__name__)

REGISTRY_PK = 'REGISTRY'
ACCOUNT_PREFIX = 'ACCOUNT#'
ORG_PREFIX = 'ORG#'
ORGOU_PREFIX = 'ORGOU#'
SCHEMA_VERSION = 1
MAX_ALIAS_LEN = 64
MAX_GROUPS = 20
MAX_REGIONS = 30
DEFAULT_PAGE_LIMIT = 100
MAX_PAGE_LIMIT = 200
MAX_SUMMARY_OUS = 10
MAX_PROMPT_OUS = 5
MAX_PROMPT_ORGS = 10
# How long the external id of a shared parameter stays in process memory. One organization parameter serves every
# member, so 1,000 members cost one GetParameter per scan and not 1,000.
EXTERNAL_ID_CACHE_SECONDS = 300
LIST_CACHE_JITTER_SECONDS = 2.0
VERIFY_BACKOFF_BASE_SECONDS = 1800
VERIFY_BACKOFF_MAX_SECONDS = 86400
ROOT_LABEL = 'Root'
_GROUP_RE = re.compile(r'^[A-Za-z0-9_.+=@-]{1,128}\Z')
_ROLE_ARN_RE = re.compile(r'^arn:aws(?:-cn|-us-gov)?:iam::([0-9]{12}):role/[A-Za-z0-9_+=,.@/-]{1,512}\Z')
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f]')

ORG_MANAGED_EXTERNAL_ID = ('The external id of an organization member is the organization\'s. '
                           'See docs/ORGANIZATIONS.md, External id and manual rotation.')


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _partition(region: str) -> str:
    if region.startswith('cn-'):
        return 'aws-cn'
    if region.startswith('us-gov-'):
        return 'aws-us-gov'
    return 'aws'


def _csv(value: str) -> FrozenSet[str]:
    return frozenset(part.strip() for part in (value or '').split(',') if part.strip())


def _seconds(raw: Optional[str], default: float) -> float:
    """A non-negative number of seconds from an environment value; the default when it is unset or not a number."""
    try:
        return max(0.0, float(raw)) if raw not in (None, '') else default
    except ValueError:
        return default


def _sort_key(view: AccountView) -> Tuple[str, str]:
    return (view.alias.lower(), view.account_id)


# -- paging, filtering and summaries over a list of views (pure) -----------------------------------------------------

@dataclasses.dataclass(frozen=True)
class AccountPage:
    views: Tuple[AccountView, ...]
    total: int
    next_token: str


def encode_cursor(view: AccountView) -> str:
    raw = json.dumps([view.alias.lower(), view.account_id], separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def decode_cursor(token: str) -> Tuple[str, str]:
    try:
        padded = token + '=' * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise InvalidCursor('next_token is not valid') from exc
    if not (isinstance(data, list) and len(data) == 2 and all(isinstance(part, str) for part in data)):
        raise InvalidCursor('next_token is not valid')
    return data[0], data[1]


def _matches(view: AccountView, needle: str, org_id: str, ou_id: str, status: str, source: str) -> bool:
    if org_id and view.org_id != org_id:
        return False
    if ou_id and ou_id not in view.ou_path:
        return False
    if status and view.status != status:
        return False
    if source == SOURCE_ORG and view.source != SOURCE_ORG:
        return False
    if source == 'manual' and view.source == SOURCE_ORG:
        return False
    if needle and not (needle in view.alias.lower() or needle in view.org_name.lower() or needle in view.account_id):
        return False
    return True


def page_views(views: Iterable[AccountView], *, q: str = '', org_id: str = '', ou_id: str = '', status: str = '',
               source: str = '', limit: int = DEFAULT_PAGE_LIMIT, cursor: str = '') -> AccountPage:
    """Filter, order and page a listing. Order: the hub first, then (alias without case, account id). The cursor
    is the key of the last row, so a page boundary stays put while rows are added or removed around it."""
    limit = max(1, min(MAX_PAGE_LIMIT, int(limit)))
    needle = (q or '').strip().lower()
    rows = [v for v in views if _matches(v, needle, org_id, ou_id, status, source)]
    hub = [v for v in rows if v.account_id == HUB_ACCOUNT_ID][:1]
    rest = sorted((v for v in rows if v.account_id != HUB_ACCOUNT_ID), key=_sort_key)
    first_page = not cursor
    start = 0
    if cursor:
        after = decode_cursor(cursor)
        if after[1] != HUB_ACCOUNT_ID:      # the hub row precedes every other row whatever its alias
            start = bisect.bisect_right([_sort_key(v) for v in rest], after)
    lead = hub if first_page else []
    chunk = rest[start:start + max(0, limit - len(lead))]
    page = tuple(lead) + tuple(chunk)
    more = start + len(chunk) < len(rest) and bool(page)
    return AccountPage(views=page, total=len(rows), next_token=encode_cursor(page[-1]) if more else '')


OrgInfo = Tuple[str, Mapping[str, str]]     # (alias, {ou id: name})


def member_label(view: AccountView, info: Optional[OrgInfo]) -> str:
    """The text that stands for an organization member in the prompt: the approver's organization alias and where the
    member sits, `Root` or the id of its organizational unit. Never the account's own name, which the account's administrator
    can change at will, and not the name of the OU either: whoever can rename an OU would put a sentence of 64 characters
    into the system prompt. The names are available to the model as data, through list_accounts."""
    alias = clean_name(info[0]) if info else ''
    where = ROOT_LABEL if not view.ou_path else (clean_name(view.ou_id) or 'OU')
    return f'{alias or view.org_id} / {where}'


def prompt_alias(view: AccountView, directory: Mapping[str, OrgInfo]) -> str:
    """The name under which the deployment notes list an account: its alias, or for a member of an organization the label of
    `member_label`. The tools read the same name back (see `labels_for`), so the two must not drift apart."""
    if view.source == SOURCE_ORG and view.account_id != HUB_ACCOUNT_ID:
        return member_label(view, directory.get(view.org_id))
    return view.alias


def _top_ous(members: Sequence[AccountView], info: Optional[OrgInfo]) -> List[Tuple[str, str, int]]:
    """(ou id, name, accessible members) for the OUs directly under the root, largest first."""
    names = info[1] if info else {}
    counts: Dict[str, int] = {}
    for view in members:
        if view.ou_path:
            counts[view.ou_path[0]] = counts.get(view.ou_path[0], 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], names.get(kv[0], kv[0]).lower(), kv[0]))
    return [(ou, names.get(ou) or ou, n) for ou, n in ranked]


def build_directory_summary(views: Sequence[AccountView], directory: Mapping[str, OrgInfo],
                            label_limit: int) -> DirectorySummary:
    """What the system prompt says about the accounts of one caller. `views` is the listing
    of list_accessible: the hub first, then the accessible registered accounts."""
    total = len(views)
    registered = [v for v in views if v.account_id != HUB_ACCOUNT_ID]
    hub = [(v.alias, v.account_id) for v in views if v.account_id == HUB_ACCOUNT_ID][:1]
    individual = [v for v in registered if v.source != SOURCE_ORG]
    if len(registered) <= label_limit:
        labels = tuple(hub) + tuple((prompt_alias(v, directory), v.account_id) for v in registered)
        return DirectorySummary(total=total, labels=labels, individually_registered=len(individual),
                                organizations=(), more_organizations=0, listing_complete=True)
    members: Dict[str, List[AccountView]] = {}
    for view in registered:
        if view.source == SOURCE_ORG and view.status in selection.EXPANDABLE_STATUSES:
            members.setdefault(view.org_id, []).append(view)
    entries = []
    for org_id, org_members in members.items():
        info = directory.get(org_id)
        ranked = _top_ous(org_members, info)
        top = tuple((clean_name(ou) or 'OU', n) for ou, _name, n in ranked[:MAX_PROMPT_OUS])      # ids only: see member_label
        entries.append(OrgDirectoryEntry(org_id=org_id, alias=(clean_name(info[0]) if info else '') or org_id,
                                         accounts=len(org_members), top_ous=top, ou_count=len(ranked)))
    entries.sort(key=lambda e: (-e.accounts, e.alias.lower(), e.org_id))
    labels = tuple(hub) + tuple((v.alias, v.account_id) for v in individual[:label_limit])
    return DirectorySummary(total=total, labels=labels, individually_registered=len(individual),
                            organizations=tuple(entries[:MAX_PROMPT_ORGS]),
                            more_organizations=max(0, len(entries) - MAX_PROMPT_ORGS), listing_complete=False)


def build_accounts_summary(views: Sequence[AccountView], directory: Mapping[str, OrgInfo]) -> Dict[str, Any]:
    """Body of GET /accounts/summary, over the accounts of one caller only: an organization or OU
    with no accessible member is absent, and every count is a count of accessible members."""
    members: Dict[str, List[AccountView]] = {}
    for view in views:
        if view.org_id:
            members.setdefault(view.org_id, []).append(view)
    organizations = []
    for org_id, org_members in members.items():
        info = directory.get(org_id)
        by_status = {STATUS_ACTIVE: 0, STATUS_PENDING_ROLE: 0, STATUS_DISABLED: 0, STATUS_ERROR: 0}
        for view in org_members:
            by_status[view.status] = by_status.get(view.status, 0) + 1
        ous = [{'ou_id': ou, 'name': name, 'accounts': n} for ou, name, n in _top_ous(org_members, info)[:MAX_SUMMARY_OUS]]
        organizations.append({'org_id': org_id, 'alias': (info[0] if info else '') or org_id,
                              'accounts': len(org_members), 'by_status': by_status, 'ous': ous})
    organizations.sort(key=lambda o: (o['alias'].lower(), o['org_id']))
    in_orgs = sum(o['accounts'] for o in organizations)
    return {'total': len(views), 'standalone': len(views) - in_orgs, 'organizations': organizations}


class AccountRegistry:
    def __init__(self, table_name: Optional[str] = None, ddb_resource=None, ssm_client=None,
                 sts_client=None, clock: Callable[[], float] = time.time,
                 jitter: Callable[[], float] = random.random):
        self._table_name = table_name or os.environ.get('STATE_TABLE', '')
        self._ddb = ddb_resource
        self._ssm = ssm_client
        self._sts = sts_client
        self._clock = clock
        self._jitter = jitter
        self._cache_seconds = float(os.environ.get('REGISTRY_CACHE_SECONDS', '10'))
        self._list_cache_seconds = _seconds(os.environ.get('REGISTRY_LIST_CACHE_SECONDS'), 10.0)
        self._views: Dict[str, tuple] = {}
        self._listing: Optional[Tuple[float, Tuple[AccountView, ...]]] = None
        self._directory: Optional[Tuple[float, Dict[str, OrgInfo]]] = None
        self._consistent_next = False
        self._generation = 0         # bumped by every invalidation, so a load that began earlier cannot cache stale rows
        self._external_ids: Dict[str, Tuple[float, str]] = {}
        self._external_id_flights: Dict[str, threading.Lock] = {}     # one lock per parameter: see external_id_for_param
        self._lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._removal_listeners: List[Callable[[str], None]] = []
        self._allow_key: Optional[Tuple[str, str]] = None
        self._allow_lists: Tuple[FrozenSet[str], FrozenSet[str]] = (frozenset(), frozenset())
        self._hub_account_id = os.environ.get('HUB_ACCOUNT_ID', '')
        self._hub_role_arn = os.environ.get('HUB_AGENT_ROLE_ARN', '')
        self._hub_scanner_role_arn = os.environ.get('HUB_SCANNER_ROLE_ARN', '')
        self.default_region = os.environ.get('DEFAULT_REGION') or os.environ.get('AWS_REGION') or 'us-east-1'
        self.spoke_role_name = os.environ.get('SPOKE_ROLE_NAME') or 'MultiAccountQuotaAgentSpokeRole'
        self._ssm_prefix = '/' + (os.environ.get('SSM_PREFIX') or '/multi-account-quota-agent').strip('/')
        self._template_url = os.environ.get('SPOKE_TEMPLATE_URL', '')

    # -- hub identity -------------------------------------------------------

    def _caller_identity(self) -> Dict[str, str]:
        return self._sts_client().get_caller_identity()

    @property
    def hub_account_id(self) -> str:
        if not self._hub_account_id:
            self._hub_account_id = self._caller_identity()['Account']
        return self._hub_account_id

    def hub_agent_role_arn(self) -> str:
        """IAM role ARN the spoke trust policy must name (derived from the caller identity)."""
        if not self._hub_role_arn:
            arn = self._caller_identity()['Arn']  # arn:aws:sts::<acct>:assumed-role/<role>/<session>
            match = re.match(r'^arn:(aws[\w-]*):sts::([0-9]{12}):assumed-role/([^/]+)/', arn)
            if not match:
                raise AccountAccessError(self.hub_account_id, 'The hub role could not be determined.')
            self._hub_role_arn = f'arn:{match.group(1)}:iam::{match.group(2)}:role/{match.group(3)}'
        return self._hub_role_arn

    def hub_scanner_role_arn(self) -> str:
        return self._hub_scanner_role_arn

    def hub_view(self) -> AccountView:
        return AccountView(account_id=HUB_ACCOUNT_ID, alias=HUB_ALIAS,
                           regions=tuple(default_regions()), status=STATUS_ACTIVE)

    # -- shared handles (the organization registry and the sync use the same table, parameters and caches) ------------

    def _table(self):
        if not self._table_name:
            raise RuntimeError('STATE_TABLE is not configured')
        if self._ddb is None:
            self._ddb = boto3.resource('dynamodb', region_name=self.default_region)
        return self._ddb.Table(self._table_name)

    def _ssm_client(self):
        if self._ssm is None:
            self._ssm = boto3.client('ssm', region_name=self.default_region)
        return self._ssm

    def _sts_client(self):
        if self._sts is None:
            self._sts = boto3.client('sts', region_name=self.default_region)
        return self._sts

    table = _table
    ssm = _ssm_client
    sts = _sts_client

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def template_url(self) -> str:
        return self._template_url

    # -- allow-lists (read time, fail closed) -----------------------------------------------------------------------

    def _lists(self) -> Tuple[FrozenSet[str], FrozenSet[str]]:
        key = (os.environ.get('ALLOWED_ORGANIZATION_IDS', ''), os.environ.get('ALLOWED_SPOKE_ACCOUNT_IDS', ''))
        if key != self._allow_key:
            self._allow_lists = (_csv(key[0]), _csv(key[1]))
            self._allow_key = key
        return self._allow_lists

    @property
    def organizations_enabled(self) -> bool:
        return bool(self._lists()[0])

    def allowed_organization_ids(self) -> FrozenSet[str]:
        return self._lists()[0]

    def account_allowed(self, account_id: str, existing: Optional[AccountView] = None) -> bool:
        """May this account be used by id? True while organizations are off (IAM covers a plain list); otherwise
        true when no spoke list is set, or the id is listed, or the account belongs to an allowed organization."""
        organizations, spokes = self._lists()
        if not organizations or not spokes or account_id in spokes:
            return True
        return bool(existing is not None and existing.org_id and existing.org_id in organizations)

    def _enforce(self, view: AccountView) -> AccountView:
        """Apply both allow-lists to a stored view, whatever its stored status: removing an id from the parameter
        (or emptying it) stops the use of those accounts at once, not at the next sync."""
        organizations = self._lists()[0]
        if view.source == SOURCE_ORG:
            if view.org_id not in organizations:
                return dataclasses.replace(view, status=STATUS_DISABLED, disabled_reason=REASON_ORG_NOT_ALLOWED)
        elif organizations and not self.account_allowed(view.account_id, view):
            return dataclasses.replace(view, status=STATUS_DISABLED, disabled_reason=REASON_ACCOUNT_NOT_ALLOWED)
        return view

    # -- reads --------------------------------------------------------------

    @staticmethod
    def _config_key(account_id: str) -> Dict[str, str]:
        return {'pk': REGISTRY_PK, 'sk': f'{ACCOUNT_PREFIX}{account_id}'}

    def _to_view(self, item: Dict[str, Any]) -> AccountView:
        """The view of a stored item exactly as stored. The allow-lists are applied when a view is served (_enforce),
        never when it is cached, so a list that changes takes effect on the next read."""
        status = str(item.get('status') or STATUS_ACTIVE)
        view = AccountView(
            account_id=str(item['account_id']),
            alias=str(item.get('alias') or item['account_id']),
            role_arn=str(item.get('role_arn') or ''),
            external_id_param=str(item.get('external_id_param') or ''),
            regions=tuple(str(r) for r in item.get('regions') or ()),
            allowed_groups=tuple(str(g) for g in item.get('allowed_groups') or ()),
            status=status if status in VALID_STATUSES else STATUS_ERROR,
            tags={str(k): str(v) for k, v in (item.get('tags') or {}).items()},
            created_at=str(item.get('created_at') or ''),
            created_by=str(item.get('created_by') or ''),
            last_verified_at=str(item.get('last_verified_at') or ''),
            last_error=str(item.get('last_error') or ''),
            source=str(item.get('source') or ''),
            org_id=str(item.get('org_id') or ''),
            ou_id=str(item.get('ou_id') or ''),
            ou_path=tuple(str(p) for p in item.get('ou_path') or ()),
            org_name=str(item.get('org_name') or ''),
            org_state=str(item.get('org_state') or ''),
            disabled_reason=str(item.get('disabled_reason') or ''),
        )
        return view

    def _get_item(self, account_id: str) -> Optional[Dict[str, Any]]:
        """The stored item as it is (no allow-list enforcement), read consistently."""
        return self._table().get_item(Key=self._config_key(account_id), ConsistentRead=True).get('Item')

    def _fetch(self, account_id: str) -> Optional[AccountView]:
        """Registered account or None. Cached briefly; the cache is dropped on every local write."""
        now = self._clock()
        with self._lock:
            cached = self._views.get(account_id)
        if cached and cached[0] > now:
            return cached[1]
        item = self._get_item(account_id)
        view = self._to_view(item) if item else None
        with self._lock:
            self._views[account_id] = (now + self._cache_seconds, view)
        return view

    def _query_accounts(self, consistent: bool) -> List[AccountView]:
        table = self._table()
        views: List[AccountView] = []
        kwargs: Dict[str, Any] = {
            'KeyConditionExpression': 'pk = :pk AND begins_with(sk, :prefix)',
            'ExpressionAttributeValues': {':pk': REGISTRY_PK, ':prefix': ACCOUNT_PREFIX}, 'ConsistentRead': consistent,
        }
        while True:
            page = table.query(**kwargs)
            views.extend(self._to_view(item) for item in page.get('Items', []))
            if not page.get('LastEvaluatedKey'):
                break
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']
        views.sort(key=_sort_key)
        return views

    def _all(self) -> Tuple[AccountView, ...]:
        """Every registered account, in listing order, from the cache or from one paginated Query per expiry.

        The read is eventually consistent (the cache lifetime dwarfs the replication lag and a consistent read of a
        1,000-member registry costs about 225 read units), except the first one after a local write.
        """
        with self._lock:
            cached = self._listing
        if cached and cached[0] > self._clock():
            return cached[1]
        with self._load_lock:             # one Query per expiry, however many threads arrive together
            with self._lock:
                cached = self._listing
                consistent = self._consistent_next
                generation = self._generation
            if cached and cached[0] > self._clock():
                return cached[1]
            loaded_at = self._clock()
            views = tuple(self._query_accounts(consistent))
            lifetime = self._list_cache_seconds + (self._jitter() * LIST_CACHE_JITTER_SECONDS
                                                   if self._list_cache_seconds else 0.0)
            with self._lock:
                if generation == self._generation:      # nothing was written and invalidated while the Query ran
                    self._listing = (loaded_at + lifetime, views)
                    self._consistent_next = False
                    prime_until = loaded_at + self._cache_seconds
                    for view in views:   # a view read through the listing is as old as the listing read, no older
                        self._views[view.account_id] = (prime_until, view)
            return views

    def invalidate_listing(self, *, all_views: bool = False) -> None:
        """Drop the cached listing and the organization names; the next listing read is consistent. `all_views`
        also drops every per-account view, for a change that touches many accounts (an organization put or delete)."""
        with self._lock:
            self._listing = None
            self._directory = None
            self._consistent_next = True
            self._generation += 1
            if all_views:
                self._views.clear()

    def all_views(self) -> List[AccountView]:
        """Every registered account as it reads now: the cached listing with the allow-lists applied."""
        return [self._enforce(v) for v in self._all()]

    def list_accessible(self, ctx) -> List[AccountView]:
        return [self.hub_view()] + [v for v in self.all_views() if can_use(ctx, v)]

    def list_page(self, ctx, *, q: str = '', org_id: str = '', ou_id: str = '', status: str = '', source: str = '',
                  limit: int = DEFAULT_PAGE_LIMIT, cursor: str = '') -> AccountPage:
        """One page of the accessible accounts (the hub first), filtered; raises InvalidCursor for a bad cursor."""
        return page_views(self.list_accessible(ctx), q=q, org_id=org_id, ou_id=ou_id, status=status, source=source,
                          limit=limit, cursor=cursor)

    def members(self, ctx, org_id: str, ou_id: str = '', *, include_pending: bool = False) -> List[AccountView]:
        """The accessible members of an organization (or of one OU, descendants included) that an expansion would
        use: active or in error, plus pending_role when asked."""
        allowed = selection.EXPANDABLE_STATUSES + ((STATUS_PENDING_ROLE,) if include_pending else ())
        return [v for v in self.all_views() if v.org_id == org_id and v.status in allowed
                and (not ou_id or ou_id in v.ou_path) and can_use(ctx, v)]

    def resolve_selectors(self, ctx, selectors, *, cap: Optional[int] = selection.MAX_RESOLVED_ACCOUNTS,
                          include_pending: bool = False) -> selection.Resolution:
        return selection.resolve(self, ctx, selectors, cap=cap, include_pending=include_pending)

    def _org_directory(self) -> Dict[str, OrgInfo]:
        """organization id -> (alias, OU names) for the prompt and the summaries; cached with the listing."""
        now = self._clock()
        with self._lock:
            cached = self._directory
        if cached and cached[0] > now:
            return cached[1]
        table = self._table()
        directory: Dict[str, OrgInfo] = {}
        try:
            query: Dict[str, Any] = {'KeyConditionExpression': 'pk = :pk AND begins_with(sk, :prefix)',
                                     'ExpressionAttributeValues': {':pk': REGISTRY_PK, ':prefix': ORG_PREFIX}}
            while True:
                page = table.query(**query)
                for item in page.get('Items', []):
                    org_id = str(item.get('org_id') or '')
                    if not org_id:
                        continue
                    tree = table.get_item(Key={'pk': REGISTRY_PK, 'sk': f'{ORGOU_PREFIX}{org_id}'}).get('Item') or {}
                    names = {n['id']: str(n.get('name') or '') for n in decode_ou_tree(tree.get('tree', b''))}
                    directory[org_id] = (str(item.get('alias') or ''), names)
                if not page.get('LastEvaluatedKey'):
                    break
                query['ExclusiveStartKey'] = page['LastEvaluatedKey']
        except ClientError as exc:
            logger.warning('Could not read organization names: %s', exc.response.get('Error', {}).get('Code', ''))
            return {}
        with self._lock:
            self._directory = (now + max(self._list_cache_seconds, 1.0), directory)
        return directory

    def _directory_for(self, views: Sequence[AccountView]) -> Dict[str, OrgInfo]:
        return self._org_directory() if any(v.org_id for v in views) else {}

    def directory_summary(self, ctx, *, label_limit: int = 20) -> DirectorySummary:
        """The bounded description of the caller's accounts for the system prompt; no per-turn Query."""
        views = self.list_accessible(ctx)
        return build_directory_summary(views, self._directory_for(views), label_limit)

    def labels_for(self, views: Sequence[AccountView]) -> Dict[str, str]:
        """account id -> the label the deployment notes print for the account (`alias (…1234)`, the hub as
        `alias (account_id: self)`), for the names of the organizations that this registry knows."""
        directory = self._directory_for(views)
        return {v.account_id: account_label(prompt_alias(v, directory), v.account_id) for v in views}

    def resolve_handle(self, ctx, text: Any) -> str:
        """The ID (`self` for the hub) of the one account the caller may use that `text` names: an alias, a label as the notes
        print it, `…1234` or the last four digits. AccountNotFound when it names none, AmbiguousHandle when it names several."""
        return selection.resolve_handle(self, ctx, text)

    def accounts_summary(self, ctx) -> Dict[str, Any]:
        """Body of GET /accounts/summary: counts over the accounts the caller may use, nothing else."""
        views = self.list_accessible(ctx)
        return build_accounts_summary(views, self._directory_for(views))

    def get(self, ctx, account_id: str) -> AccountView:
        if account_id in HUB_ADDRESSES:
            return self.hub_view()
        if not ACCOUNT_ID_RE.match(account_id):
            raise AccountNotFound(account_id)
        view = self._fetch(account_id)
        if view is None:
            raise AccountNotFound(account_id)
        view = self._enforce(view)
        if not can_use(ctx, view):
            raise AccountForbidden(account_id)
        return view

    def get_external_id(self, view: AccountView) -> str:
        return self.external_id_for_param(view.external_id_param, view.account_id)

    def external_id_for_param(self, param: str, label: str = '') -> str:
        """The external id stored in one SSM parameter, kept in process memory for EXTERNAL_ID_CACHE_SECONDS so that
        the members of an organization, which share one parameter, cost one GetParameter and not one each."""
        now = self._clock()
        with self._lock:
            cached = self._external_ids.get(param)
            if cached and cached[0] > now:
                return cached[1]
            flight = self._external_id_flights.setdefault(param, threading.Lock())
        # One read at a time per parameter: the scan's worker threads all ask for the shared parameter of an organization
        # at the same moment, and without this every one of them would miss the empty memo and read it.
        with flight:
            now = self._clock()
            with self._lock:
                cached = self._external_ids.get(param)
            if cached and cached[0] > now:
                return cached[1]
            try:
                response = self._ssm_client().get_parameter(Name=param, WithDecryption=True)
            except ClientError as exc:
                code = exc.response.get('Error', {}).get('Code', '')
                logger.warning('External id lookup failed for %s: %s', label or 'a parameter', code)
                raise AccountAccessError(label, 'The external id for this account is not available.')
            value = response['Parameter']['Value']
            with self._lock:
                self._external_ids[param] = (now + EXTERNAL_ID_CACHE_SECONDS, value)
            return value

    def invalidate_external_ids(self, param: Optional[str] = None) -> None:
        """Forget one cached external id (or all): after a rotation, a removal or a denied assumption."""
        with self._lock:
            if param is None:
                self._external_ids.clear()
            else:
                self._external_ids.pop(param, None)

    # -- writes -------------------------------------------------------------

    def external_id_param_name(self, account_id: str) -> str:
        return f'{self._ssm_prefix}/accounts/{account_id}/external-id'

    def _invalidate(self, account_id: str) -> None:
        with self._lock:
            self._views.pop(account_id, None)

    @staticmethod
    def _require_approver(ctx, what: str) -> None:
        if not is_approver(ctx):
            raise AccountForbidden('', f'Only quota approvers can {what}.')

    def _validated_fields(self, account_id: str, alias: str, regions, allowed_groups, role_arn,
                          external_id: Optional[str] = None) -> Dict[str, Any]:
        if not ACCOUNT_ID_RE.match(account_id or ''):
            raise ValueError('account_id must be a 12-digit AWS account id')
        alias = _CONTROL_CHARS_RE.sub('', str(alias or '')).strip()
        if not alias or len(alias) > MAX_ALIAS_LEN:
            raise ValueError(f'alias is required and must be at most {MAX_ALIAS_LEN} characters')
        regions = list(dict.fromkeys(regions or [self.default_region]))
        if len(regions) > MAX_REGIONS or not all(is_valid_region(r) for r in regions):
            raise ValueError('regions must be valid AWS region names')
        allowed_groups = list(dict.fromkeys(allowed_groups or []))
        if len(allowed_groups) > MAX_GROUPS or not all(_GROUP_RE.match(g) for g in allowed_groups):
            raise ValueError('allowed_groups must be Cognito group names')
        if role_arn:
            match = _ROLE_ARN_RE.match(role_arn)
            if not match or match.group(1) != account_id:
                raise ValueError('role_arn must be an IAM role ARN in the registered account')
        else:
            role_arn = f'arn:{_partition(regions[0])}:iam::{account_id}:role/{self.spoke_role_name}'
        if external_id is not None and not EXTERNAL_ID_RE.match(external_id):
            raise ValueError('external_id must be 16 to 64 characters from A-Z a-z 0-9 + = , . @ : / -')
        return {'alias': alias, 'regions': regions, 'allowed_groups': allowed_groups, 'role_arn': role_arn}

    def _names_organization_param(self, item: Dict[str, Any], account_id: str) -> bool:
        """True when the item's external id is an organization's (a live member, or an account converted from one)."""
        param = str(item.get('external_id_param') or '')
        return bool(item.get('org_id')) and bool(param) and param != self.external_id_param_name(account_id)

    def register(self, ctx, account_id: str, *, alias: str, regions: Optional[List[str]] = None,
                 allowed_groups: Optional[List[str]] = None, role_arn: Optional[str] = None,
                 rotate_external_id: bool = False, external_id: Optional[str] = None) -> RegistrationResult:
        """Register or update a spoke. A caller-supplied external_id is stored as given; otherwise one is
        generated when the account is new (or on rotation). The id is returned only when it was set by this call.

        An organization member is converted to a manual account (`source` removed, the organization attributes stay
        and keep being refreshed by the sync); its external id is the organization's, so none is generated, stored or
        returned, and asking for one is refused (OrgManaged).
        """
        self._require_approver(ctx, 'register accounts')
        fields = self._validated_fields(account_id, alias, regions, allowed_groups, role_arn, external_id)
        self._invalidate(account_id)
        existing_item = self._get_item(account_id)
        existing = self._to_view(existing_item) if existing_item else None
        if not self.account_allowed(account_id, existing):
            raise AccountNotAllowed(account_id)
        shared_param = existing_item is not None and self._names_organization_param(existing_item, account_id)
        if shared_param and (external_id is not None or rotate_external_id):
            raise OrgManaged(account_id, ORG_MANAGED_EXTERNAL_ID)
        param = str(existing_item.get('external_id_param')) if shared_param else self.external_id_param_name(account_id)
        if not shared_param:
            if external_id is None and (existing is None or rotate_external_id):
                external_id = uuid.uuid4().hex
            if external_id is not None:
                self._ssm_client().put_parameter(Name=param, Value=external_id, Type='SecureString', Overwrite=True)
                self.invalidate_external_ids(param)
        if existing_item is None:
            item = {
                **self._config_key(account_id), 'account_id': account_id, **fields,
                'external_id_param': param, 'status': STATUS_ACTIVE, 'tags': {},
                'created_at': _now_iso(), 'created_by': actor_sub(ctx), 'last_verified_at': '', 'last_error': '',
                'schema_version': SCHEMA_VERSION,
            }
            self._table().put_item(Item=item)
        else:
            item = self._update_existing(account_id, fields, param, convert=existing_item.get('source') == SOURCE_ORG)
        self._invalidate(account_id)
        self.invalidate_listing()
        view = self._to_view(item)
        return RegistrationResult(
            account=view, created=existing is None, external_id=external_id,
            spoke_template_url=self._template_url,
            deploy_command=self._deploy_command(view, external_id) if external_id else None,
            converted_from_org=bool(existing_item and existing_item.get('source') == SOURCE_ORG))

    def _update_existing(self, account_id: str, fields: Dict[str, Any], param: str, *, convert: bool) -> Dict[str, Any]:
        """Change the configuration of a stored account without touching any other attribute (a sync or a status
        flip that lands meanwhile is not lost)."""
        names = {'#a': 'alias', '#r': 'regions', '#g': 'allowed_groups', '#ro': 'role_arn', '#p': 'external_id_param'}
        values = {':a': fields['alias'], ':r': fields['regions'], ':g': fields['allowed_groups'],
                  ':ro': fields['role_arn'], ':p': param}
        expression = 'SET #a = :a, #r = :r, #g = :g, #ro = :ro, #p = :p'
        if convert:
            names['#src'] = 'source'
            expression += ' REMOVE #src'
        response = self._table().update_item(
            Key=self._config_key(account_id), UpdateExpression=expression, ExpressionAttributeNames=names,
            ExpressionAttributeValues=values, ConditionExpression='attribute_exists(pk)', ReturnValues='ALL_NEW')
        return response['Attributes']

    def _deploy_command(self, view: AccountView, external_id: str) -> str:
        role_name = view.role_arn.rsplit('/', 1)[-1]
        # With a template URL the command downloads the file into the working directory first, so it names the bare file. Without
        # one it names the file of the solution, like the SpokeDeployCommand stack output: run it from the root of the solution.
        template_file = 'multi-account-quota-agent-spoke.template.yaml' if self._template_url else 'spoke/multi-account-quota-agent-spoke.template.yaml'
        deploy = (
            'aws cloudformation deploy --stack-name multi-account-quota-agent-spoke '
            f'--template-file {template_file} --capabilities CAPABILITY_NAMED_IAM '
            f'--parameter-overrides HubAccountId={self.hub_account_id} '
            f'HubAgentRoleArn={shlex.quote(self.hub_agent_role_arn())} '
            f'ExternalId={shlex.quote(external_id)} SpokeRoleName={shlex.quote(role_name)}')
        if self._hub_scanner_role_arn:
            # the scheduled fleet scan assumes the spoke role with its own role, so the trust policy must name it too
            deploy += f' HubScannerRoleArn={shlex.quote(self._hub_scanner_role_arn)}'
        if self._template_url:
            return f'curl -sSfo multi-account-quota-agent-spoke.template.yaml {shlex.quote(self._template_url)} && {deploy}'
        return deploy

    def _member_is_removable(self, item: Dict[str, Any]) -> bool:
        """A live organization member is managed by its organization; one that left or closed, or whose organization
        is gone, may be removed by hand."""
        if item.get('org_state') in (ORG_STATE_LEFT, 'CLOSED'):
            return True
        org = self._table().get_item(Key={'pk': REGISTRY_PK, 'sk': f'{ORG_PREFIX}{item.get("org_id", "")}'},
                                     ConsistentRead=True).get('Item')
        return org is None

    def remove(self, ctx, account_id: str) -> bool:
        self._require_approver(ctx, 'remove accounts')
        if not ACCOUNT_ID_RE.match(account_id or ''):
            raise AccountNotFound(account_id)
        table = self._table()
        current = self._get_item(account_id)
        if current is not None and current.get('source') == SOURCE_ORG and not self._member_is_removable(current):
            raise OrgManaged(account_id, f'This account is managed by organization {current.get("org_id", "")}. '
                                         'Exclude it in the organization configuration.')
        deleted = table.delete_item(Key=self._config_key(account_id), ReturnValues='ALL_OLD').get('Attributes')
        own_param = self.external_id_param_name(account_id)
        stored_param = str((deleted or {}).get('external_id_param') or '')
        if stored_param in ('', own_param):      # never the parameter of an organization that other members share
            try:
                self._ssm_client().delete_parameter(Name=own_param)
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ParameterNotFound':
                    raise
        self.invalidate_external_ids(own_param)
        self._invalidate(account_id)
        self.invalidate_listing()
        self.notify_removed(account_id)
        return deleted is not None

    def add_removal_listener(self, listener: Callable[[str], None]) -> None:
        self._removal_listeners.append(listener)

    def notify_removed(self, account_id: str) -> None:
        """Tell the listeners (the client factory evicts cached credentials) that an account is gone."""
        self._invalidate(account_id)
        for listener in self._removal_listeners:
            listener(account_id)

    def mark_status(self, account_id: str, status: str, *, error: str = '', verified: bool = False,
                    expected_from: Optional[Sequence[str]] = None) -> None:
        """Record the outcome of a role assumption. Never creates an item for a removed account.

        With `expected_from` the write is a compare-and-set: it applies only while the stored status is one of
        those, so a stale view can never overwrite a status that a sync wrote meanwhile (a late `active` does not
        resurrect a `disabled` member).
        """
        names = {'#s': 'status', '#e': 'last_error'}
        values: Dict[str, Any] = {':s': status, ':e': error[:300]}
        expression = 'SET #s = :s, #e = :e'
        if verified:
            expression += ', last_verified_at = :v REMOVE verify_failures, next_verify_after'
            values[':v'] = _now_iso()
        condition = 'attribute_exists(pk)'
        if expected_from:
            placeholders = []
            for position, expected in enumerate(expected_from):
                values[f':x{position}'] = expected
                placeholders.append(f':x{position}')
            condition += f' AND #s IN ({", ".join(placeholders)})'
        try:
            self._table().update_item(
                Key=self._config_key(account_id), UpdateExpression=expression, ConditionExpression=condition,
                ExpressionAttributeNames=names, ExpressionAttributeValues=values)
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                logger.warning('Could not record status for %s: %s', account_id, exc)
        self._invalidate(account_id)

    def mark_verify_failure(self, account_id: str, now: Optional[float] = None, *, error: str = '') -> None:
        """Count one failed verification of a pending_role member and schedule the next try with a back-off of
        min(1800 * 2^(n-1), 86400) seconds. Never creates an item for a removed account."""
        now = self._clock() if now is None else now
        table = self._table()
        try:
            response = table.update_item(
                Key=self._config_key(account_id), ConditionExpression='attribute_exists(pk)',
                UpdateExpression='SET verify_failures = if_not_exists(verify_failures, :zero) + :one, #e = :e',
                ExpressionAttributeNames={'#e': 'last_error'},
                ExpressionAttributeValues={':zero': 0, ':one': 1, ':e': error[:300]}, ReturnValues='UPDATED_NEW')
            failures = int(response['Attributes']['verify_failures'])
            delay = min(VERIFY_BACKOFF_BASE_SECONDS * 2 ** (failures - 1), VERIFY_BACKOFF_MAX_SECONDS)
            table.update_item(
                Key=self._config_key(account_id), ConditionExpression='attribute_exists(pk)',
                UpdateExpression='SET next_verify_after = :n', ExpressionAttributeValues={':n': int(now + delay)})
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                logger.warning('Could not record a failed verification for %s: %s', account_id, exc)
        self._invalidate(account_id)

    def verify(self, ctx, account_id: str, factory=None) -> VerifyResult:
        """Assume the role, confirm the identity and make one Service Quotas call."""
        self._require_approver(ctx, 'verify accounts')
        view = self.get(ctx, account_id)
        if view.is_hub:
            identity = self._caller_identity()
            return VerifyResult(view.account_id, True, STATUS_ACTIVE, _now_iso(), identity_arn=identity['Arn'],
                                regions_checked=(self.default_region,))
        if view.status == STATUS_DISABLED:
            return VerifyResult(view.account_id, False, STATUS_DISABLED, _now_iso(), error='This account is disabled.')
        if factory is None:
            from accounts.factory import get_client_factory
            factory = get_client_factory()
        region = view.regions[0] if view.regions else self.default_region
        try:
            sts = factory.client_for_account(view, 'sts', region, ctx=ctx, fresh=True)
            identity = sts.get_caller_identity()
            if identity.get('Account') != view.account_id:
                raise AccountAccessError(view.account_id, 'The role belongs to a different account.')
            sq = factory.client_for_account(view, 'service-quotas', region, ctx=ctx)
            sq.list_services(MaxResults=1)
        except AccountAccessError as exc:
            return self._verify_failed(view, exc.reason)
        except ClientError as exc:
            code = exc.response.get('Error', {}).get('Code', 'Unknown')
            return self._verify_failed(view, f'The role was assumed but a read-only call failed ({code}).')
        self.mark_status(account_id, STATUS_ACTIVE, verified=True,
                         expected_from=(STATUS_ACTIVE, STATUS_ERROR, STATUS_PENDING_ROLE))
        self.invalidate_listing()    # an approver who verifies an account expects to see its new status at once
        return VerifyResult(account_id, True, STATUS_ACTIVE, _now_iso(), identity_arn=identity.get('Arn', ''),
                            regions_checked=(region,))

    def _verify_failed(self, view: AccountView, reason: str) -> VerifyResult:
        if view.status == STATUS_PENDING_ROLE:   # discovered, role not there yet: stays pending, retried with a back-off
            self.mark_verify_failure(view.account_id, error=reason)
            self.invalidate_listing()
            return VerifyResult(view.account_id, False, STATUS_PENDING_ROLE, _now_iso(), error=reason)
        self.mark_status(view.account_id, STATUS_ERROR, error=reason, expected_from=(STATUS_ACTIVE, STATUS_ERROR))
        self.invalidate_listing()
        return VerifyResult(view.account_id, False, STATUS_ERROR, _now_iso(), error=reason)
