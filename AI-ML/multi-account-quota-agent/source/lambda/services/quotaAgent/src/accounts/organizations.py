# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Registry of AWS Organizations that are onboarded by organization id.

An organization is an ORG item in the state table (pk REGISTRY, sk ORG#<o-id>) next to the ACCOUNT items it imports.
Registering one is a decision of an approver and of the stack: nothing is possible while the stack parameter
AllowedOrganizationIds is empty, and only the organizations listed there can be registered. The organization-wide external
id is generated once, kept only in SSM (SecureString) and returned once; no table, audit record or log ever holds it.

Everything here is approver-only. A caller who is not an approver gets an empty list or the same "not found" as for an
unknown organization, so the existence, the name and the size of an organization are never revealed to someone who may
only use some of its accounts; they meet organizations through the account summary, which counts what they may use.
"""

import contextvars
import logging
import os
import re
import shlex
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from accounts.authz import actor_sub, is_approver
from accounts.models import (
    ACCOUNT_ID_RE, EXTERNAL_ID_RE, NOT_AVAILABLE_REASON, ORG_ID_RE, OU_ID_RE, REASON_ORG_REMOVED, ROOT_ID_RE, SOURCE_ORG,
    STATUS_ACTIVE, STATUS_DISABLED, STATUS_ERROR, STATUS_PENDING_ROLE, AccountAccessError, AccountForbidden,
    decode_ou_tree, is_valid_region,
)
from accounts.org_discovery import (
    OrgDeadline, OrgDiscoveryError, OrgMismatch, OrganizationsDirectory, discovery_client,
)
from accounts.registry import ACCOUNT_PREFIX, ORG_PREFIX, ORGOU_PREFIX, REGISTRY_PK, AccountRegistry

logger = logging.getLogger(__name__)

MAX_ORGANIZATIONS = 10
# Metric series read per account and Region by one full scan of the default services. Assumed; equal to
# scripts/pricing.json scale.assumed.usage_metric_queries_per_scan (a test pins both).
SCAN_QUERIES_PER_ACCOUNT_REGION = 1200
SCHEMA_VERSION = 1
LEASE_SECONDS = 900
VERIFY_DEADLINE_SECONDS = 12.0
ONBOARDING_TEMPLATE = 'spoke/multi-account-quota-agent-org-onboarding.template.yaml'
SPOKE_TEMPLATE_FILE = 'multi-account-quota-agent-spoke.template.yaml'
ONBOARDING_TEMPLATE_FILE = 'multi-account-quota-agent-org-onboarding.template.yaml'
SYNC_RUNNING_STATUSES = ('queued', 'running')

MAX_INCLUDE_OUS = 100
MAX_EXCLUDE_OUS = 100
MAX_EXCLUDE_ACCOUNTS = 500
MAX_RULES = 50
MAX_GROUPS = 20
MAX_REGIONS = 30

CONFIG_FIELDS = (
    'alias', 'discovery_account_id', 'discovery_role_arn', 'include_ou_ids', 'exclude_ou_ids', 'exclude_account_ids',
    'include_management_account', 'default_regions', 'default_allowed_groups', 'rules', 'sync_enabled', 'external_id',
    'discovery_account_kind',
)
REQUIRED_FIELDS = ('alias', 'discovery_account_id', 'include_ou_ids', 'exclude_ou_ids', 'exclude_account_ids',
                   'include_management_account')
# Attributes an update of the configuration may write. Sync state, the import decision, the external id parameter and
# the creation record are never in this list, so an edit during a sync cannot undo the sync and the reverse.
CONFIG_ATTRIBUTES = (
    'alias', 'discovery_account_id', 'discovery_role_arn', 'include_ou_ids', 'exclude_ou_ids', 'exclude_account_ids',
    'include_management_account', 'default_regions', 'default_allowed_groups', 'rules', 'sync_enabled',
    'discovery_account_kind',
)
# What the caller may say about the discovery account until a verify has seen it: the account that deploys the onboarding
# stack is either the management account or a delegated administrator for CloudFormation StackSets.
DISCOVERY_ACCOUNT_KINDS = ('management', 'delegated_admin')
DEPLOYED_IN_BY_KIND = {'management': 'ManagementAccount', 'delegated_admin': 'DelegatedAdmin'}
# The command asks Organizations for the root id where it runs (the management account or a delegated administrator can
# read it), so an organization whose root id the hub could not read yet still gets a command that needs no editing.
ROOT_ID_COMMAND = '"$(aws organizations list-roots --query \'Roots[0].Id\' --output text)"'
DEPLOYED_IN_UNKNOWN = '<ManagementAccount or DelegatedAdmin>'
SCOPE_ATTRIBUTES = ('include_ou_ids', 'exclude_ou_ids', 'exclude_account_ids', 'include_management_account',
                    'default_regions', 'default_allowed_groups', 'rules')

_ALIAS_RE = re.compile(r'^[\w .@:/()-]{1,64}\Z')
_GROUP_RE = re.compile(r'^[A-Za-z0-9_.+=@-]{1,128}\Z')
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f]')
_SYNC_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,64}\Z')


class OrganizationsDisabled(Exception):
    """AllowedOrganizationIds is empty: every organization write is refused (HTTP 409 organizations_disabled)."""


class OrganizationNotAllowed(Exception):
    """The organization id is not in AllowedOrganizationIds (HTTP 403 organization_not_allowed)."""


class OrganizationNotFound(AccountAccessError):
    """Unknown organization, or a caller who may not see organizations: one answer for both (HTTP 404)."""

    def __init__(self, org_id: str):
        super().__init__(org_id, NOT_AVAILABLE_REASON)


class OrganizationUnavailable(Exception):
    """The registration could not be completed (the SSM parameter could not be written); nothing was kept (HTTP 502)."""


class OrganizationLimitReached(Exception):
    """MAX_ORGANIZATIONS are registered (HTTP 409 organization_limit_reached)."""


class SyncInProgress(Exception):
    """A sync (or a removal) holds the lease of the organization (HTTP 409 sync_in_progress)."""


class OrganizationDeleting(Exception):
    """The organization is being removed (HTTP 409 organization_deleting)."""


@dataclass(frozen=True)
class OrgRegistrationResult:
    organization: Dict[str, Any]            # OrgView
    created: bool
    external_id: Optional[str] = None       # returned once, only when this call created the SSM parameter
    onboarding: Dict[str, str] = field(default_factory=dict)
    verify: Dict[str, Any] = field(default_factory=dict)
    sync_recommended: bool = False
    changed_fields: Tuple[str, ...] = ()    # the configuration attributes that this call changed (empty for a new organization)


class _Raw(str):
    """A fixed fragment of a command that must reach the shell as it is (never built from a field of an organization)."""


@dataclass(frozen=True)
class DeleteResult:
    members_affected: int
    external_id_retained: bool


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _num(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _plain(value: Any) -> Any:
    """DynamoDB numbers and sets as plain JSON values."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v) for v in value]
    return value


# -- validation of the configuration -------------------------------------------------------

def _string_list(fields: Mapping[str, Any], name: str, limit: int, check: Callable[[str], bool], what: str,
                 minimum: int = 0) -> List[str]:
    value = fields[name]
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f'{name} must be a list of strings')
    if len(value) < minimum or len(value) > limit:
        raise ValueError(f'{name} must hold {"at least " + str(minimum) + " and " if minimum else ""}at most {limit} entries')
    if any(not check(item) for item in value):
        raise ValueError(f'{name} must contain {what}')
    return list(dict.fromkeys(value))


