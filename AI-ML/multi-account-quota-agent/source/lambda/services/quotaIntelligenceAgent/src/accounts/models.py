# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Value objects and exceptions shared by the account registry and the client factory."""

import json
import re
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

STATUS_ACTIVE = 'active'
STATUS_DISABLED = 'disabled'
STATUS_ERROR = 'error'
# Discovered through an AWS Organizations import, role not verified yet. The scheduled scan and every organization,
# OU and "*" expansion skip it; the first successful verify or assumption makes it active.
STATUS_PENDING_ROLE = 'pending_role'
VALID_STATUSES = (STATUS_ACTIVE, STATUS_DISABLED, STATUS_ERROR, STATUS_PENDING_ROLE)

HUB_ACCOUNT_ID = 'self'
HUB_ALIAS = 'This account'
# Addresses that mean the hub account. A registered account whose real id equals the hub's is NOT the hub:
# it goes through AssumeRole like any spoke (that is how a same-account spoke proves the path).
HUB_ADDRESSES = ('', HUB_ACCOUNT_ID)

# The synthetic actor of the scheduled fleet scan. Its AssumeRole outcome must not rewrite the status that
# the agent role's own successful Verify or use recorded: the two roles can have different spoke trust.
SCAN_ACTOR_SUB = 'system:fleet-scan'
# The synthetic actor of the organization sync (the OrgSync Lambda runs as the scanner role, like the fleet scan).
ORG_SYNC_SUB = 'system:org-sync'
# Value of the `source` attribute of an ACCOUNT item that an organization sync created.
SOURCE_ORG = 'org'
# Value of `org_state` for a member that a complete listing no longer returned.
ORG_STATE_LEFT = 'LEFT'
ORG_STATE_ACTIVE = 'ACTIVE'
# `disabled_reason` values. The last two are never stored: the registry derives them at read time from the allow-lists.
REASON_ORG_STATE = 'org_state'
REASON_ORG_LEFT = 'org_left'
REASON_ORG_EXCLUDED = 'org_excluded'
REASON_ORG_REMOVED = 'org_removed'
REASON_ORG_NOT_ALLOWED = 'org_not_allowed'
REASON_ACCOUNT_NOT_ALLOWED = 'account_not_allowed'
# Reasons a sync may clear when the condition that set them is gone.
SYNC_OWNED_REASONS = (REASON_ORG_STATE, REASON_ORG_LEFT, REASON_ORG_EXCLUDED, REASON_ORG_REMOVED, REASON_ORG_NOT_ALLOWED)

def account_label(alias: str, account_id: str) -> str:
    """How an account is written in the deployment notes of the chat: `alias (…1234)`, and the hub as
    `alias (account_id: self)`. The tools accept this text as the name of the account (accounts.selection), so the notes and
    the tools have to agree on it, which is why it lives here."""
    if account_id in HUB_ADDRESSES:
        return f'{alias} (account_id: {HUB_ACCOUNT_ID})'
    return f'{alias} (\u2026{account_id[-4:]})'


# One message for "unknown" and "not yours" so that a caller cannot probe which
# account ids are registered.
NOT_AVAILABLE_REASON = 'The account is not registered or you do not have access to it.'


ACCOUNT_ID_RE = re.compile(r'^[0-9]{12}\Z')
EXTERNAL_ID_RE = re.compile(r'^[A-Za-z0-9+=,.@:/-]{16,64}\Z')
ORG_ID_RE = re.compile(r'^o-[a-z0-9]{10,32}\Z')
OU_ID_RE = re.compile(r'^ou-[0-9a-z]{4,32}-[a-z0-9]{8,32}\Z')
ROOT_ID_RE = re.compile(r'^r-[0-9a-z]{4,32}\Z')

# DescribeOrganizationalUnit calls one sync may spend refreshing OU names; the rest keep their id as the name.
OU_NAME_REFRESH_PER_SYNC = 200
# Account and OU names are written by other accounts' administrators, so they are filtered before they are stored or shown.
NAME_BAD_CHARS_RE = re.compile(r'[^A-Za-z0-9 _.@:/()+-]')


