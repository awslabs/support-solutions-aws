# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workload definitions: limits, validation, ids and the stored shape.

A workload is a saved scope of services, accounts and Regions with its own dashboard. There are no workload types or
templates: a request body key outside the documented set is a validation error. Everything here is pure (no AWS calls).
"""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from accounts.models import is_valid_region

SCHEMA_VERSION = 1

# Limits. Constants, not environment: they are part of the documented contract.
MAX_WORKLOADS = 50
MAX_SERVICES = 60
MAX_ACCOUNT_ENTRIES = 200
MAX_REGIONS = 30
MAX_GROUPS = 20
MAX_DESCRIPTION_CHARS = 300
WATCH_MIN = 50
WATCH_MAX = 79
WATCH_DEFAULT = 60
MAX_ROWS_STORED = 1500
MAX_ROWS_PER_ACCOUNT = 5
MAX_BY_ACCOUNT_STORED = 1500
MAX_ROWS_RESPONSE = 200
MAX_LATEST_BYTES = 350_000
MAX_SUMMARY_BYTES = 100_000

VIRTUAL_ALL_ID = 'all'
VIRTUAL_ALL_NAME = 'All accounts'
VIRTUAL_ALL_DESCRIPTION = 'The default services in every account you can scan.'

# State-table keys.
CONFIG_PK = 'WORKLOAD'
CONFIG_SK_PREFIX = 'W#'

WORKLOAD_ID_RE = re.compile(r'^(?:all|[a-z0-9](?:[a-z0-9-]{0,34}[a-z0-9])?-[0-9a-f]{4})\Z')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 _.@:/()+-]{0,63}\Z')
SERVICE_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}\Z')
GROUP_RE = re.compile(r'^[\w+=,.@-]{1,128}\Z')
_CONTROL_RE = re.compile(r'[\x00-\x1f]')
_SLUG_BAD_RE = re.compile(r'[^a-z0-9]+')
SLUG_MAX_CHARS = 30
SLUG_FALLBACK = 'wl'

CUSTOM_FIELDS = ('name', 'description', 'services', 'accounts', 'regions', 'allowed_groups', 'watch_threshold_pct',
                 'scan_enabled')
VIRTUAL_FIELDS = ('scan_enabled', 'watch_threshold_pct')


class WorkloadError(Exception):
    """A problem the caller should see: HTTP status, stable code, safe message and optional per-field messages."""

    def __init__(self, status: int, code: str, message: str, fields: Optional[Dict[str, str]] = None, **extra: Any):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = dict(fields or {})
        self.extra = extra


def not_found() -> WorkloadError:
    """The one answer for an unknown workload and for one the caller may not see (hidden equals unknown)."""
    return WorkloadError(404, 'workload_not_found', 'Workload not found')


def utc_iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _number(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _strings(value: Any) -> Tuple[str, ...]:
    return tuple(str(v) for v in (value or ()))


@dataclass(frozen=True)
class Workload:
    workload_id: str
    name: str
    description: str = ''
    services: Tuple[str, ...] = ()
    accounts: Tuple[str, ...] = ()
    regions: Tuple[str, ...] = ()
    allowed_groups: Tuple[str, ...] = ()
    watch_threshold_pct: int = WATCH_DEFAULT
    scan_enabled: bool = True
    revision: int = 1
    created_at: str = ''
    created_by: str = ''
    updated_at: str = ''
    updated_by: str = ''
    virtual: bool = False

    def scope_hash(self) -> str:
        """Digest of what a scan reads. Name, description, groups and scan_enabled do not change what a snapshot means."""
        scope = {'s': list(self.services), 'a': list(self.accounts), 'r': list(self.regions),
                 'w': self.watch_threshold_pct}
        return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()[:16]

    def to_item(self) -> Dict[str, Any]:
        """The CONFIG item of a custom workload (pk WORKLOAD, sk W#<id>); the virtual workload has its own override item."""
        return {
            'pk': CONFIG_PK, 'sk': CONFIG_SK_PREFIX + self.workload_id, 'schema_version': SCHEMA_VERSION,
            'workload_id': self.workload_id, 'name': self.name, 'description': self.description,
            'services': list(self.services), 'accounts': list(self.accounts), 'regions': list(self.regions),
            'allowed_groups': list(self.allowed_groups), 'watch_threshold_pct': self.watch_threshold_pct,
            'scan_enabled': self.scan_enabled, 'revision': self.revision,
            'created_at': self.created_at, 'created_by': self.created_by,
            'updated_at': self.updated_at, 'updated_by': self.updated_by,
        }

    @classmethod
    def from_item(cls, item: Dict[str, Any]) -> 'Workload':
        return cls(
            workload_id=str(item['workload_id']), name=str(item.get('name') or ''),
            description=str(item.get('description') or ''), services=_strings(item.get('services')),
            accounts=_strings(item.get('accounts')), regions=_strings(item.get('regions')),
            allowed_groups=_strings(item.get('allowed_groups')),
            watch_threshold_pct=_number(item.get('watch_threshold_pct'), WATCH_DEFAULT),
            scan_enabled=bool(item.get('scan_enabled', True)), revision=_number(item.get('revision'), 1),
            created_at=str(item.get('created_at') or ''), created_by=str(item.get('created_by') or ''),
            updated_at=str(item.get('updated_at') or ''), updated_by=str(item.get('updated_by') or ''))

    @classmethod
    def from_payload(cls, workload_id: str, payload: Dict[str, Any], **stamps: Any) -> 'Workload':
        """Build a custom workload from a validated payload; `stamps` carries revision, created_*, updated_*."""
        values = {key: (tuple(value) if isinstance(value, list) else value) for key, value in payload.items()
                  if key in CUSTOM_FIELDS}
        return cls(workload_id=workload_id, **values, **stamps)

    def public(self, is_approver: bool, accounts_visible: int = 0) -> Dict[str, Any]:
        """The API shape. A viewer never receives selectors, groups or the subs of the people who edited it."""
        out: Dict[str, Any] = {
            'workload_id': self.workload_id, 'name': self.name, 'description': self.description,
            'services': list(self.services), 'accounts': list(self.accounts), 'regions': list(self.regions),
            'allowed_groups': list(self.allowed_groups), 'watch_threshold_pct': self.watch_threshold_pct,
            'scan_enabled': self.scan_enabled, 'revision': self.revision, 'virtual': self.virtual,
            'created_at': self.created_at, 'created_by': self.created_by,
            'updated_at': self.updated_at, 'updated_by': self.updated_by,
        }
        if is_approver:
            return out
        for key in ('allowed_groups', 'created_by', 'updated_by'):
            del out[key]
        out['accounts'] = []
        out['accounts_visible'] = int(accounts_visible)
        out['accounts_all'] = '*' in self.accounts
        return out


@dataclass(frozen=True)
class WorkloadScope:
    """What chat needs to know about the workload it is scoped to. Built by scope.for_request."""
    workload_id: str
    name: str
    services: Tuple[str, ...]
    accounts_in_scope: Tuple[str, ...]      # the workload's accounts the caller may use; 'self' is the hub
    regions: Tuple[str, ...]                # empty means each account's own Regions

    def prompt_line(self) -> str:
        """The one line appended to the per-caller part of the system prompt. The name regex is ASCII only, so it
        cannot carry a newline; no account id appears."""
        codes = list(self.services)
        shown = ', '.join(codes[:20]) + (f' and {len(codes) - 20} more' if len(codes) > 20 else '')
        regions = ', '.join(self.regions) if self.regions else "each account's own Regions"
        return (f'The user is working on the workload "{self.name}" (id {self.workload_id}): services {shown}; '
                f'{len(self.accounts_in_scope)} accounts in scope; Regions {regions}. '
                'Limit the analysis to these services, accounts and Regions. For the numbers of the last scan call '
                'workload_overview with this id; for live values use the other tools with the account and Region of '
                'the quota.')


def virtual_all(override: Optional[Dict[str, Any]] = None) -> Workload:
    """The workload that always exists: the default services in every account, each account's own Regions.

    Approvers may change only scan_enabled and watch_threshold_pct, kept in the override item W#all (absent means
    enabled, level 60, revision 0)."""
    from catalog import default_service_codes

    override = override or {}
    return Workload(
        workload_id=VIRTUAL_ALL_ID, name=VIRTUAL_ALL_NAME, description=VIRTUAL_ALL_DESCRIPTION,
        services=tuple(default_service_codes()), accounts=('*',), regions=(), allowed_groups=(),
        watch_threshold_pct=_number(override.get('watch_threshold_pct'), WATCH_DEFAULT),
        scan_enabled=bool(override.get('scan_enabled', True)), revision=_number(override.get('revision'), 0),
        created_at='', created_by='', updated_at=str(override.get('updated_at') or ''),
        updated_by=str(override.get('updated_by') or ''), virtual=True)


def new_workload_id(name: str, token_hex: Callable[[int], str] = secrets.token_hex) -> str:
    """Slug of the name (lower case, other characters collapsed to '-', cut to 30) plus '-' plus four hex digits."""
    slug = _SLUG_BAD_RE.sub('-', str(name).lower()).strip('-')[:SLUG_MAX_CHARS].strip('-') or SLUG_FALLBACK
    return f'{slug}-{token_hex(2)}'


def _text_list(body: Dict[str, Any], key: str, fields: Dict[str, str]) -> Optional[List[str]]:
    value = body.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        fields[key] = 'must be a list of strings'
        return None
    return list(dict.fromkeys(item.strip() for item in value))


def validate_payload(body: Any, *, virtual: bool = False, is_update: bool = False) -> Dict[str, Any]:
    """Validate and normalise the body of POST or PUT /workloads. All field errors are collected into one
    WorkloadError(400, 'invalid_workload'). The result holds only keys of the documented set; for the virtual workload
    it holds only the keys that were supplied."""
    if not isinstance(body, dict):
        raise WorkloadError(400, 'invalid_workload', 'The request body must be a JSON object.',
                            {'body': 'must be an object'})
    fields: Dict[str, str] = {}
    is_update = is_update or virtual
    allowed = set(VIRTUAL_FIELDS if virtual else CUSTOM_FIELDS) | ({'revision'} if is_update else set())
    for key in body:
        name = str(key)[:64]
        if key == 'revision' and not is_update:
            fields[name] = 'is not allowed when a workload is created'
        elif key not in allowed:
            fields[name] = 'not supported'
    out: Dict[str, Any] = {}

    if is_update:
        revision = body.get('revision')
        if 'revision' not in body:
            fields['revision'] = 'is required'
        elif isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            fields['revision'] = 'must be a whole number of 0 or more'
        else:
            out['revision'] = revision

    if 'watch_threshold_pct' in body or not virtual:
        watch = body.get('watch_threshold_pct', WATCH_DEFAULT)
        if isinstance(watch, bool) or not isinstance(watch, int) or not WATCH_MIN <= watch <= WATCH_MAX:
            fields['watch_threshold_pct'] = f'must be a whole number from {WATCH_MIN} to {WATCH_MAX}'
        else:
            out['watch_threshold_pct'] = watch
    if 'scan_enabled' in body or not virtual:
        enabled = body.get('scan_enabled', True)
        if not isinstance(enabled, bool):
            fields['scan_enabled'] = 'must be true or false'
        else:
            out['scan_enabled'] = enabled
    if virtual:
        if not any(key in body for key in VIRTUAL_FIELDS) and 'revision' in out:
            fields['scan_enabled'] = 'scan_enabled or watch_threshold_pct is required'
        _raise_if(fields)
        return out

    name = body.get('name')
    if not isinstance(name, str) or not name.strip():
        fields['name'] = 'is required'
    else:
        name = name.strip()
        if not NAME_RE.match(name):
            fields['name'] = ('must be 1 to 64 characters: letters, digits, spaces and _ . @ : / ( ) + -, '
                              'starting with a letter or digit')
        elif name.lower() == VIRTUAL_ALL_NAME.lower():
            fields['name'] = 'is reserved'
        else:
            out['name'] = name

    description = body.get('description', '')
    if not isinstance(description, str):
        fields['description'] = 'must be text'
    elif len(description.strip()) > MAX_DESCRIPTION_CHARS:
        fields['description'] = f'must be at most {MAX_DESCRIPTION_CHARS} characters'
    elif _CONTROL_RE.search(description.strip()):
        fields['description'] = 'must not contain control characters'
    else:
        out['description'] = description.strip()

    if body.get('services') is None:
        fields['services'] = 'is required'
    else:
        services = _text_list(body, 'services', fields)
        if services is not None:
            if not services:
                fields['services'] = 'must contain at least one service code'
            elif len(services) > MAX_SERVICES:
                fields['services'] = f'accepts at most {MAX_SERVICES} service codes'
            elif not all(SERVICE_CODE_RE.match(code) for code in services):
                fields['services'] = ('contains a service code with characters other than letters, digits, '
                                      '. _ - (at most 64)')
            else:
                out['services'] = services

    entries = body.get('accounts')
    if entries is None:
        fields['accounts'] = 'is required'
    elif not isinstance(entries, list) or any(not isinstance(item, str) for item in entries):
        fields['accounts'] = 'must be a list of account selectors'
    elif not entries:
        fields['accounts'] = 'must contain at least one account selector'
    else:
        from workloads import scope

        try:
            out['accounts'] = scope.validate_entries(entries)
        except ValueError as exc:
            fields['accounts'] = str(exc)

    regions = _text_list(body, 'regions', fields) if 'regions' in body else []
    if regions is not None:
        if len(regions) > MAX_REGIONS:
            fields['regions'] = f'accepts at most {MAX_REGIONS} Regions'
        elif not all(is_valid_region(region) for region in regions):
            fields['regions'] = 'contains a name that is not an AWS Region such as us-east-1'
        else:
            out['regions'] = regions

    groups = _text_list(body, 'allowed_groups', fields) if 'allowed_groups' in body else []
    if groups is not None:
        if len(groups) > MAX_GROUPS:
            fields['allowed_groups'] = f'accepts at most {MAX_GROUPS} groups'
        elif not all(GROUP_RE.match(group) for group in groups):
            fields['allowed_groups'] = 'contains an invalid group name'
        else:
            out['allowed_groups'] = groups

    _raise_if(fields)
    return out


def _raise_if(fields: Dict[str, str]) -> None:
    if fields:
        raise WorkloadError(400, 'invalid_workload', 'The workload is not valid.', fields)


def changed_fields(before: Workload, after: Workload) -> List[str]:
    """Names of the documented fields that differ, in the documented order (for the audit record)."""
    return [name for name in CUSTOM_FIELDS if getattr(before, name) != getattr(after, name)]