def validate_configuration(fields: Mapping[str, Any], *, default_region: str,
                           reader_role_name: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """Check a PUT body. Returns the configuration to store and the optional caller-supplied external id.

    Every scope field is required on every call and there are no defaults for them: a script that forgets one must
    fail, not widen the import. ValueError carries the message of the 400 answer.
    """
    unknown = sorted(set(fields) - set(CONFIG_FIELDS))
    if unknown:
        raise ValueError(f'{unknown[0]} is not a known field')
    for name in REQUIRED_FIELDS:
        if name not in fields or fields[name] is None:
            raise ValueError(f'{name} is required')

    alias = fields['alias']
    if not isinstance(alias, str):
        raise ValueError('alias must be a string')
    alias = _CONTROL_CHARS_RE.sub('', alias).strip()
    if not _ALIAS_RE.match(alias):
        raise ValueError('alias must be 1 to 64 letters, digits, spaces and . @ : / ( ) -')

    discovery_account = fields['discovery_account_id']
    if not isinstance(discovery_account, str) or not (discovery_account == 'self' or ACCOUNT_ID_RE.match(discovery_account)):
        raise ValueError('discovery_account_id must be a 12-digit account id or "self"')
    role_arn = fields.get('discovery_role_arn')
    if discovery_account == 'self':
        if role_arn:
            raise ValueError('discovery_role_arn is not allowed with discovery_account_id "self"')
        role_arn = ''
    else:
        expected = f'arn:aws:iam::{discovery_account}:role/{reader_role_name}'
        if role_arn in (None, ''):
            role_arn = expected
        elif not isinstance(role_arn, str) or role_arn != expected:
            raise ValueError(f'discovery_role_arn must be {expected.replace(discovery_account, "<discovery_account_id>")}: '
                             'the role must be in the discovery account and have that name, without a path')

    include = fields['include_ou_ids']
    if not isinstance(include, list) or any(not isinstance(item, str) for item in include):
        raise ValueError('include_ou_ids must be a list of strings')
    if not 1 <= len(include) <= MAX_INCLUDE_OUS:
        raise ValueError(f'include_ou_ids must hold 1 to {MAX_INCLUDE_OUS} entries; use ["*"] for the whole organization')
    include = list(dict.fromkeys(include))
    if include != ['*'] and not (len(include) == 1 and ROOT_ID_RE.match(include[0])) \
            and not all(OU_ID_RE.match(item) for item in include):
        raise ValueError('include_ou_ids must be OU ids (ou-...), exactly one root id (r-...) or exactly ["*"]')

    exclude_ous = _string_list(fields, 'exclude_ou_ids', MAX_EXCLUDE_OUS, lambda v: bool(OU_ID_RE.match(v)), 'OU ids (ou-...)')
    exclude_accounts = _string_list(fields, 'exclude_account_ids', MAX_EXCLUDE_ACCOUNTS,
                                    lambda v: bool(ACCOUNT_ID_RE.match(v)), '12-digit account ids')
    include_management = fields['include_management_account']
    if not isinstance(include_management, bool):
        raise ValueError('include_management_account must be true or false')

    regions = fields.get('default_regions')
    regions = [default_region] if regions is None else _string_list(
        fields, 'default_regions', MAX_REGIONS, is_valid_region, 'valid AWS Region names', minimum=1)
    groups = fields.get('default_allowed_groups')
    groups = [] if groups is None else _string_list(
        fields, 'default_allowed_groups', MAX_GROUPS, lambda v: bool(_GROUP_RE.match(v)), 'Cognito group names')
    rules = _validated_rules(fields.get('rules'))
    sync_enabled = fields.get('sync_enabled', True)
    if not isinstance(sync_enabled, bool):
        raise ValueError('sync_enabled must be true or false')
    external_id = fields.get('external_id')
    if external_id is not None and (not isinstance(external_id, str) or not EXTERNAL_ID_RE.match(external_id)):
        raise ValueError('external_id must be 16 to 64 characters from A-Z a-z 0-9 + = , . @ : / -')
    account_kind = fields.get('discovery_account_kind')
    if account_kind in (None, ''):
        account_kind = ''
    elif not isinstance(account_kind, str) or account_kind not in DISCOVERY_ACCOUNT_KINDS:
        raise ValueError(f'discovery_account_kind must be one of {", ".join(DISCOVERY_ACCOUNT_KINDS)}')

    return {
        'alias': alias, 'discovery_account_id': discovery_account, 'discovery_role_arn': role_arn,
        'include_ou_ids': include, 'exclude_ou_ids': exclude_ous, 'exclude_account_ids': exclude_accounts,
        'include_management_account': include_management, 'default_regions': regions,
        'default_allowed_groups': groups, 'rules': rules, 'sync_enabled': sync_enabled,
        'discovery_account_kind': account_kind,
    }, external_id


def _validated_rules(rules: Any) -> List[Dict[str, Any]]:
    if rules is None:
        return []
    if not isinstance(rules, list) or any(not isinstance(rule, dict) for rule in rules):
        raise ValueError('rules must be a list of objects')
    if len(rules) > MAX_RULES:
        raise ValueError(f'rules must hold at most {MAX_RULES} entries')
    seen = set()
    out = []
    for position, rule in enumerate(rules):
        unknown = sorted(set(rule) - {'ou_id', 'allowed_groups', 'regions'})
        if unknown:
            raise ValueError(f'rules[{position}].{unknown[0]} is not a known field')
        ou_id = rule.get('ou_id')
        if not isinstance(ou_id, str) or not OU_ID_RE.match(ou_id):
            raise ValueError(f'rules[{position}].ou_id must be an OU id (ou-...)')
        if ou_id in seen:
            raise ValueError(f'rules[{position}].ou_id repeats an earlier rule')
        seen.add(ou_id)
        if 'allowed_groups' not in rule and 'regions' not in rule:
            raise ValueError(f'rules[{position}] needs allowed_groups, regions or both')
        entry: Dict[str, Any] = {'ou_id': ou_id}
        if 'allowed_groups' in rule:
            entry['allowed_groups'] = _string_list(
                {'g': rule['allowed_groups']}, 'g', MAX_GROUPS, lambda v: bool(_GROUP_RE.match(v)), 'Cognito group names')
        if 'regions' in rule:
            entry['regions'] = _string_list({'r': rule['regions']}, 'r', MAX_REGIONS, is_valid_region,
                                            'valid AWS Region names', minimum=1)
        out.append(entry)
    return out


class OrganizationRegistry:
    """Approver-only registry of organizations. Items live in STATE_TABLE under pk REGISTRY, sk ORG#<org_id>."""

    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time, *, registry: Optional[AccountRegistry] = None,
                 ssm_client: Any = None, sts_client: Any = None,
                 verify_deadline_seconds: float = VERIFY_DEADLINE_SECONDS,
                 session_factory: Callable[[], Any] = boto3.session.Session):
        self._accounts = registry or AccountRegistry(table_name=table_name, ddb_resource=ddb_resource,
                                                     ssm_client=ssm_client, sts_client=sts_client, clock=clock)
        self._clock = clock if registry is None else registry.clock
        self._verify_deadline = verify_deadline_seconds
        self._session_factory = session_factory
        self._reader_role_name = os.environ.get('ORG_READER_ROLE_NAME') or 'MultiAccountQuotaAgentOrgReaderRole'

    # -- plumbing -----------------------------------------------------------

    @property
    def accounts(self) -> AccountRegistry:
        return self._accounts

    @property
    def enabled(self) -> bool:
        return self._accounts.organizations_enabled

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    def _table(self):
        return self._accounts.table()

    def _ssm(self):
        return self._accounts.ssm()

    @staticmethod
    def _key(org_id: str) -> Dict[str, str]:
        return {'pk': REGISTRY_PK, 'sk': f'{ORG_PREFIX}{org_id}'}

    @staticmethod
    def _ou_key(org_id: str) -> Dict[str, str]:
        return {'pk': REGISTRY_PK, 'sk': f'{ORGOU_PREFIX}{org_id}'}

    def param_name(self, org_id: str) -> str:
        return self._accounts.external_id_param_name(org_id)

    def get_item(self, org_id: str, *, consistent: bool = True) -> Optional[Dict[str, Any]]:
        if not ORG_ID_RE.match(org_id or ''):
            return None
        return self._table().get_item(Key=self._key(org_id), ConsistentRead=consistent).get('Item')

    def list_items(self) -> List[Dict[str, Any]]:
        table = self._table()
        items: List[Dict[str, Any]] = []
        kwargs: Dict[str, Any] = {'KeyConditionExpression': 'pk = :pk AND begins_with(sk, :p)',
                                  'ExpressionAttributeValues': {':pk': REGISTRY_PK, ':p': ORG_PREFIX},
                                  'ConsistentRead': True}
        while True:
            page = table.query(**kwargs)
            items.extend(page.get('Items', []))
            if not page.get('LastEvaluatedKey'):
                return items
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']

    def _require_approver(self, ctx: Any, what: str) -> None:
        if not is_approver(ctx):
            raise AccountForbidden('', f'Only quota approvers can {what}.')

    def _visible(self, ctx: Any, org_id: str) -> Dict[str, Any]:
        """The ORG item for an approver; the same NotFound for an unknown organization and for anyone else."""
        if not is_approver(ctx):
            raise OrganizationNotFound(org_id)
        item = self.get_item(org_id)
        if item is None:
            raise OrganizationNotFound(org_id)
        return item

    def _members(self) -> List[Any]:
        return self._accounts.all_views()

    # -- the view -----------------------------------------------------------

    def _counts_by_org(self) -> Dict[str, Dict[str, int]]:
        counts: Dict[str, Dict[str, int]] = {}
        try:
            members = self._members()
        except Exception:  # noqa: BLE001 - the counts are decoration; the registration must not fail on them
            logger.exception('Could not read the members of the organizations')
            return counts
        for view in members:
            if not view.org_id or view.source != SOURCE_ORG:
                continue
            entry = counts.setdefault(view.org_id, {'imported': 0, STATUS_ACTIVE: 0, STATUS_PENDING_ROLE: 0,
                                                    STATUS_DISABLED: 0, STATUS_ERROR: 0, 'departed': 0})
            entry['imported'] += 1
            entry[view.status] = entry.get(view.status, 0) + 1
            if view.org_state == 'LEFT':
                entry['departed'] += 1
        return counts

    def view(self, item: Mapping[str, Any], counts: Optional[Mapping[str, int]] = None) -> Dict[str, Any]:
        """OrgView (approvers only): the configuration, the state of the last sync and the member counts."""
        counts = counts or {}
        status = str(item.get('sync_status') or 'never')
        if status in SYNC_RUNNING_STATUSES and float(item.get('sync_lease_until') or 0) < self._clock():
            status = 'interrupted'
        sync_counts = _plain(item.get('sync_counts') or {})
        regions = [str(r) for r in item.get('default_regions') or ()]
        in_scope = _num(sync_counts.get('in_scope'))
        role_arn = str(item.get('discovery_role_arn') or '')
        is_management = item.get('discovery_is_management')
        return {
            'org_id': item['org_id'], 'alias': str(item.get('alias') or ''),
            'discovery': {'account_id': str(item.get('discovery_account_id') or ''), 'role_arn': role_arn,
                          'kind': 'role' if role_arn else 'hub',
                          'is_management_account': is_management if isinstance(is_management, bool) else None,
                          'management_account_id': str(item.get('management_account_id') or '')},
            'scope': {'include_ou_ids': [str(v) for v in item.get('include_ou_ids') or ()],
                      'exclude_ou_ids': [str(v) for v in item.get('exclude_ou_ids') or ()],
                      'exclude_account_ids': [str(v) for v in item.get('exclude_account_ids') or ()],
                      'include_management_account': bool(item.get('include_management_account'))},
            'defaults': {'regions': regions, 'allowed_groups': [str(v) for v in item.get('default_allowed_groups') or ()]},
            'rules': _plain(list(item.get('rules') or [])),
            'sync': {'enabled': bool(item.get('sync_enabled', True)), 'import_confirmed': bool(item.get('import_confirmed')),
                     'status': status, 'sync_id': str(item.get('sync_id') or ''), 'phase': str(item.get('sync_phase') or ''),
                     'started_at': str(item.get('sync_started_at') or ''), 'finished_at': str(item.get('sync_finished_at') or ''),
                     'last_ok_at': str(item.get('last_ok_sync_at') or ''), 'dry_run': bool(item.get('sync_dry_run')),
                     'error': str(item.get('sync_error') or '')},
            'counts': {'listed': _num(sync_counts.get('listed')), 'in_scope': in_scope,
                       'imported': counts.get('imported', 0), 'active': counts.get(STATUS_ACTIVE, 0),
                       'pending_role': counts.get(STATUS_PENDING_ROLE, 0), 'disabled': counts.get(STATUS_DISABLED, 0),
                       'error': counts.get(STATUS_ERROR, 0), 'departed': counts.get('departed', 0),
                       'departures_held': _num(sync_counts.get('departures_held')),
                       'excluded': _num(sync_counts.get('excluded')), 'ous': _num(sync_counts.get('ous')),
                       'groups_widening_held': _num(sync_counts.get('groups_widening_held')),
                       'estimated_queries_per_full_scan': in_scope * max(1, len(regions)) * SCAN_QUERIES_PER_ACCOUNT_REGION},
            'created_at': str(item.get('created_at') or ''), 'updated_at': str(item.get('updated_at') or ''),
        }

    # -- reads --------------------------------------------------------------

    def list(self, ctx: Any) -> List[Dict[str, Any]]:
        if not is_approver(ctx):
            return []
        items = sorted(self.list_items(), key=lambda i: (str(i.get('alias') or '').lower(), i['org_id']))
        counts = self._counts_by_org()
        return [self.view(item, counts.get(item['org_id'])) for item in items]

    def get(self, ctx: Any, org_id: str) -> Dict[str, Any]:
        item = self._visible(ctx, org_id)
        return self.view(item, self._counts_by_org().get(org_id))

    def ou_tree(self, ctx: Any, org_id: str) -> List[Dict[str, Any]]:
        """The whole OU tree of an organization with the number of members under each OU (descendants included)."""
        self._visible(ctx, org_id)
        stored = self._table().get_item(Key=self._ou_key(org_id), ConsistentRead=True).get('Item') or {}
        nodes = decode_ou_tree(stored.get('tree', b''))
        by_id = {n['id']: n for n in nodes}
        under: Dict[str, int] = {}
        for view in self._members():
            if view.org_id == org_id and view.source == SOURCE_ORG:
                for ou_id in view.ou_path:
                    under[ou_id] = under.get(ou_id, 0) + 1
        out = []
        for node in nodes:
            path, current, guard = [], node, 0
            while current is not None and guard < 10:
                path.append(current['id'])
                current = by_id.get(str(current.get('parent') or ''))
                guard += 1
            out.append({'ou_id': node['id'], 'name': str(node.get('name') or '') or node['id'],
                        'parent_id': str(node.get('parent') or ''), 'path': list(reversed(path)),
                        'accounts': under.get(node['id'], 0)})
        return sorted(out, key=lambda o: (len(o['path']), o['name'].lower(), o['ou_id']))

    # -- registration ---------------------------------------------------------

    def put(self, ctx: Any, org_id: str, **fields: Any) -> OrgRegistrationResult:
        """Register an organization or replace its configuration. The external id is created with the registration,
        returned once and never stored in the table."""
        self._require_approver(ctx, 'register organizations')
        if not self.enabled:
            raise OrganizationsDisabled('Organization onboarding is off')
        if not ORG_ID_RE.match(org_id or ''):
            raise ValueError('org_id must be an AWS Organizations id (o-...)')
        if org_id not in self._accounts.allowed_organization_ids():
            raise OrganizationNotAllowed('This organization is not in the stack parameter AllowedOrganizationIds.')
        config, supplied_id = validate_configuration(
            fields, default_region=self._accounts.default_region, reader_role_name=self._reader_role_name)
        sub = actor_sub(ctx)
        now = _now_iso()
        existing = self.get_item(org_id)
        if existing is None and len(self.list_items()) >= MAX_ORGANIZATIONS:
            raise OrganizationLimitReached(f'At most {MAX_ORGANIZATIONS} organizations can be registered.')
        created = existing is None
        lost_race = False
        if created:
            item = {**self._key(org_id), 'org_id': org_id, 'schema_version': SCHEMA_VERSION, **config,
                    'external_id_param': self.param_name(org_id), 'import_confirmed': False,
                    'created_at': now, 'created_by': sub, 'updated_at': now, 'updated_by': sub}
            try:
                self._table().put_item(Item=item, ConditionExpression='attribute_not_exists(pk)')
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                    raise
                created, lost_race, existing = False, True, self.get_item(org_id)   # only the winner writes the parameter
        if not created:
            if existing is None:
                raise OrganizationUnavailable('The organization could not be registered. Try again.')
            if existing.get('deleting'):
                raise OrganizationDeleting('This organization is being removed.')
            # What a verify found about the old discovery account says nothing about a different one.
            moved = existing.get('discovery_account_id') != config['discovery_account_id']
            item = self._update_configuration(org_id, config, sub, now, forget_verified=moved)
        param = str(item.get('external_id_param') or self.param_name(org_id))
        external_id = None if lost_race else self._ensure_parameter(org_id, param, supplied_id, compensate=created)
        self._accounts.invalidate_listing(all_views=True)
        self._accounts.invalidate_external_ids(param)
        changed = created or any(_plain(existing.get(a)) != _plain(item.get(a)) for a in SCOPE_ATTRIBUTES)
        changed_fields = () if created else tuple(
            name for name in CONFIG_ATTRIBUTES if _plain(existing.get(name)) != _plain(item.get(name)))
        verify = self._verify_item(ctx, item)
        item = self.get_item(org_id) or item
        return OrgRegistrationResult(
            organization=self.view(item, self._counts_by_org().get(org_id)), created=created, external_id=external_id,
            onboarding=self._onboarding(item, external_id), verify=verify, sync_recommended=changed,
            changed_fields=changed_fields)

    def _update_configuration(self, org_id: str, config: Mapping[str, Any], sub: str, now: str, *,
                              forget_verified: bool = False) -> Dict[str, Any]:
        names = {f'#c{i}': name for i, name in enumerate(CONFIG_ATTRIBUTES)}
        values = {f':c{i}': config[name] for i, name in enumerate(CONFIG_ATTRIBUTES)}
        names.update({'#ua': 'updated_at', '#ub': 'updated_by', '#dl': 'deleting'})
        values.update({':ua': now, ':ub': sub, ':no': False})
        sets = ', '.join([f'#c{i} = :c{i}' for i in range(len(CONFIG_ATTRIBUTES))] + ['#ua = :ua', '#ub = :ub'])
        expression = f'SET {sets}'
        if forget_verified:
            names['#dm'] = 'discovery_is_management'
            expression += ' REMOVE #dm'
        try:
            response = self._table().update_item(
                Key=self._key(org_id), UpdateExpression=expression,
                ConditionExpression='attribute_exists(pk) AND (attribute_not_exists(#dl) OR #dl = :no)',
                ExpressionAttributeNames=names, ExpressionAttributeValues=values, ReturnValues='ALL_NEW')
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                raise OrganizationDeleting('This organization is being removed.') from exc
            raise
        return response['Attributes']

    def _ensure_parameter(self, org_id: str, param: str, supplied: Optional[str], *, compensate: bool) -> Optional[str]:
        """Make sure the external id exists in SSM. Returns the id when this call wrote it (to be shown once), else None.

        Created with Overwrite=False. An existing parameter after a won create can only be left over from an earlier
        failure and is overwritten once. When the write fails, a new registration is undone (its item is deleted)."""
        ssm = self._ssm()
        if not compensate:
            try:
                ssm.get_parameter(Name=param)
                return None
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ParameterNotFound':
                    raise OrganizationUnavailable('The organization could not be updated. Try again.') from exc
        value = supplied or uuid.uuid4().hex
        try:
            try:
                ssm.put_parameter(Name=param, Value=value, Type='SecureString', Overwrite=False)
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ParameterAlreadyExists':
                    raise
                ssm.put_parameter(Name=param, Value=value, Type='SecureString', Overwrite=True)
        except (ClientError, BotoCoreError) as exc:
            logger.warning('Could not store the external id of an organization: %s', type(exc).__name__)
            if compensate:
                try:
                    self._table().delete_item(Key=self._key(org_id))
                except (ClientError, BotoCoreError):
                    logger.exception('Could not undo the registration of an organization')
                self._accounts.invalidate_listing(all_views=True)
            raise OrganizationUnavailable('The organization could not be registered. Nothing was saved; try again.') from exc
        return value

    # -- the onboarding commands --------------------------------------------

    def _onboarding(self, item: Mapping[str, Any], external_id: Optional[str]) -> Dict[str, str]:
        """The deploy commands for the onboarding stack. They carry the external id only when this call created it, and
        are built from quoted values, so a field of the organization can never inject shell syntax."""
        try:
            hub = self._accounts.hub_account_id
            agent_role = self._accounts.hub_agent_role_arn()
        except Exception:  # noqa: BLE001 - the registration is done; commands with a placeholder beat a lost external id
            hub, agent_role = '<hub account id>', '<hub agent role ARN>'
        scanner_role = self._accounts.hub_scanner_role_arn() or '<hub scanner role ARN>'
        include = [str(v) for v in item.get('include_ou_ids') or ()]
        # The whole organization is the root id. When the hub could not read it (the reader role is not deployed yet), the
        # command reads it where it runs instead of printing a placeholder.
        targets: Any = (str(item.get('root_id') or '') or _Raw(ROOT_ID_COMMAND)) if include == ['*'] else ','.join(include)
        ext = external_id or '<external id>'

        def deploy(extra: Sequence[Tuple[str, Any]], stack: str, template: str) -> str:
            params = [('HubAccountId', hub), ('HubAgentRoleArn', agent_role), ('HubScannerRoleArn', scanner_role),
                      ('ExternalId', ext), *extra]
            overrides = ' '.join(f'{k}={v if isinstance(v, _Raw) else shlex.quote(v)}' for k, v in params)
            return (f'aws cloudformation deploy --stack-name {stack} --template-file {template} '
                    f'--capabilities CAPABILITY_NAMED_IAM --parameter-overrides {overrides}')

        where = ('DeployedIn', self._deployed_in(item))
        template_url = ''
        base = self._accounts.template_url
        if base.endswith(SPOKE_TEMPLATE_FILE):
            template_url = base[:-len(SPOKE_TEMPLATE_FILE)] + ONBOARDING_TEMPLATE_FILE
        return {
            'template_file': ONBOARDING_TEMPLATE, 'template_url': template_url,
            'deploy_command': deploy([where, ('TargetOrganizationalUnitIds', targets)],
                                     'multi-account-quota-agent-org-onboarding', ONBOARDING_TEMPLATE),
            'reader_only_command': deploy([where, ('CreateSpokeStackSet', 'false')],
                                          'multi-account-quota-agent-org-onboarding', ONBOARDING_TEMPLATE),
            'management_account_spoke_command': deploy([('TrustMode', 'PrincipalArnCondition')],
                                                       'multi-account-quota-agent-spoke', 'spoke/multi-account-quota-agent-spoke.template.yaml'),
        }

    @staticmethod
    def _deployed_in(item: Mapping[str, Any]) -> str:
        """Where the onboarding stack runs, for the DeployedIn parameter: what a verify found, else what the caller said, else
        ManagementAccount when the hub reads the organization itself. Otherwise nothing is known (the reader role is not deployed
        yet), and a guess would roll the stack back (a StackSet created with the wrong CallAs), so the command says so."""
        is_management = item.get('discovery_is_management')
        if isinstance(is_management, bool):
            return 'ManagementAccount' if is_management else 'DelegatedAdmin'
        said = DEPLOYED_IN_BY_KIND.get(str(item.get('discovery_account_kind') or ''))
        if said:
            return said
        if str(item.get('discovery_account_id') or '') == 'self':
            return 'ManagementAccount'
        return DEPLOYED_IN_UNKNOWN

    # -- verify ---------------------------------------------------------------

    def verify(self, ctx: Any, org_id: str) -> Dict[str, Any]:
        """Can the reader role be assumed, does it belong to this organization, may it list the accounts? A failure is
        data (`ok` false with a safe message), never an error: the one-time external id of a registration must not be
        lost to a slow discovery account."""
        item = self._visible(ctx, org_id)
        return self._verify_item(ctx, item)

    def _failure(self, code: str, message: str, item: Mapping[str, Any]) -> Dict[str, Any]:
        return {'ok': False, 'status': 'error', 'verified_at': _now_iso(), 'discovery_is_management': None,
                'management_account_id': str(item.get('management_account_id') or ''),
                'feature_set': str(item.get('feature_set') or ''), 'error': message, 'error_code': code}

    def _verify_item(self, ctx: Any, item: Mapping[str, Any]) -> Dict[str, Any]:
        org_id = item['org_id']

        def read() -> Dict[str, str]:
            client = discovery_client(item, registry=self._accounts, sts=self._accounts.sts(), ctx=ctx,
                                      interactive=True, session_factory=self._session_factory)
            directory = OrganizationsDirectory(client, pace_seconds=0.0)
            info = directory.describe()
            if info['org_id'] != org_id:
                raise OrgMismatch()
            directory.check_list_access()
            info['root_id'] = directory.root_id()
            return info

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(contextvars.copy_context().run, read)
        try:
            info = future.result(timeout=self._verify_deadline)
        except FutureTimeout:
            return self._failure('timed_out', OrgDeadline.message, item)
        except OrgDiscoveryError as exc:
            return self._failure(exc.code, exc.message, item)
        except Exception:  # noqa: BLE001 - never a raw exception text, never a 5xx for the one-time registration
            logger.exception('Organization verify failed')
            return self._failure('unavailable', OrgDiscoveryError.message, item)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        account = str(item.get('discovery_account_id') or '')
        if account == 'self':
            try:
                account = self._accounts.hub_account_id
            except Exception:  # noqa: BLE001 - only the management flag is lost
                account = ''
        is_management = bool(account) and info['management_account_id'] == account
        try:
            self._table().update_item(
                Key=self._key(org_id), ConditionExpression='attribute_exists(pk)',
                UpdateExpression='SET management_account_id = :m, root_id = :r, feature_set = :f, discovery_is_management = :d',
                ExpressionAttributeValues={':m': info['management_account_id'], ':r': info.get('root_id', ''),
                                           ':f': info['feature_set'], ':d': is_management})
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                logger.warning('Could not store the result of a verify: %s', type(exc).__name__)
        return {'ok': True, 'status': 'ok', 'verified_at': _now_iso(), 'discovery_is_management': is_management,
                'management_account_id': info['management_account_id'], 'feature_set': info['feature_set'],
                'error': '', 'error_code': ''}

    # -- the sync lease -------------------------------------------------------

    def acquire_lease(self, org_id: str, sync_id: str, *, now: Optional[float] = None, status: str = 'queued',
                      import_confirmed: bool = False) -> bool:
        """Take the sync lease in ONE conditional update. False when another sync holds it, the organization is being
        removed or it does not exist. With `import_confirmed` the same write records the import decision."""
        now = self._clock() if now is None else now
        names = {'#st': 'sync_status', '#id': 'sync_id', '#l': 'sync_lease_until', '#dl': 'deleting', '#ph': 'sync_phase'}
        values: Dict[str, Any] = {':st': status, ':id': sync_id, ':until': int(now) + LEASE_SECONDS, ':now': int(now),
                                  ':no': False, ':ph': 'lease'}
        expression = 'SET #st = :st, #id = :id, #l = :until, #ph = :ph'
        if import_confirmed:
            names['#ic'] = 'import_confirmed'
            values[':yes'] = True
            expression += ', #ic = :yes'
        try:
            self._table().update_item(
                Key=self._key(org_id), UpdateExpression=expression,
                ConditionExpression=('attribute_exists(pk) AND (attribute_not_exists(#l) OR #l < :now) '
                                     'AND (attribute_not_exists(#dl) OR #dl = :no)'),
                ExpressionAttributeNames=names, ExpressionAttributeValues=values)
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                return False
            raise
        return True

    def release_lease(self, org_id: str, sync_id: str, *, error: str = '') -> None:
        """Give the lease back (only while it is still this sync's); with `error` the sync is recorded as failed."""
        names = {'#id': 'sync_id', '#l': 'sync_lease_until', '#st': 'sync_status', '#e': 'sync_error'}
        values: Dict[str, Any] = {':id': sync_id, ':zero': 0}
        expression = 'SET #l = :zero'
        if error:
            values.update({':st': 'error', ':e': error})
            expression += ', #st = :st, #e = :e'
        else:
            names.pop('#st'), names.pop('#e')
        try:
            self._table().update_item(
                Key=self._key(org_id), ConditionExpression='attribute_exists(pk) AND #id = :id',
                UpdateExpression=expression, ExpressionAttributeNames=names, ExpressionAttributeValues=values)
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                logger.warning('Could not release the sync lease: %s', type(exc).__name__)

    def queue_sync(self, ctx: Any, org_id: str, *, import_confirmed: bool = False) -> Tuple[str, Dict[str, Any]]:
        """Claim the lease for a sync requested through the API. Returns (sync_id, ORG item). The caller then invokes the
        OrgSync function and calls release_lease if that fails."""
        item = self._visible(ctx, org_id)
        if not self.enabled:
            raise OrganizationsDisabled('Organization onboarding is off')
        if org_id not in self._accounts.allowed_organization_ids():
            raise OrganizationNotAllowed('This organization is not in the stack parameter AllowedOrganizationIds.')
        if item.get('deleting'):
            raise OrganizationDeleting('This organization is being removed.')
        sync_id = str(uuid.uuid4())
        if not self.acquire_lease(org_id, sync_id, status='queued', import_confirmed=import_confirmed):
            raise SyncInProgress('A sync of this organization is already running.')
        return sync_id, self.get_item(org_id) or item

    # -- removal ----------------------------------------------------------------

    def delete(self, ctx: Any, org_id: str, *, members: str = 'disable') -> int:
        return self.delete_detailed(ctx, org_id, members=members).members_affected

    def delete_detailed(self, ctx: Any, org_id: str, *, members: str = 'disable') -> DeleteResult:
        """Remove an organization. Its members are disabled (`org_removed`) or deleted; members that were converted to
        manual accounts lose their organization attributes. The shared external id is deleted at the end, only when no
        account still names it. The removal takes the sync lease, so it never runs next to a sync."""
        self._require_approver(ctx, 'remove organizations')
        if members not in ('disable', 'remove'):
            raise ValueError('members must be "disable" or "remove"')
        item = self._visible(ctx, org_id)
        lease = f'delete-{uuid.uuid4()}'
        now = int(self._clock())
        table = self._table()
        try:
            table.update_item(
                Key=self._key(org_id), ConditionExpression='attribute_exists(pk) AND (attribute_not_exists(sync_lease_until) '
                                                           'OR sync_lease_until < :now)',
                UpdateExpression='SET deleting = :yes, sync_id = :id, sync_lease_until = :until, sync_status = :st',
                ExpressionAttributeValues={':yes': True, ':id': lease, ':until': now + LEASE_SECONDS, ':now': now,
                                           ':st': 'running'})
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                raise SyncInProgress('A sync of this organization is running. Try again when it has finished.') from exc
            raise
        param = str(item.get('external_id_param') or self.param_name(org_id))
        try:
            affected = self._apply_to_members(org_id, members)
            table.delete_item(Key=self._key(org_id))
            table.delete_item(Key=self._ou_key(org_id))
        except Exception:
            self.release_lease(org_id, lease, error='The removal did not finish. Choose Remove again.')
            raise
        retained = self._parameter_still_named(param)
        if not retained:
            try:
                self._ssm().delete_parameter(Name=param)
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ParameterNotFound':
                    raise
        self._accounts.invalidate_external_ids(param)
        self._accounts.invalidate_listing(all_views=True)
        return DeleteResult(members_affected=affected, external_id_retained=retained)

    def account_items(self, *, org_id: str = '', param: str = '') -> Iterable[Dict[str, Any]]:
        """Every ACCOUNT item (optionally only those of one organization, or naming one external id parameter), read
        consistently and page by page: the sync works from this, never from the cached listing."""
        table = self._table()
        kwargs: Dict[str, Any] = {'KeyConditionExpression': 'pk = :pk AND begins_with(sk, :p)',
                                  'ExpressionAttributeValues': {':pk': REGISTRY_PK, ':p': ACCOUNT_PREFIX},
                                  'ConsistentRead': True}
        if org_id:
            kwargs['FilterExpression'] = 'org_id = :o'
            kwargs['ExpressionAttributeValues'][':o'] = org_id
        elif param:
            kwargs['FilterExpression'] = 'external_id_param = :param'
            kwargs['ExpressionAttributeValues'][':param'] = param
        while True:
            page = table.query(**kwargs)
            yield from page.get('Items', [])
            if not page.get('LastEvaluatedKey'):
                return
            kwargs['ExclusiveStartKey'] = page['LastEvaluatedKey']

    def _apply_to_members(self, org_id: str, mode: str) -> int:
        table = self._table()
        affected = 0
        org_attributes = ('org_id', 'ou_id', 'ou_path', 'org_name', 'org_state', 'last_seen_at', 'left_at')
        for item in list(self.account_items(org_id=org_id)):
            key = {'pk': item['pk'], 'sk': item['sk']}
            account_id = str(item['account_id'])
            try:
                if item.get('source') == SOURCE_ORG and mode == 'remove':
                    table.delete_item(Key=key, ConditionExpression='#src = :o AND org_id = :org',
                                      ExpressionAttributeNames={'#src': 'source'},
                                      ExpressionAttributeValues={':o': SOURCE_ORG, ':org': org_id})
                elif item.get('source') == SOURCE_ORG:
                    table.update_item(
                        Key=key, ConditionExpression='#src = :o AND org_id = :org',
                        UpdateExpression='SET #s = :d, disabled_reason = :r',
                        ExpressionAttributeNames={'#s': 'status', '#src': 'source'},
                        ExpressionAttributeValues={':o': SOURCE_ORG, ':org': org_id, ':d': STATUS_DISABLED,
                                                   ':r': REASON_ORG_REMOVED})
                else:
                    names = {f'#a{i}': a for i, a in enumerate(org_attributes)}
                    table.update_item(
                        Key=key, ConditionExpression='org_id = :org',
                        UpdateExpression='REMOVE ' + ', '.join(names), ExpressionAttributeNames=names,
                        ExpressionAttributeValues={':org': org_id})
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                    raise
                continue
            affected += 1
            self._accounts.notify_removed(account_id)       # cached credentials of the member are dropped
        return affected

    def _parameter_still_named(self, param: str) -> bool:
        return any(True for _ in self.account_items(param=param))

    # -- member helpers for the sync -------------------------------------------

    def load_members(self, org_id: str) -> Dict[str, Dict[str, Any]]:
        """Every ACCOUNT item that names this organization, by account id, read consistently (the cache is bypassed)."""
        return {str(i['account_id']): i for i in self.account_items(org_id=org_id)}


_instance: Optional[OrganizationRegistry] = None
_instance_lock = threading.Lock()


def get_organization_registry() -> OrganizationRegistry:
    """The process-wide organization registry; it shares the account registry (and its caches) of the client factory."""
    global _instance
    with _instance_lock:
        if _instance is None:
            from accounts.factory import get_account_registry
            _instance = OrganizationRegistry(registry=get_account_registry())
        return _instance


def reset_organization_registry(instance: Optional[OrganizationRegistry] = None) -> None:
    """Replace (tests) or drop the process-wide organization registry."""
    global _instance
    with _instance_lock:
        _instance = instance