# The longest Region id today is 15 characters (eu-isof-south-1); the cap keeps the check bounded.
MAX_REGION_LENGTH = 32
_LOWER = frozenset('abcdefghijklmnopqrstuvwxyz')
_DIGITS = frozenset('0123456789')


def is_valid_region(region: str) -> bool:
    """True for names such as us-east-1, us-gov-west-1 or ap-southeast-4, checked part by part without a regex."""
    if not isinstance(region, str) or len(region) > MAX_REGION_LENGTH:
        return False
    parts = region.split('-')
    if len(parts) < 3 or len(parts[0]) != 2 or not 1 <= len(parts[-1]) <= 2:
        return False
    return (set(parts[0]) <= _LOWER and all(part and set(part) <= _LOWER for part in parts[1:-1])
            and set(parts[-1]) <= _DIGITS)


class AccountAccessError(Exception):
    """The requested account/region cannot be used. The reason is safe to show to the user."""

    def __init__(self, account_id: str, reason: str):
        super().__init__(reason)
        self.account_id = account_id
        self.reason = reason


class AccountNotFound(AccountAccessError):
    def __init__(self, account_id: str):
        super().__init__(account_id, NOT_AVAILABLE_REASON)


MAX_AMBIGUOUS_CANDIDATES = 5


class AmbiguousHandle(AccountNotFound):
    """A name (an alias, a label, the last four digits) that fits more than one account the caller may use.

    It is an AccountNotFound for everything that handles that, and its reason says what is ambiguous and lists the matching
    accounts as the notes write them, with their IDs, so that the model can name the right one. Only accounts the caller may
    use are ever listed: whether the name also fits an account they may not use is not told."""

    def __init__(self, handle: str, candidates: Sequence[Tuple[str, str]]):
        shown = '; '.join(f'{label}: {account_id}' for label, account_id in candidates[:MAX_AMBIGUOUS_CANDIDATES])
        more = len(candidates) - MAX_AMBIGUOUS_CANDIDATES
        AccountAccessError.__init__(
            self, handle[:80], f'More than one account you can use fits "{handle[:80]}": {shown}'
                               f'{f"; and {more} more" if more > 0 else ""}. Use the account ID.')
        self.candidates = tuple(candidates)


class AccountForbidden(AccountAccessError):
    def __init__(self, account_id: str, reason: str = NOT_AVAILABLE_REASON):
        super().__init__(account_id, reason)


class AccountNotAllowed(AccountAccessError):
    """Organizations are on, AllowedSpokeAccountIds is set, and the account is neither listed nor in an allowed
    organization (HTTP 403 account_not_allowed). Only an approver reaches this check, so the text can be specific."""

    def __init__(self, account_id: str):
        super().__init__(account_id, 'This account is not on the list of accounts Multi-Account Quota Agent may use. '
                                     'Ask an administrator to add it to AllowedSpokeAccountIds or to register its organization.')


class OrgManaged(AccountAccessError):
    """The change would override a setting that an organization owns (HTTP 409 org_managed)."""

    def __init__(self, account_id: str, reason: str):
        super().__init__(account_id, reason)


class InvalidCursor(ValueError):
    """A paging token that this server did not issue."""


@dataclass(frozen=True)
class AccountView:
    account_id: str
    alias: str
    role_arn: str = ''
    external_id_param: str = ''
    regions: Tuple[str, ...] = ()
    allowed_groups: Tuple[str, ...] = ()
    status: str = STATUS_ACTIVE
    tags: Dict[str, str] = field(default_factory=dict)
    created_at: str = ''
    created_by: str = ''
    last_verified_at: str = ''
    last_error: str = ''
    # Set on members imported from an AWS organization; empty on accounts registered by hand.
    source: str = ''
    org_id: str = ''
    ou_id: str = ''
    ou_path: Tuple[str, ...] = ()
    org_name: str = ''
    org_state: str = ''
    disabled_reason: str = ''

    @property
    def is_hub(self) -> bool:
        return not self.role_arn

    def public(self, *, include_last_error: bool = False) -> Dict[str, Any]:
        """The fields every caller with access may see (no role ARN, no SSM path).

        The organization keys appear only on members of an organization, so the key set of an account without one is
        unchanged. `include_last_error` is for approvers: the key appears when there is an error to show.
        """
        data: Dict[str, Any] = {
            'account_id': self.account_id,
            'alias': self.alias,
            'regions': list(self.regions),
            'status': self.status,
            'last_verified_at': self.last_verified_at,
            'is_hub': self.is_hub,
        }
        if self.org_id:
            data.update({'source': self.source, 'org_id': self.org_id, 'ou_id': self.ou_id,
                         'ou_path': list(self.ou_path), 'org_state': self.org_state})
        if include_last_error and self.last_error:
            data['last_error'] = self.last_error
        return data


