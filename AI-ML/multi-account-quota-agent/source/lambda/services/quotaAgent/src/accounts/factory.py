# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Client factory: the only place in Multi-Account Quota Agent that creates AWS clients for quota data.

client(service, account_id=..., region=...) authorizes the caller through the registry,
validates the region, and returns a client built from the hub's own credentials (hub
account) or from credentials of a read-only role assumed in the spoke account.

Memory: a client built from a Session of its own retains about 8.4 MB, one built from a shared Session
about 0.24 MB. Every client is therefore made by ONE process-wide Session that holds no credentials (assumed-role keys
are passed per client), and a Session is not safe for concurrent use, so every `session.client(...)` call runs under
one lock. A credentials entry keeps at most MAX_CLIENTS_PER_ENTRY clients.
"""

import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from accounts import authz
from accounts.authz import actor_sub
from accounts.models import (
    ACCOUNT_ID_RE, HUB_ADDRESSES, ORG_SYNC_SUB, SCAN_ACTOR_SUB, STATUS_ACTIVE, STATUS_DISABLED, STATUS_ERROR,
    STATUS_PENDING_ROLE, AccountAccessError, AccountView, is_valid_region,
)
from accounts.registry import AccountRegistry
from audit.writer import AuditWriter
from observability.metrics import emit_metric

logger = logging.getLogger(__name__)

# Services with one global endpoint in a fixed Region (the Region is forced). A spoke registered without that Region can still use
# them, because the Region is not a scan target the operator enabled; account authorization is unchanged.
GLOBAL_ENDPOINT_SERVICES = {'support': 'us-east-1'}

CLIENT_CONFIG = Config(connect_timeout=3, read_timeout=10,
                       retries={'max_attempts': 3, 'mode': 'standard'}, user_agent_extra='multi-account-quota-agent')

CACHE_SIZE = 128
MAX_CLIENTS_PER_ENTRY = 8
REFRESH_MARGIN_SECONDS = 300
# The synthetic actors of the two background jobs. A scan or a sync touches up to a thousand accounts, so the
# per-fill `account.assume_role` audit event is replaced by the summary counts in fleet.scan_completed and
# organizations.synced, and neither actor rewrites the status of an account when its own role is denied.
QUIET_ASSUME_AUDIT_SUBS = frozenset({ORG_SYNC_SUB, SCAN_ACTOR_SUB})
SESSION_SECONDS = 3600
_SESSION_NAME_BAD_CHARS = re.compile(r'[^A-Za-z0-9+=,.@-]')
_TAG_BAD_CHARS = re.compile(r'[^\w\s.:/=+@-]')
_DENIED_CODES = {'AccessDenied', 'AccessDeniedException', 'NoSuchEntity', 'InvalidClientTokenId'}

_ASSUME_FAILED = ('The Multi-Account Quota Agent role could not be assumed in this account. Check that the spoke '
                  'stack is deployed and that its trust policy and external id match.')
_ASSUME_TRANSIENT = 'The role could not be assumed right now. Try again shortly.'


def _emit_assume_failed(account_id: str, code: str) -> None:
    """One data point per failure, by error code only. An account dimension would make one billable series for every account
    that has a role problem (a thousand of them after a bad rollout), and the error code is what an alarm needs; the id of
    the account is in the log line that goes with every failure."""
    emit_metric('AssumeRoleFailed', 1, 'Count', {'ErrorCode': code})


def _audit_assume(ctx, account_id: str, region: str) -> None:
    AuditWriter().record(ctx, 'account.assume_role', outcome='success',
                         resource={'account_id': account_id, 'region': region})


def session_name(sub: str) -> str:
    return 'qs-' + (_SESSION_NAME_BAD_CHARS.sub('-', sub or 'unknown')[:20])


def _tag_value(value: str) -> str:
    return _TAG_BAD_CHARS.sub('-', value or '')[:256]


_SESSION: Optional[boto3.session.Session] = None
_SESSION_LOCK = threading.Lock()


def shared_session() -> boto3.session.Session:
    """The process-wide Session. Callers hold _SESSION_LOCK while they use it to make a client."""
    global _SESSION
    if _SESSION is None:
        _SESSION = boto3.session.Session()
    return _SESSION


class _Cached:
    """Assumed-role credentials plus the clients built from them (client creation costs ~80 ms of CPU). At most
    MAX_CLIENTS_PER_ENTRY clients are kept; the least recently used one is dropped."""
    __slots__ = ('credentials', 'expires_at', 'clients')

    def __init__(self, credentials: Dict[str, str], expires_at: float):
        self.credentials = credentials
        self.expires_at = expires_at
        self.clients: 'OrderedDict[Tuple[str, str], Any]' = OrderedDict()


class ClientFactory:
    def __init__(self, registry: Optional[AccountRegistry] = None, sts_client=None,
                 clock: Callable[[], float] = time.time,
                 audit: Callable[[Any, str, str], None] = _audit_assume):
        self.registry = registry or AccountRegistry(clock=clock)
        self._sts = sts_client
        self._clock = clock
        self._audit = audit
        self._cache: 'OrderedDict[Tuple[str, str], _Cached]' = OrderedDict()
        self._hub_clients: 'OrderedDict[Tuple[str, str], Any]' = OrderedDict()
        self._lock = threading.Lock()
        self._fill_locks: Dict[Tuple[str, str], threading.Lock] = {}
        self.registry.add_removal_listener(self.evict_account)

    # -- public ---------------------------------------------------------

    @property
    def default_region(self) -> str:
        return self.registry.default_region

    def accounts_for_ctx(self, ctx) -> List[AccountView]:
        return self.registry.list_accessible(ctx)

    def resolve(self, account_id: str = '', region: str = '', ctx=None, *,
                enforce_regions: bool = True) -> Tuple[AccountView, str]:
        """Authorize and validate a target. Raises AccountAccessError; creates nothing.

        `enforce_regions=False` skips only the "region is enabled for this account" check, for services whose
        single endpoint lives in a fixed Region; the account authorization and disabled check still apply.
        """
        ctx = ctx if ctx is not None else authz.current_context()
        view = self.registry.get(ctx, self._address(ctx, account_id))
        # The hub's regions are the scan set (SCAN_REGIONS); an unqualified call still uses the stack Region.
        region = region or (self.default_region if view.is_hub or not view.regions else view.regions[0])
        if not is_valid_region(region):
            raise AccountAccessError(view.account_id, f'"{region[:40]}" is not a valid AWS region name.')
        if enforce_regions and not view.is_hub and region not in view.regions:
            raise AccountAccessError(
                view.account_id, f'Region {region} is not enabled for this account. '
                                 f'Enabled: {", ".join(view.regions) or "none"}.')
        if view.status == STATUS_DISABLED:
            raise AccountAccessError(view.account_id, 'This account is disabled.')
        return view, region

    def _address(self, ctx, account_id: str) -> str:
        """The ID of the account that `account_id` names. An ID or `self` is itself; anything else is a name (an alias, a label
        as the deployment notes print it, `…1234`) that is looked up among the accounts the caller may use, with the same refusal
        for a name that fits none as for an unknown ID."""
        if not isinstance(account_id, str) or account_id in HUB_ADDRESSES or ACCOUNT_ID_RE.match(account_id):
            return account_id
        resolve = getattr(self.registry, 'resolve_handle', None)
        return resolve(ctx, account_id) if resolve is not None else account_id

    def client(self, service: str, *, account_id: str = '', region: str = ''):
        ctx = authz.current_context()
        fixed_region = GLOBAL_ENDPOINT_SERVICES.get(service)
        view, region = self.resolve(account_id, fixed_region or region, ctx, enforce_regions=fixed_region is None)
        return self.client_for_account(view, service, region, ctx=ctx)

    def client_for_account(self, view: AccountView, service: str, region: str, *, ctx=None, fresh: bool = False):
        """Client for an already-authorized account; `fresh` bypasses the credential cache."""
        key = (service, region)
        if view.is_hub:
            return self._memo(self._hub_clients, key, lambda: self._build(service, region))
        ctx = ctx if ctx is not None else authz.current_context()
        entry = self._entry(view, ctx, region, fresh)
        return self._memo(entry.clients, key, lambda: self._build(service, region, entry.credentials),
                          limit=MAX_CLIENTS_PER_ENTRY)

    @staticmethod
    def _build(service: str, region: str, credentials: Optional[Dict[str, str]] = None):
        """One client from the shared Session. Hub clients carry no keys, so they use the default credential chain."""
        keys = {} if credentials is None else {
            'aws_access_key_id': credentials['AccessKeyId'], 'aws_secret_access_key': credentials['SecretAccessKey'],
            'aws_session_token': credentials['SessionToken']}
        with _SESSION_LOCK:      # a Session is not safe for concurrent use; the clients it makes are
            return shared_session().client(service, region_name=region, config=CLIENT_CONFIG, **keys)

    def _memo(self, store: Dict[Tuple[str, str], Any], key: Tuple[str, str], build: Callable[[], Any],
              limit: Optional[int] = None):
        with self._lock:
            if key in store:
                if limit is not None:
                    store.move_to_end(key)
                return store[key]
            client = store[key] = build()
            while limit is not None and len(store) > limit:
                store.popitem(last=False)
            return client

    def evict_account(self, account_id: str) -> None:
        with self._lock:
            for key in [k for k in self._cache if k[0] == account_id]:
                del self._cache[key]

    # -- credentials ------------------------------------------------------

    def _entry(self, view: AccountView, ctx, region: str, fresh: bool) -> _Cached:
        key = (view.account_id, actor_sub(ctx))
        if not fresh:
            cached = self._cached(key)
            if cached:
                return cached
        with self._fill_lock(key):
            if not fresh:
                cached = self._cached(key)
                if cached:
                    return cached
            entry = _Cached(*self._assume(view, ctx))
            with self._lock:
                self._cache[key] = entry
                self._cache.move_to_end(key)
                while len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)
            self._after_assume(view, ctx, region)
            return entry

    def _fill_lock(self, key: Tuple[str, str]) -> threading.Lock:
        with self._lock:
            return self._fill_locks.setdefault(key, threading.Lock())

    def _cached(self, key: Tuple[str, str]) -> Optional[_Cached]:
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if entry.expires_at - REFRESH_MARGIN_SECONDS <= self._clock():
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return entry

    def _sts_client(self):
        if self._sts is None:
            with _SESSION_LOCK:
                self._sts = shared_session().client('sts', region_name=self.default_region, config=CLIENT_CONFIG)
        return self._sts

    def _assume(self, view: AccountView, ctx) -> Tuple[Dict[str, str], float]:
        sub = actor_sub(ctx)
        external_id = self._external_id(view, ctx)
        try:
            response = self._sts_client().assume_role(
                RoleArn=view.role_arn, RoleSessionName=session_name(sub), ExternalId=external_id,
                DurationSeconds=SESSION_SECONDS,
                Tags=[{'Key': 'qs-actor', 'Value': _tag_value(sub)},
                      {'Key': 'qs-correlation', 'Value': _tag_value(getattr(ctx, 'correlation_id', ''))}])
        except ClientError as exc:
            code = exc.response.get('Error', {}).get('Code', 'Unknown')
            _emit_assume_failed(view.account_id, code)
            logger.warning('AssumeRole failed for %s: %s', view.account_id, code)
            if code in _DENIED_CODES:
                self.registry.invalidate_external_ids(view.external_id_param)   # the id may have been rotated meanwhile
                if sub not in (SCAN_ACTOR_SUB, ORG_SYNC_SUB):   # a background role may lack trust the agent role has
                    if view.status == STATUS_PENDING_ROLE:     # discovered, not verified: stays pending, with the reason
                        self.registry.mark_status(view.account_id, STATUS_PENDING_ROLE, error=f'AssumeRole {code}',
                                                  expected_from=(STATUS_PENDING_ROLE,))
                    else:
                        self.registry.mark_status(view.account_id, STATUS_ERROR, error=f'AssumeRole {code}',
                                                  expected_from=(STATUS_ACTIVE, STATUS_ERROR))
                raise AccountAccessError(view.account_id, _ASSUME_FAILED)
            raise AccountAccessError(view.account_id, _ASSUME_TRANSIENT)
        except BotoCoreError as exc:
            _emit_assume_failed(view.account_id, type(exc).__name__)
            logger.warning('AssumeRole failed for %s: %s', view.account_id, type(exc).__name__)
            raise AccountAccessError(view.account_id, _ASSUME_TRANSIENT)
        creds = response['Credentials']
        expiration = creds['Expiration']
        expires_at = expiration.timestamp() if hasattr(expiration, 'timestamp') else float(expiration)
        return {k: creds[k] for k in ('AccessKeyId', 'SecretAccessKey', 'SessionToken')}, expires_at

    def _external_id(self, view: AccountView, ctx=None) -> str:
        try:
            return self.registry.get_external_id(view)
        except AccountAccessError:
            _emit_assume_failed(view.account_id, 'ExternalIdUnavailable')
            if view.status != STATUS_PENDING_ROLE and actor_sub(ctx) not in (SCAN_ACTOR_SUB, ORG_SYNC_SUB):
                self.registry.mark_status(view.account_id, STATUS_ERROR, error='external id unavailable',
                                          expected_from=(STATUS_ACTIVE, STATUS_ERROR))
            raise

    def _after_assume(self, view: AccountView, ctx, region: str) -> None:
        """A successful assumption proves the role: pending_role and error become active. The write is a compare-and-set,
        so a late success never resurrects a member that a sync disabled in the meantime."""
        if view.status == STATUS_PENDING_ROLE:
            self.registry.mark_status(view.account_id, STATUS_ACTIVE, verified=True,
                                      expected_from=(STATUS_PENDING_ROLE, STATUS_ERROR))
        elif view.status == STATUS_ERROR:
            self.registry.mark_status(view.account_id, STATUS_ACTIVE, expected_from=(STATUS_PENDING_ROLE, STATUS_ERROR))
        if ctx is None or actor_sub(ctx) in QUIET_ASSUME_AUDIT_SUBS:
            return
        try:
            self._audit(ctx, view.account_id, region)
        except Exception:
            logger.warning('Audit of account.assume_role failed for %s', view.account_id)


_factory: Optional[ClientFactory] = None
_factory_lock = threading.Lock()


def get_client_factory() -> ClientFactory:
    global _factory
    with _factory_lock:
        if _factory is None:
            _factory = ClientFactory()
        return _factory


def peek_client_factory() -> Optional[ClientFactory]:
    """The process-wide factory if one was created, else None (never creates one, so it never touches AWS)."""
    with _factory_lock:
        return _factory


def get_account_registry() -> AccountRegistry:
    """The registry the factory uses, so writes (register/remove) and reads share one view cache."""
    return get_client_factory().registry


def reset_client_factory(factory: Optional[ClientFactory] = None) -> None:
    """Replace (tests) or drop the process-wide factory."""
    global _factory
    with _factory_lock:
        _factory = factory
