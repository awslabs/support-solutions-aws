# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Reading an AWS organization: its accounts, their OU paths and the OU names.

Organizations list calls work only from the management account or a delegated administrator; DescribeOrganization works
from any member. The directory is therefore built on a client that is either assumed through the reader role of the
organization (`discovery_role_arn`) or the hub's own (`discovery_account_id == 'self'`, hub-direct).

The calls are paced under the per-account request limit, a throttled call backs off with jitter, and every call checks a
deadline, so a sync that runs out of time stops cleanly instead of being cut off in the middle of a write.
"""

import logging
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from accounts.models import OU_NAME_REFRESH_PER_SYNC, clean_name

logger = logging.getLogger(__name__)

ORGANIZATIONS_REGION = 'us-east-1'       # the Organizations endpoint; calling it from a hub in another Region is not verified
LIST_ACCOUNTS_PAGE_SIZE = 20
DESCRIBE_OU_PACE_SECONDS = 0.2           # five DescribeOrganizationalUnit calls a second
WALK_PACE_SECONDS = 0.2                  # five ListAccountsForParent / ListOrganizationalUnitsForParent calls a second
MAX_TREE_DEPTH = 6
THROTTLE_CODES = ('TooManyRequestsException', 'ThrottlingException', 'Throttling', 'RequestLimitExceeded')
DENIED_CODES = ('AccessDenied', 'AccessDeniedException', 'NoSuchEntity', 'InvalidClientTokenId', 'UnauthorizedOperation')
_SESSION_NAME_BAD_CHARS = re.compile(r'[^A-Za-z0-9+=,.@-]')
_TAG_BAD_CHARS = re.compile(r'[^\w\s.:/=+@-]')

SYNC_CONFIG = Config(retries={'max_attempts': 8, 'mode': 'standard'}, connect_timeout=3, read_timeout=15,
                     user_agent_extra='multi-account-quota-agent')
INTERACTIVE_CONFIG = Config(retries={'max_attempts': 2, 'mode': 'standard'}, connect_timeout=3, read_timeout=5,
                            user_agent_extra='multi-account-quota-agent')

# Safe messages: never a foreign ARN, never raw exception text.
MSG_ROLE_UNAVAILABLE = ('The organization reader role could not be assumed. Check that the onboarding stack is deployed '
                        'and that the external id matches.')
MSG_LIST_DENIED = ('The discovery account is neither the management account nor a delegated administrator. '
                   'See docs/ORGANIZATIONS.md, section Delegated administrators.')
MSG_READ_DENIED = 'The organization reader role is not allowed to read the organization. Check its policy.'
MSG_WRONG_ORGANIZATION = 'The role belongs to a different organization.'
MSG_NOT_IN_ORGANIZATION = 'The discovery account is not in an organization.'
MSG_TIMED_OUT = 'The check took longer than expected. Choose Verify to run it again.'
MSG_UNAVAILABLE = 'The organization could not be read right now. Try again shortly.'
MSG_EXTERNAL_ID = 'The external id of this organization is not available. Register the organization again.'
MSG_THROTTLED = 'AWS Organizations is throttling the requests. The next sync tries again.'
MSG_INCOMPLETE = 'The organization listing was incomplete. The next sync tries again.'


class OrgDiscoveryError(Exception):
    """A failure to read the organization. `message` is safe to show; `code` is a stable short name."""
    code = 'unavailable'
    message = MSG_UNAVAILABLE

    def __init__(self, message: Optional[str] = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class OrgRoleUnavailable(OrgDiscoveryError):
    code = 'role_unavailable'
    message = MSG_ROLE_UNAVAILABLE


class OrgExternalIdUnavailable(OrgDiscoveryError):
    code = 'external_id_unavailable'
    message = MSG_EXTERNAL_ID


class OrgListDenied(OrgDiscoveryError):
    code = 'list_denied'
    message = MSG_LIST_DENIED


class OrgReadDenied(OrgDiscoveryError):
    code = 'read_denied'
    message = MSG_READ_DENIED


class OrgNotInUse(OrgDiscoveryError):
    code = 'not_in_organization'
    message = MSG_NOT_IN_ORGANIZATION


class OrgMismatch(OrgDiscoveryError):
    code = 'organization_mismatch'
    message = MSG_WRONG_ORGANIZATION


class OrgThrottled(OrgDiscoveryError):
    code = 'throttled'
    message = MSG_THROTTLED


class OrgDeadline(OrgDiscoveryError):
    code = 'timed_out'
    message = MSG_TIMED_OUT


class OrgIncomplete(OrgDiscoveryError):
    code = 'incomplete'
    message = MSG_INCOMPLETE


@dataclass(frozen=True)
class OrgAccount:
    account_id: str
    name: str
    state: str                       # ACTIVE | SUSPENDED | PENDING_CLOSURE | CLOSED | PENDING_ACTIVATION
    ou_path: Tuple[str, ...]         # OU ids from the root's child down to the parent; () under the root
    parent_id: str                   # the immediate OU, or the root id


@dataclass(frozen=True)
class OrgSnapshot:
    org_id: str
    management_account_id: str
    root_id: str
    feature_set: str
    accounts: Tuple[OrgAccount, ...]
    ou_names: Mapping[str, str]      # every OU id seen; the id itself when the name could not be fetched
    used_paths: bool                 # True when ListAccounts returned Paths, False when the tree was walked
    ou_names_pending: int = 0        # OU ids that kept their id as the name (lookup failed or the cap was reached)
    ou_parents: Mapping[str, str] = field(default_factory=dict)    # OU id -> parent OU id or root id


def _management_account_id(organization: Mapping[str, Any]) -> str:
    # The Organization shape names this field with an older term; match it by its suffix instead of spelling it here.
    return next((str(v) for k, v in organization.items() if k.endswith('AccountId')), '')


def _state(account: Mapping[str, Any]) -> str:
    """`State`; the retired `Status` only when `State` is absent."""
    return str(account.get('State') or account.get('Status') or '')


class OrganizationsDirectory:
    def __init__(self, client: Any, *, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic, jitter: Callable[[], float] = random.random,
                 pace_seconds: float = 0.15, max_throttle_retries: int = 5, deadline: Optional[float] = None,
                 walk_pace_seconds: float = WALK_PACE_SECONDS):
        self._client = client
        self._sleep = sleep
        self._monotonic = monotonic
        self._jitter = jitter
        self._pace = pace_seconds
        # A directory built without pacing (a test, an interactive check) does not pace the tree walk either.
        self._walk_pace = walk_pace_seconds if pace_seconds else 0.0
        self._max_retries = max_throttle_retries
        self._deadline = deadline

    # -- plumbing ---------------------------------------------------------

    def set_deadline(self, deadline: Optional[float]) -> None:
        """The time.monotonic() value after which every call raises OrgDeadline (None: no limit)."""
        self._deadline = deadline

    def remaining(self) -> Optional[float]:
        return None if self._deadline is None else self._deadline - self._monotonic()

    def _check_deadline(self) -> None:
        if self._deadline is not None and self._monotonic() >= self._deadline:
            raise OrgDeadline()

    def _call(self, operation: str, **kwargs: Any) -> Dict[str, Any]:
        """One API call: the deadline is checked first and a throttled call backs off with jitter, a few times."""
        attempt = 0
        while True:
            self._check_deadline()
            try:
                return getattr(self._client, operation)(**kwargs)
            except ClientError as exc:
                code = exc.response.get('Error', {}).get('Code', '')
                if code in THROTTLE_CODES:
                    if attempt >= self._max_retries:
                        raise OrgThrottled() from exc
                    self._sleep(min(16, 2 ** attempt) + self._jitter())
                    attempt += 1
                    continue
                if code == 'AWSOrganizationsNotInUseException':
                    raise OrgNotInUse() from exc
                if code in DENIED_CODES:
                    raise (OrgListDenied() if operation.startswith('list_') else OrgReadDenied()) from exc
                logger.warning('Organizations %s failed: %s', operation, code)
                raise OrgDiscoveryError() from exc
            except BotoCoreError as exc:
                logger.warning('Organizations %s failed: %s', operation, type(exc).__name__)
                raise OrgDiscoveryError() from exc

    def _pages(self, operation: str, key: str, **kwargs: Any) -> List[Dict[str, Any]]:
        """Every item of a paginated list call. A page can be empty and still carry a NextToken, so the loop ends
        only when there is no token."""
        items: List[Dict[str, Any]] = []
        token: Optional[str] = None
        while True:
            params = dict(kwargs)
            if token:
                params['NextToken'] = token
            page = self._call(operation, **params)
            items.extend(page.get(key) or [])
            token = page.get('NextToken')
            if not token:
                return items
            self._sleep(self._pace)

    # -- the calls --------------------------------------------------------

    def describe(self) -> Dict[str, str]:
        """DescribeOrganization: {org_id, management_account_id, feature_set}. Works from any member account."""
        organization = self._call('describe_organization').get('Organization') or {}
        return {'org_id': str(organization.get('Id') or ''),
                'management_account_id': _management_account_id(organization),
                'feature_set': str(organization.get('FeatureSet') or '')}

    def root_id(self) -> str:
        """The id of the organization root (ListRoots)."""
        roots = self._call('list_roots').get('Roots') or []
        if not roots:
            raise OrgIncomplete()
        return str(roots[0]['Id'])

    def check_list_access(self) -> None:
        """ListAccounts(MaxResults=1): only the management account and delegated administrators may list."""
        self._call('list_accounts', MaxResults=1)

    def snapshot(self, known_ou_names: Mapping[str, str], *,
                 max_name_lookups: int = OU_NAME_REFRESH_PER_SYNC) -> OrgSnapshot:
        info = self.describe()
        root_id = self.root_id()
        raw_accounts = self._pages('list_accounts', 'Accounts', MaxResults=LIST_ACCOUNTS_PAGE_SIZE)

        paths = self._paths_from_listing(raw_accounts, info['org_id'])
        used_paths = paths is not None
        names: Dict[str, str] = {}
        parents: Dict[str, str] = {}
        if paths is None:
            paths, names, parents = self._walk_tree(root_id, {str(a['Id']) for a in raw_accounts})
        accounts = []
        for raw in raw_accounts:
            account_id = str(raw['Id'])
            ou_path = tuple(paths[account_id])
            accounts.append(OrgAccount(account_id=account_id, name=str(raw.get('Name') or ''), state=_state(raw),
                                       ou_path=ou_path, parent_id=ou_path[-1] if ou_path else root_id))
        for account in accounts:                  # parents of OUs seen only through account paths
            chain = (root_id,) + account.ou_path
            for depth in range(1, len(chain)):
                parents.setdefault(chain[depth], chain[depth - 1])
        all_ou_ids = set(parents) | {ou for a in accounts for ou in a.ou_path}
        resolved, pending = self._resolve_names(sorted(all_ou_ids), names, known_ou_names, max_name_lookups)
        return OrgSnapshot(org_id=info['org_id'], management_account_id=info['management_account_id'], root_id=root_id,
                           feature_set=info['feature_set'], accounts=tuple(accounts), ou_names=resolved,
                           used_paths=used_paths, ou_names_pending=pending, ou_parents=parents)

    # -- paths ------------------------------------------------------------

    @staticmethod
    def _paths_from_listing(raw_accounts: List[Dict[str, Any]], org_id: str) -> Optional[Dict[str, List[str]]]:
        """OU paths from the `Paths` of ListAccounts when every account has some, else None (walk the tree)."""
        if not raw_accounts or not all(a.get('Paths') for a in raw_accounts):
            return None
        out: Dict[str, List[str]] = {}
        for raw in raw_accounts:
            entry = next((p for p in raw['Paths'] if str(p).startswith(f'{org_id}/')), None)
            if entry is None:
                return None
            out[str(raw['Id'])] = [part for part in entry.split('/') if part.startswith('ou-')]
        return out

    def _walk_tree(self, root_id: str, listed: set) -> Tuple[Dict[str, List[str]], Dict[str, str], Dict[str, str]]:
        """Depth-first walk (ListOrganizationalUnitsForParent, ListAccountsForParent), depth capped, with a visited set."""
        paths: Dict[str, List[str]] = {}
        names: Dict[str, str] = {}
        parents: Dict[str, str] = {}
        visited = set()
        stack: List[Tuple[str, List[str]]] = [(root_id, [])]
        while stack:
            parent_id, path = stack.pop()
            if parent_id in visited or len(path) >= MAX_TREE_DEPTH:
                continue
            visited.add(parent_id)
            # Each parent costs two calls with a limit of five a second: the walk is paced on every call, not only between pages.
            self._walk_pause()
            for account in self._pages('list_accounts_for_parent', 'Accounts', ParentId=parent_id,
                                       MaxResults=LIST_ACCOUNTS_PAGE_SIZE):
                paths[str(account['Id'])] = list(path)
            self._walk_pause()
            for ou in self._pages('list_organizational_units_for_parent', 'OrganizationalUnits', ParentId=parent_id,
                                  MaxResults=LIST_ACCOUNTS_PAGE_SIZE):
                ou_id = str(ou['Id'])
                names[ou_id] = str(ou.get('Name') or '')
                parents[ou_id] = parent_id
                stack.append((ou_id, path + [ou_id]))
        if listed - set(paths):
            raise OrgIncomplete()             # an account the walk did not reach: placing it anywhere would be a guess
        return paths, names, parents

    def _walk_pause(self) -> None:
        if self._walk_pace:
            self._sleep(self._walk_pace)

    def _resolve_names(self, ou_ids: List[str], names: Dict[str, str], known: Mapping[str, str],
                       max_lookups: int) -> Tuple[Dict[str, str], int]:
        """Names for every OU id: from the tree walk, from the names already stored, else DescribeOrganizationalUnit
        (paced, at most `max_lookups` a call). An id whose name is not known keeps the id as its name."""
        resolved: Dict[str, str] = {}
        lookups = 0
        pending = 0
        for ou_id in ou_ids:
            name = names.get(ou_id) or known.get(ou_id) or ''
            if not name and lookups < max_lookups:
                lookups += 1
                try:
                    unit = self._call('describe_organizational_unit', OrganizationalUnitId=ou_id)
                    name = str((unit.get('OrganizationalUnit') or {}).get('Name') or '')
                except OrgDeadline:
                    raise
                except OrgDiscoveryError:
                    name = ''
                self._sleep(DESCRIBE_OU_PACE_SECONDS)
            cleaned = clean_name(name)
            if cleaned:
                resolved[ou_id] = cleaned
            else:
                resolved[ou_id] = ou_id
                pending += 1
        return resolved, pending


def _tag_value(value: str) -> str:
    return _TAG_BAD_CHARS.sub('-', value or '')[:256]


def discovery_client(org_item: Mapping[str, Any], *, registry: Any, sts: Any, ctx: Any, ssm: Any = None,
                     interactive: bool = False, session_factory: Callable[[], Any] = boto3.session.Session) -> Any:
    """A boto3 Organizations client for one organization, in us-east-1.

    Empty `discovery_role_arn`: the process credentials (hub-direct). Otherwise the reader role is assumed with the
    organization's external id (read from SSM through the registry's cache) and the actor and correlation id as session
    tags. The client comes from a Session of its own and is never kept between invocations. With `interactive` the
    timeouts and retries are the short ones of an answer that must arrive inside the API Gateway window.
    """
    config = INTERACTIVE_CONFIG if interactive else SYNC_CONFIG
    role_arn = str(org_item.get('discovery_role_arn') or '')
    if not role_arn:
        return session_factory().client('organizations', region_name=ORGANIZATIONS_REGION, config=config)
    try:
        external_id = registry.external_id_for_param(str(org_item.get('external_id_param') or ''))
    except Exception as exc:  # noqa: BLE001 - reported as a safe, specific failure
        raise OrgExternalIdUnavailable() from exc
    actor = str(getattr(getattr(ctx, 'actor', None), 'sub', '') or 'unknown')
    session_name = 'qs-orgsync' if actor.startswith('system:org-sync') else 'qs-' + _SESSION_NAME_BAD_CHARS.sub('-', actor)[:20]
    try:
        response = sts.assume_role(
            RoleArn=role_arn, RoleSessionName=session_name, ExternalId=external_id, DurationSeconds=3600,
            Tags=[{'Key': 'qs-actor', 'Value': _tag_value(actor)},
                  {'Key': 'qs-correlation', 'Value': _tag_value(str(getattr(ctx, 'correlation_id', '') or ''))}])
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code', '')
        registry.invalidate_external_ids(str(org_item.get('external_id_param') or ''))
        logger.warning('AssumeRole of the organization reader role failed: %s', code)
        if code in DENIED_CODES:
            raise OrgRoleUnavailable() from exc
        raise OrgDiscoveryError() from exc
    except BotoCoreError as exc:
        logger.warning('AssumeRole of the organization reader role failed: %s', type(exc).__name__)
        raise OrgDiscoveryError() from exc
    credentials = response['Credentials']
    return session_factory().client(
        'organizations', region_name=ORGANIZATIONS_REGION, config=config,
        aws_access_key_id=credentials['AccessKeyId'], aws_secret_access_key=credentials['SecretAccessKey'],
        aws_session_token=credentials['SessionToken'])