@dataclass(frozen=True)
class RegistrationResult:
    account: AccountView
    created: bool
    external_id: Optional[str]  # returned once, at creation or rotation; never stored in the table
    spoke_template_url: str
    deploy_command: Optional[str]
    converted_from_org: bool = False    # an organization member that this call turned into a manual account


@dataclass(frozen=True)
class VerifyResult:
    account_id: str
    ok: bool
    status: str
    verified_at: str
    identity_arn: str = ''
    regions_checked: Tuple[str, ...] = ()
    error: str = ''

    def public(self) -> Dict[str, Any]:
        return {
            'account_id': self.account_id,
            'ok': self.ok,
            'status': self.status,
            'verified_at': self.verified_at,
            'identity_arn': self.identity_arn,
            'regions_checked': list(self.regions_checked),
            'error': self.error,
        }


@dataclass(frozen=True)
class OrgDirectoryEntry:
    """One organization as the chat prompt describes it: counts of accessible members only."""
    org_id: str
    alias: str
    accounts: int
    top_ous: Tuple[Tuple[str, int], ...] = ()   # up to 5 (OU id, accessible members), largest first
    ou_count: int = 0                           # OUs directly under the root that hold an accessible member


@dataclass(frozen=True)
class DirectorySummary:
    """A bounded description of the accounts a caller may use, for the system prompt."""
    total: int
    labels: Tuple[Tuple[str, str], ...] = ()    # (alias, account_id), hub first
    individually_registered: int = 0
    organizations: Tuple[OrgDirectoryEntry, ...] = ()
    more_organizations: int = 0
    listing_complete: bool = True


# -- OU tree item -------------------------------------------------------------------------------

MAX_OU_TREE_BYTES = 300_000
MAX_OU_NAME_LEN = 64


def clean_name(value: Any, limit: int = MAX_OU_NAME_LEN) -> str:
    """A name written by another account's administrator, made safe to store and to show: only the characters of
    NAME_BAD_CHARS_RE's complement survive, surrounding space is trimmed and the result is cut to `limit`."""
    return NAME_BAD_CHARS_RE.sub('', str(value or '')).strip()[:limit]


def encode_ou_tree(nodes: List[Dict[str, Any]]) -> Tuple[bytes, bool]:
    """zlib of the compact JSON `[{"id","name","parent","depth"}]`. Names are dropped (ids only) when the compressed
    tree would exceed MAX_OU_TREE_BYTES; the flag says so."""
    def pack(with_names: bool) -> bytes:
        rows = [{'id': n['id'], 'name': clean_name(n.get('name')) if with_names else '', 'parent': n.get('parent', ''),
                 'depth': int(n.get('depth', 0))} for n in nodes]
        return zlib.compress(json.dumps(rows, separators=(',', ':')).encode('utf-8'))
    packed = pack(True)
    if len(packed) > MAX_OU_TREE_BYTES:
        return pack(False), True
    return packed, False


def decode_ou_tree(blob: Any) -> List[Dict[str, Any]]:
    """The nodes of an OU tree item; an unreadable value is an empty tree, never an error."""
    try:
        raw = bytes(blob.value) if hasattr(blob, 'value') else bytes(blob)
        rows = json.loads(zlib.decompress(raw).decode('utf-8'))
    except Exception:  # noqa: BLE001 - a damaged tree item only costs the OU names
        return []
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get('id'), str)]
