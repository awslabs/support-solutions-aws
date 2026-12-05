# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""OrgSync Lambda: imports the member accounts of registered AWS organizations.

The deployed function is `src.accounts.org_sync.handler`. It runs on the schedule `{"source": "multi-account-quota-agent.schedule",
"action": "sync_all"}` and for POST /organizations/{org_id}/sync, which queues one organization with a conditional write
and invokes this function asynchronously. Nothing here is interactive: a sync may take minutes, so it keeps its lease alive
and stops starting work when the time left runs short.

The rules that keep an import safe:
  * the first sync of a new organization only counts what it would import (a dry run); an approver starts the import;
  * the sync never deletes an item and never widens the groups of an existing member by itself;
  * nothing is written after a failed listing, and members that vanish from a much smaller listing are held back;
  * every write is one item at a time and conditional, so a second sync, a hand edit or a status flip cannot be undone.
"""

import contextvars
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from accounts.models import (
    ORG_ID_RE, ORG_STATE_ACTIVE, ORG_STATE_LEFT, ORG_SYNC_SUB, REASON_ORG_EXCLUDED, REASON_ORG_LEFT, REASON_ORG_NOT_ALLOWED,
    REASON_ORG_STATE, SOURCE_ORG, STATUS_ACTIVE, STATUS_DISABLED, STATUS_PENDING_ROLE, SYNC_OWNED_REASONS, clean_name,
    decode_ou_tree, encode_ou_tree,
)
from accounts.org_discovery import MSG_UNAVAILABLE, OrganizationsDirectory, OrgAccount, OrgDiscoveryError, OrgSnapshot, discovery_client
from accounts.organizations import LEASE_SECONDS, SCAN_QUERIES_PER_ACCOUNT_REGION, OrganizationRegistry
from accounts.registry import REGISTRY_PK
from audit import events
from context import Actor, RequestContext, reset_current_context, set_current_context
from observability.metrics import emit_metric
from settings import env_int

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2
WRITE_STOP_MS = 60_000              # no new member write is started with less than this left
VERIFY_STOP_MS = 120_000            # the verify loop stops with less than this left
HEARTBEAT_EVERY_WRITES = 50
SAMPLE_LIMIT = 25
DEPARTURE_GUARD_MIN_LIVE = 20
DEPARTURE_GUARD_RATIO = 0.5
OU_TREE_REFRESH_SECONDS = 7 * 86400
VERIFY_WORKERS = 8
INLINE_BUDGET_MS = 25_000           # an inline sync (no OrgSync function configured: tests, local runs)
INLINE_STOP_MS = 2_000              # ...which starts no new work with less than this left
_CORRELATION_RE = re.compile(r'^[A-Za-z0-9-]{8,64}\Z')
_SYNC_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,64}\Z')

MSG_SYNC_OFF = 'Sync is off for this organization'
MSG_NOT_ALLOWED = 'This organization is no longer in the stack parameter AllowedOrganizationIds.'
MSG_DEPARTURES_HELD = ('Departures held back: the listing is much smaller than the known members. '
                       'Run Sync again with confirmation if this is expected.')
MSG_STOPPED = 'The organization was removed or changed during the sync. Nothing more was written.'
MSG_UNEXPECTED = 'The sync stopped unexpectedly. The next sync starts again.'
MSG_OUT_OF_TIME = 'The sync ran out of time before every change was written. The next sync continues.'
MSG_WRONG_ORGANIZATION = 'The role belongs to a different organization.'

COUNT_KEYS = ('listed', 'in_scope', 'created', 'updated', 'unchanged', 'restored', 'disabled_state', 'excluded', 'departed',
              'conflicts', 'skipped_manual', 'hub_skipped', 'non_active', 'capped', 'raced', 'verified_ok', 'verified_failed',
              'verify_skipped_backoff', 'pending_remaining', 'ous', 'ou_names_pending', 'groups_widening_held',
              'departures_held', 'would_create', 'estimated_queries_per_full_scan')


@dataclass
class SyncResult:
    org_id: str
    sync_id: str
    status: str = 'ok'                       # ok | partial | error | skipped
    counts: Dict[str, Any] = field(default_factory=dict)
    error: str = ''
    dry_run: bool = False
    duration_ms: int = 0
    skipped: str = ''

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {'org_id': self.org_id, 'sync_id': self.sync_id, 'status': self.status,
                               'dry_run': self.dry_run, 'duration_ms': self.duration_ms, 'counts': dict(self.counts)}
        if self.error:
            out['error'] = self.error
        if self.skipped:
            out['skipped'] = self.skipped
        return out


@dataclass
class _Op:
    """One planned write of one member: `kind` create | update | manual, `label` the counter it moves when it succeeds."""
    kind: str
    account_id: str
    payload: Dict[str, Any]
    label: str
    expect_org: str = ''


@dataclass
class _Totals:
    counts: Dict[str, int] = field(default_factory=lambda: {key: 0 for key in COUNT_KEYS})
    widening_sample: List[str] = field(default_factory=list)
    departed_sample: List[str] = field(default_factory=list)
    error_samples: List[str] = field(default_factory=list)
    partial: bool = False
    error: str = ''
    members: int = 0
    structure: Dict[str, Any] = field(default_factory=dict)     # management account, root id, feature set: kept fresh by every listing


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _as_list(value: Any) -> List[str]:
    return [str(v) for v in (value or [])]


def account_alias(name: str, account_id: str) -> str:
    """The label of an imported account: its AWS name made safe, or `Account ...<last4>` when nothing is left. The name
    is written by the account's own administrator, so it is never trusted as it comes."""
    return clean_name(name) or f'Account ...{account_id[-4:]}'


def in_scope(config: Mapping[str, Any], account: OrgAccount, management_account_id: str, root_id: str) -> bool:
    """Include, exclude and management rules of one account."""
    include = _as_list(config.get('include_ou_ids'))
    path = set(account.ou_path)
    included = include == ['*'] or root_id in include or bool(path & set(include))
    excluded = bool(path & set(_as_list(config.get('exclude_ou_ids')))) or \
        account.account_id in set(_as_list(config.get('exclude_account_ids')))
    management = account.account_id == management_account_id
    return included and not excluded and (not management or bool(config.get('include_management_account')))


def rule_values(config: Mapping[str, Any], account: OrgAccount) -> Tuple[List[str], List[str]]:
    """(regions, allowed_groups): from the deepest OU of the account's path whose rule sets the field, else the
    organization default."""
    rules = {str(rule['ou_id']): rule for rule in config.get('rules') or []}
    regions = _as_list(config.get('default_regions'))
    groups = _as_list(config.get('default_allowed_groups'))
    found_regions = found_groups = False
    for ou_id in reversed(account.ou_path):
        rule = rules.get(ou_id)
        if not rule:
            continue
        if not found_regions and 'regions' in rule:
            regions, found_regions = _as_list(rule['regions']), True
        if not found_groups and 'allowed_groups' in rule:
            groups, found_groups = _as_list(rule['allowed_groups']), True
    return regions, groups


class OrgSyncer:
    def __init__(self, organizations: OrganizationRegistry, *, factory: Any = None, audit: Any = None,
                 directory_factory: Optional[Callable[[Mapping[str, Any], Any], OrganizationsDirectory]] = None,
                 verify_member: Optional[Callable[[Any, str], Any]] = None, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 session_factory: Callable[[], Any] = boto3.session.Session, hub_account_id: Optional[str] = None,
                 write_stop_ms: int = WRITE_STOP_MS, verify_stop_ms: int = VERIFY_STOP_MS):
        """`write_stop_ms` and `verify_stop_ms` are the milliseconds that must be left to start another member write or another
        verification page; an inline run inside an API request, which has 25 seconds in all, uses a small margin instead."""
        self._orgs = organizations
        self._write_stop = write_stop_ms
        self._verify_stop = verify_stop_ms
        self._accounts = organizations.accounts
        self._factory = factory
        self._audit_writer = audit
        self._directory_factory = directory_factory
        self._verify_member = verify_member
        self._clock = clock
        self._monotonic = monotonic
        self._session_factory = session_factory
        self._hub_account_id = hub_account_id
        self._max_members = env_int('ORG_MAX_MEMBERS', 2000)
        self._verify_batch = env_int('ORG_VERIFY_BATCH', 200)

    @property
    def organizations(self) -> OrganizationRegistry:
        return self._orgs

    # -- collaborators --------------------------------------------------------------------------------------

    def _table(self):
        return self._accounts.table()

    @property
    def factory(self) -> Any:
        if self._factory is None:
            from accounts.factory import get_client_factory
            self._factory = get_client_factory()
        return self._factory

    def _audit(self, ctx: Any, action: str, outcome: str, **fields: Any) -> None:
        try:
            writer = self._audit_writer
            if writer is None:
                from audit import AuditWriter
                writer = self._audit_writer = AuditWriter()
            writer.record(ctx, action, outcome=outcome, **fields)
        except Exception:  # noqa: BLE001 - the audit writer is fail-open by contract; a bug in it must not fail a sync
            logger.exception('Audit write raised for %s', action)

    def _hub_id(self) -> str:
        if self._hub_account_id is None:
            try:
                self._hub_account_id = self._accounts.hub_account_id
            except Exception:  # noqa: BLE001 - without it the hub's own id cannot be skipped by value
                self._hub_account_id = ''
        return self._hub_account_id

    def _directory(self, item: Mapping[str, Any], ctx: Any) -> OrganizationsDirectory:
        if self._directory_factory is not None:
            return self._directory_factory(item, ctx)
        client = discovery_client(item, registry=self._accounts, sts=self._accounts.sts(), ctx=ctx,
                                  session_factory=self._session_factory)
        return OrganizationsDirectory(client)

    def _verify_one(self, ctx: Any, account_id: str) -> Any:
        if self._verify_member is not None:
            return self._verify_member(ctx, account_id)
        return self._accounts.verify(ctx, account_id, self.factory)

    # -- state writes -----------------------------------------------------------------------------------------

    def _set_state(self, org_id: str, sync_id: str, **attributes: Any) -> bool:
        """Write sync_* attributes of an organization the sync still owns (its sync_id is on the item)."""
        names = {'#id': 'sync_id'}
        values: Dict[str, Any] = {':id': sync_id}
        sets = []
        for position, (name, value) in enumerate(attributes.items()):
            names[f'#a{position}'] = name
            values[f':a{position}'] = value
            sets.append(f'#a{position} = :a{position}')
        try:
            self._table().update_item(
                Key={'pk': REGISTRY_PK, 'sk': f'ORG#{org_id}'}, UpdateExpression='SET ' + ', '.join(sets),
                ConditionExpression='attribute_exists(pk) AND #id = :id', ExpressionAttributeNames=names,
                ExpressionAttributeValues=values)
            return True
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                raise
            return False

    def _beat(self, org_id: str, sync_id: str, phase: str) -> None:
        """Keep the lease alive and say where the sync is. A sync that lost its lease only logs it: its writes are
        conditional on the member, and its final state write is conditional on its own sync id."""
        try:
            if not self._set_state(org_id, sync_id, sync_phase=phase, sync_lease_until=int(self._clock()) + LEASE_SECONDS):
                logger.warning('Sync %s no longer holds the lease of %s', sync_id, org_id)
        except Exception:  # noqa: BLE001 - a missed heartbeat is not a reason to stop
            logger.exception('Could not extend the sync lease')

    def _claim(self, org_id: str, sync_id: str, scheduled: bool) -> Optional[Dict[str, Any]]:
        """One conditional write decides who runs: a sync queued by the API starts only from its own queued state, a
        scheduled one takes the lease. A payload delivered twice therefore starts one sync. Returns the ORG item."""
        now = self._clock()
        if scheduled:
            if not self._orgs.acquire_lease(org_id, sync_id, now=now, status='running'):
                return None
            self._set_state(org_id, sync_id, sync_started_at=_iso(now), sync_phase='lease', sync_error='')
        else:
            try:
                self._table().update_item(
                    Key={'pk': REGISTRY_PK, 'sk': f'ORG#{org_id}'},
                    ConditionExpression='attribute_exists(pk) AND sync_status = :queued AND sync_id = :sid',
                    UpdateExpression='SET sync_status = :running, sync_started_at = :now, sync_phase = :phase, '
                                     'sync_error = :none, sync_lease_until = :until',
                    ExpressionAttributeValues={':queued': 'queued', ':running': 'running', ':sid': sync_id,
                                               ':now': _iso(now), ':phase': 'lease', ':none': '',
                                               ':until': int(now) + LEASE_SECONDS})
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':
                    return None
                raise
        return self._orgs.get_item(org_id)

    def _still_ours(self, org_id: str, sync_id: str) -> bool:
        """Read the ORG item again: the sync stops when it is gone, being removed, or taken over."""
        item = self._orgs.get_item(org_id)
        return bool(item) and not item.get('deleting') and item.get('sync_id') == sync_id

    # -- the run -----------------------------------------------------------------------------------------------

    def run(self, ctx: Any, org_id: str, *, sync_id: str, verify: bool = True, confirm_departures: bool = False,
            confirm_group_widening: bool = False, remaining_ms: Optional[Callable[[], int]] = None,
            scheduled: bool = False, requested_by: str = '') -> SyncResult:
        started = self._monotonic()
        remaining = remaining_ms or (lambda: 10 ** 9)
        item = self._claim(org_id, sync_id, scheduled)
        if item is None:
            return SyncResult(org_id, sync_id, status='skipped', skipped='lease_held')
        totals = _Totals()
        result = SyncResult(org_id, sync_id, counts=totals.counts)
        try:
            self._run_claimed(ctx, item, result, totals, verify=verify, confirm_departures=confirm_departures,
                              confirm_group_widening=confirm_group_widening, remaining=remaining, scheduled=scheduled)
        except Exception:  # noqa: BLE001 - recorded below: a sync never leaves the lease held or the state at "running"
            logger.exception('Organization sync %s failed', sync_id)
            result.status, result.error = 'error', MSG_UNEXPECTED
        finally:
            result.duration_ms = int((self._monotonic() - started) * 1000)
            self._finish(ctx, item, result, totals, requested_by)
        return result

    @staticmethod
    def _fail(result: SyncResult, message: str) -> None:
        result.status, result.error = 'error', message

    def _run_claimed(self, ctx: Any, item: Dict[str, Any], result: SyncResult, totals: _Totals, *, verify: bool,
                     confirm_departures: bool, confirm_group_widening: bool, remaining: Callable[[], int],
                     scheduled: bool) -> None:
        org_id, sync_id = item['org_id'], result.sync_id
        counts = totals.counts
        result.dry_run = not item.get('import_confirmed')

        # 2. Gate
        if org_id not in self._accounts.allowed_organization_ids():
            self._disable_members(org_id, REASON_ORG_NOT_ALLOWED, remaining)
            self._fail(result, MSG_NOT_ALLOWED)
            return
        if item.get('deleting') or not item.get('sync_enabled', True):
            self._fail(result, MSG_SYNC_OFF)
            return

        # 3. Discover: nothing is written to a member unless the whole listing was read
        self._beat(org_id, sync_id, 'discover')
        stored_tree = self._stored_tree(org_id)
        known_names = {n['id']: str(n.get('name') or '') for n in stored_tree['nodes']} if stored_tree['fresh'] else {}
        try:
            directory = self._directory(item, ctx)
            # Discovery ends in time for the rest of the sync: a large organization read at five calls a second would otherwise
            # run until the function is stopped, with the lease held and no word on what happened.
            set_deadline = getattr(directory, 'set_deadline', None)
            if set_deadline is not None:
                set_deadline(self._monotonic() + max(1.0, (remaining() - self._verify_stop) / 1000.0))
            snapshot = directory.snapshot(known_names)
        except OrgDiscoveryError as exc:
            self._fail(result, exc.message)
            return
        except Exception:  # noqa: BLE001 - a safe message only
            logger.exception('Organization listing failed')
            self._fail(result, MSG_UNAVAILABLE)
            return
        if snapshot.org_id != org_id:
            self._fail(result, MSG_WRONG_ORGANIZATION)
            return
        totals.structure = {'management_account_id': snapshot.management_account_id, 'root_id': snapshot.root_id,
                            'feature_set': snapshot.feature_set}
        discovery = str(item.get('discovery_account_id') or '')
        discovery = self._hub_id() if discovery == 'self' else discovery
        if discovery:
            totals.structure['discovery_is_management'] = snapshot.management_account_id == discovery

        # 4-8. Scope, desired state, existing members, classification, cap
        self._beat(org_id, sync_id, 'diff')
        existing = {str(i['account_id']): i for i in self._orgs.account_items()}
        plan = self._classify(item, snapshot, existing, totals, confirm_group_widening)
        counts['listed'] = len(snapshot.accounts)
        counts['ous'] = len(snapshot.ou_names)
        counts['ou_names_pending'] = snapshot.ou_names_pending
        counts['estimated_queries_per_full_scan'] = (
            counts['in_scope'] * max(1, len(_as_list(item.get('default_regions')))) * SCAN_QUERIES_PER_ACCOUNT_REGION)
        totals.members = self._live_members(existing, org_id)

        # 11. The OU tree is written by a dry run too, so the console can offer the OUs before anything is created
        self._write_tree(org_id, snapshot, stored_tree)

        if result.dry_run:        # steps 1 to 8 and 11 only: no member, no departure, no verification
            counts['would_create'] = sum(1 for op in plan if op.kind == 'create')
            totals.partial = bool(counts['capped'])
            return

        # 9. Write
        self._beat(org_id, sync_id, 'write')
        writes_complete = self._write(org_id, sync_id, plan, totals, remaining)
        totals.members += counts['created']

        # 10. Depart: only after a complete listing and complete writes
        if writes_complete:
            self._beat(org_id, sync_id, 'depart')
            writes_complete = self._depart(org_id, snapshot, existing, totals, confirm_departures, remaining)
        if not writes_complete:
            totals.partial = True
            totals.error = totals.error or MSG_OUT_OF_TIME

        # 12. Verify the roles of the pending members
        if verify and remaining() >= self._verify_stop:
            self._beat(org_id, sync_id, 'verify')
            self._verify_members(ctx, org_id, sync_id, totals, remaining, manual=not scheduled)
        counts['pending_remaining'] = len(self._pending_candidates(org_id))
        self._accounts.invalidate_listing(all_views=True)

    # -- classification --------------------------------------------------------------------------------------------

    def _classify(self, item: Mapping[str, Any], snapshot: OrgSnapshot, existing: Mapping[str, Dict[str, Any]],
                  totals: _Totals, confirm_group_widening: bool) -> List[_Op]:
        org_id = item['org_id']
        counts = totals.counts
        param = str(item.get('external_id_param') or '')
        hub_id = self._hub_id()
        now = _iso(self._clock())
        members = self._live_members(existing, org_id)
        changes_ops: List[_Op] = []
        creates: List[_Op] = []
        returning = 0
        for account in sorted(snapshot.accounts, key=lambda a: a.account_id):
            if hub_id and account.account_id == hub_id:
                counts['hub_skipped'] += 1
                continue
            scoped = in_scope(item, account, snapshot.management_account_id, snapshot.root_id)
            counts['in_scope'] += 1 if scoped else 0
            current = existing.get(account.account_id)
            stored_org = str((current or {}).get('org_id') or '')
            adopt = bool(current) and stored_org not in ('', org_id) and current.get('org_state') == ORG_STATE_LEFT
            if current is not None and stored_org not in ('', org_id) and not adopt:
                counts['conflicts'] += 1                  # a live member of another organization: not ours to touch
                continue
            if current is not None and current.get('source') != SOURCE_ORG:
                counts['skipped_manual'] += 1             # registered by hand: only the organization attributes follow
                attrs = {'org_id': org_id, 'ou_id': account.parent_id, 'ou_path': list(account.ou_path),
                         'org_name': account_alias(account.name, account.account_id), 'org_state': account.state}
                attrs = {k: v for k, v in attrs.items() if self._differs(current.get(k), v)}
                if attrs:
                    changes_ops.append(_Op('manual', account.account_id, attrs, 'skipped_manual_written', stored_org))
                continue
            if current is None:
                if not scoped:
                    continue
                if account.state != ORG_STATE_ACTIVE:
                    counts['non_active'] += 1
                    continue
                creates.append(_Op('create', account.account_id, self._new_item(item, account, param, now), 'created'))
                continue
            member_ops = self._classify_member(item, account, current, scoped, totals, confirm_group_widening,
                                               expect_org=stored_org)
            if current.get('org_state') == ORG_STATE_LEFT and any(op.label == 'restored' for op in member_ops):
                returning += 1                      # a departed member that is listed again takes a place again
            changes_ops.extend(member_ops)
        room = max(0, self._max_members - members - returning)
        creates.sort(key=lambda op: op.account_id)
        counts['capped'] = max(0, len(creates) - room)
        # Changes to existing members first (a disable is worth more than a new member when the time runs out).
        order = {'disabled_state': 0, 'excluded': 0, 'restored': 1, 'updated': 2}
        changes_ops.sort(key=lambda op: (order.get(op.label, 3), op.account_id))
        return changes_ops + creates[:room]

    @staticmethod
    def _live_members(existing: Mapping[str, Dict[str, Any]], org_id: str) -> int:
        """The members of the organization that count against ORG_MAX_MEMBERS: a member that left stays in the table as a
        tombstone for ever (a sync never deletes an item), and counting it would end every import of an organization with
        some churn long before it has that many accounts."""
        return sum(1 for e in existing.values() if e.get('source') == SOURCE_ORG and e.get('org_id') == org_id
                   and e.get('org_state') != ORG_STATE_LEFT)

    @staticmethod
    def _differs(stored: Any, wanted: Any) -> bool:
        if isinstance(wanted, (list, tuple)):
            return [str(v) for v in stored or []] != [str(v) for v in wanted]
        return (stored if stored is not None else '') != wanted

    def _new_item(self, item: Mapping[str, Any], account: OrgAccount, param: str, now: str) -> Dict[str, Any]:
        regions, groups = rule_values(item, account)
        alias = account_alias(account.name, account.account_id)
        return {
            'pk': REGISTRY_PK, 'sk': f'ACCOUNT#{account.account_id}', 'account_id': account.account_id, 'alias': alias,
            'role_arn': f'arn:aws:iam::{account.account_id}:role/{self._accounts.spoke_role_name}',
            'external_id_param': param, 'regions': regions, 'allowed_groups': groups, 'status': STATUS_PENDING_ROLE,
            'tags': {}, 'created_at': now, 'created_by': ORG_SYNC_SUB, 'last_verified_at': '', 'last_error': '',
            'schema_version': SCHEMA_VERSION, 'source': SOURCE_ORG, 'org_id': item['org_id'], 'ou_id': account.parent_id,
            'ou_path': list(account.ou_path), 'org_name': alias, 'org_state': ORG_STATE_ACTIVE, 'last_seen_at': now,
        }

    def _classify_member(self, item: Mapping[str, Any], account: OrgAccount, current: Dict[str, Any], scoped: bool,
                         totals: _Totals, confirm_group_widening: bool, *, expect_org: str) -> List[_Op]:
        counts = totals.counts
        status = str(current.get('status') or STATUS_ACTIVE)
        reason = str(current.get('disabled_reason') or '')
        account_id = account.account_id
        if not scoped:
            if status != STATUS_DISABLED:
                return [_Op('update', account_id, {'status': STATUS_DISABLED, 'disabled_reason': REASON_ORG_EXCLUDED},
                            'excluded', expect_org)]
            counts['unchanged'] += 1
            return []
        if account.state != ORG_STATE_ACTIVE:
            changes: Dict[str, Any] = {}
            if status != STATUS_DISABLED:
                changes.update({'status': STATUS_DISABLED, 'disabled_reason': REASON_ORG_STATE})
            if current.get('org_state') != account.state:
                changes['org_state'] = account.state
            if not changes:
                counts['unchanged'] += 1
                return []
            return [_Op('update', account_id, changes, 'disabled_state' if 'status' in changes else 'updated', expect_org)]
        alias = account_alias(account.name, account_id)
        regions, groups = rule_values(item, account)
        wanted = {
            'org_id': item['org_id'], 'alias': alias, 'org_name': alias,
            'role_arn': f'arn:aws:iam::{account_id}:role/{self._accounts.spoke_role_name}',
            'external_id_param': str(item.get('external_id_param') or ''), 'regions': regions, 'ou_id': account.parent_id,
            'ou_path': list(account.ou_path), 'org_state': ORG_STATE_ACTIVE,
        }
        changes = {k: v for k, v in wanted.items() if self._differs(current.get(k), v)}
        stored_groups = set(_as_list(current.get('allowed_groups')))
        if set(groups) != stored_groups:
            if set(groups) <= stored_groups or confirm_group_widening:       # a narrowing is always applied
                changes['allowed_groups'] = groups
            else:                                                          # a widening waits for an approver
                counts['groups_widening_held'] += 1
                if len(totals.widening_sample) < SAMPLE_LIMIT:
                    totals.widening_sample.append(account_id)
        label = 'updated'
        if status == STATUS_DISABLED and reason in SYNC_OWNED_REASONS:        # the condition that disabled it is gone
            changes['status'] = STATUS_ACTIVE if current.get('last_verified_at') else STATUS_PENDING_ROLE
            changes['disabled_reason'] = ''
            label = 'restored'
        if not changes:
            counts['unchanged'] += 1
            return []
        if 'left_at' in current:
            changes['left_at'] = None
        return [_Op('update', account_id, changes, label, expect_org)]

    # -- writes ----------------------------------------------------------------------------------------------------

    def _write(self, org_id: str, sync_id: str, plan: List[_Op], totals: _Totals, remaining: Callable[[], int]) -> bool:
        """Apply the plan one item at a time. Returns False when it stopped early (time, or the organization went away)."""
        counts = totals.counts
        table = self._table()
        for number, op in enumerate(plan):
            if remaining() < self._write_stop:
                return False
            if number % HEARTBEAT_EVERY_WRITES == 0:         # before the first write and then before every batch of fifty
                if not self._still_ours(org_id, sync_id):
                    totals.error = MSG_STOPPED
                    return False
                self._beat(org_id, sync_id, 'write')
            try:
                if op.kind == 'create':
                    table.put_item(Item=op.payload, ConditionExpression='attribute_not_exists(pk)')
                else:
                    self._update_member(op.account_id, org_id, op.payload, manual=op.kind == 'manual', expect_org=op.expect_org)
                    if op.payload.get('status') == STATUS_DISABLED:
                        self._accounts.notify_removed(op.account_id)       # cached credentials of a disabled member go
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                    raise
                if op.kind == 'create':
                    counts['raced'] += 1                       # another writer created it first
                elif op.kind == 'update':
                    counts['skipped_manual'] += 1              # it was converted or removed meanwhile: not ours any more
                continue
            if op.kind != 'manual':
                counts[op.label] += 1
        return True

    def _update_member(self, account_id: str, org_id: str, changes: Mapping[str, Any], *, manual: bool,
                       expect_org: str = '', seen: bool = True) -> None:
        names: Dict[str, str] = {'#src': 'source'}
        values: Dict[str, Any] = {}
        sets, removes = [], []
        for position, (name, value) in enumerate(changes.items()):
            names[f'#a{position}'] = name
            if value is None:
                removes.append(f'#a{position}')
            else:
                values[f':a{position}'] = value
                sets.append(f'#a{position} = :a{position}')
        if seen:
            sets.append('last_seen_at = :seen')
            values[':seen'] = _iso(self._clock())
        expression = 'SET ' + ', '.join(sets) + (' REMOVE ' + ', '.join(removes) if removes else '')
        if manual:
            condition = 'attribute_exists(pk) AND attribute_not_exists(#src)'
        else:
            condition = 'attribute_exists(pk) AND #src = :o'
            values[':o'] = SOURCE_ORG
        if expect_org:
            condition += ' AND org_id = :expected'
            values[':expected'] = expect_org
        else:
            condition += ' AND (attribute_not_exists(org_id) OR org_id = :expected)'
            values[':expected'] = org_id
        self._table().update_item(Key={'pk': REGISTRY_PK, 'sk': f'ACCOUNT#{account_id}'}, UpdateExpression=expression,
                                  ConditionExpression=condition, ExpressionAttributeNames=names,
                                  ExpressionAttributeValues=values)

    def _disable_members(self, org_id: str, reason: str, remaining: Callable[[], int]) -> int:
        """Persist the read-time rule: every live member of this organization becomes disabled with `reason`."""
        count = 0
        for current in list(self._orgs.account_items(org_id=org_id)):
            if current.get('source') != SOURCE_ORG or current.get('status') == STATUS_DISABLED:
                continue
            if remaining() < self._write_stop:
                break
            try:
                self._update_member(str(current['account_id']), org_id, {'status': STATUS_DISABLED, 'disabled_reason': reason},
                                    manual=False, expect_org=org_id, seen=False)
                self._accounts.notify_removed(str(current['account_id']))
                count += 1
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                    raise
        self._accounts.invalidate_listing(all_views=True)
        return count

    def _depart(self, org_id: str, snapshot: OrgSnapshot, existing: Mapping[str, Dict[str, Any]], totals: _Totals,
                confirm_departures: bool, remaining: Callable[[], int]) -> bool:
        listed = {a.account_id for a in snapshot.accounts}
        live = [e for e in existing.values()
                if e.get('source') == SOURCE_ORG and e.get('org_id') == org_id and e.get('org_state') != ORG_STATE_LEFT]
        missing = sorted(str(e['account_id']) for e in live if str(e['account_id']) not in listed)
        if not missing:
            return True
        present = len(live) - len(missing)
        if len(live) >= DEPARTURE_GUARD_MIN_LIVE and present < DEPARTURE_GUARD_RATIO * len(live) and not confirm_departures:
            totals.error = MSG_DEPARTURES_HELD
            totals.counts['departures_held'] = len(missing)      # the console reads this count, not the text of the message
            return False
        now = _iso(self._clock())
        for account_id in missing:
            if remaining() < self._write_stop:
                return False
            try:
                self._update_member(account_id, org_id,
                                    {'status': STATUS_DISABLED, 'disabled_reason': REASON_ORG_LEFT,
                                     'org_state': ORG_STATE_LEFT, 'left_at': now}, manual=False, expect_org=org_id,
                                    seen=False)
                self._accounts.notify_removed(account_id)
            except ClientError as exc:
                if exc.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
                    raise
                continue
            totals.counts['departed'] += 1
            if len(totals.departed_sample) < SAMPLE_LIMIT:
                totals.departed_sample.append(account_id)
        return True

    # -- the OU tree -------------------------------------------------------------------------------------------------

    def _stored_tree(self, org_id: str) -> Dict[str, Any]:
        stored = self._table().get_item(Key={'pk': REGISTRY_PK, 'sk': f'ORGOU#{org_id}'}, ConsistentRead=True).get('Item') or {}
        nodes = decode_ou_tree(stored.get('tree', b'')) if stored else []
        fresh = False
        updated = str(stored.get('updated_at') or '')
        if updated:
            try:
                written = datetime.strptime(updated, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()
                fresh = self._clock() - written < OU_TREE_REFRESH_SECONDS
            except ValueError:
                fresh = False
        return {'nodes': nodes, 'fresh': fresh, 'exists': bool(stored)}

    def _write_tree(self, org_id: str, snapshot: OrgSnapshot, stored: Mapping[str, Any]) -> None:
        old_names = {n['id']: str(n.get('name') or '') for n in stored['nodes']}
        nodes = []
        for ou_id in sorted(snapshot.ou_names):
            name = snapshot.ou_names[ou_id]
            if name == ou_id and old_names.get(ou_id):
                name = old_names[ou_id]                   # a name that could not be refreshed this time keeps its last value
            parent = snapshot.ou_parents.get(ou_id, snapshot.root_id)
            depth, cursor = 1, parent
            while cursor in snapshot.ou_parents and depth < 10:
                depth, cursor = depth + 1, snapshot.ou_parents[cursor]
            nodes.append({'id': ou_id, 'name': name, 'parent': parent, 'depth': depth})
        old = sorted((n['id'], str(n.get('name') or ''), str(n.get('parent') or ''), int(n.get('depth') or 0))
                     for n in stored['nodes'])
        new = sorted((n['id'], clean_name(n['name']), n['parent'], n['depth']) for n in nodes)
        if stored['exists'] and old == new and stored['fresh']:
            return
        blob, _ = encode_ou_tree(nodes)
        self._table().put_item(Item={'pk': REGISTRY_PK, 'sk': f'ORGOU#{org_id}', 'org_id': org_id,
                                     'updated_at': _iso(self._clock()), 'count': len(nodes), 'tree': blob})

    # -- verification of the discovered roles -----------------------------------------------------------------------

    def _pending_candidates(self, org_id: str) -> List[Dict[str, Any]]:
        return [i for i in self._orgs.account_items(org_id=org_id)
                if i.get('source') == SOURCE_ORG and i.get('status') == STATUS_PENDING_ROLE]

    def _verify_members(self, ctx: Any, org_id: str, sync_id: str, totals: _Totals, remaining: Callable[[], int],
                        *, manual: bool) -> None:
        """Verify the pending_role members, page after page, until none is left or the time runs short. The loop is bounded
        by time and not by count: a count cap would leave a large organization pending for days. A manual sync ignores the
        back-off of members that failed before."""
        counts = totals.counts
        now = self._clock()
        due = []
        for candidate in self._pending_candidates(org_id):
            if not manual and float(candidate.get('next_verify_after') or 0) > now:
                counts['verify_skipped_backoff'] += 1
                continue
            due.append(candidate)
        due.sort(key=lambda c: (bool(c.get('last_verified_at')), float(c.get('next_verify_after') or 0), str(c['account_id'])))
        failed_sample: List[str] = []
        checked = position = 0
        while position < len(due) and remaining() >= self._verify_stop:
            ids = [str(c['account_id']) for c in due[position:position + self._verify_batch]]
            position += len(ids)
            with ThreadPoolExecutor(max_workers=VERIFY_WORKERS) as pool:
                futures = [pool.submit(contextvars.copy_context().run, self._verify_one, ctx, i) for i in ids]
                for account_id, future in zip(ids, futures):
                    checked += 1
                    try:
                        ok = bool(getattr(future.result(), 'ok', False))
                    except Exception:  # noqa: BLE001 - one member's failure must not stop the others
                        ok = False
                    if ok:
                        counts['verified_ok'] += 1
                    else:
                        counts['verified_failed'] += 1
                        if len(failed_sample) < SAMPLE_LIMIT:
                            failed_sample.append(account_id)
            self._beat(org_id, sync_id, 'verify')
        self._audit(ctx, events.ORGANIZATIONS_VERIFIED, events.SUCCESS if not counts['verified_failed'] else events.ERROR,
                    resource={'org_id': org_id},
                    details={'ok': counts['verified_failed'] == 0, 'checked': checked,
                             'failed': counts['verified_failed'], 'failed_sample': failed_sample})

    # -- the end ---------------------------------------------------------------------------------------------------

    def _finish(self, ctx: Any, item: Mapping[str, Any], result: SyncResult, totals: _Totals, requested_by: str) -> None:
        org_id = item['org_id']
        counts = totals.counts
        if result.status != 'error':
            if totals.partial or counts['capped'] or totals.error:
                result.status = 'partial'
            result.error = result.error or totals.error
        now = self._clock()
        attributes: Dict[str, Any] = {
            'sync_status': result.status, 'sync_phase': 'done', 'sync_finished_at': _iso(now),
            'sync_error': result.error[:300], 'sync_lease_until': 0, 'sync_dry_run': result.dry_run,
            'sync_counts': {k: int(v) for k, v in counts.items()},
        }
        if result.dry_run:
            attributes['sync_counts']['dry_run'] = 1
            counts['dry_run'] = 1
        if result.status == 'ok' and not result.dry_run:
            attributes['last_ok_sync_at'] = _iso(now)
        attributes.update(totals.structure)
        try:
            self._set_state(org_id, result.sync_id, **attributes)
        except Exception:  # noqa: BLE001 - the audit record below still tells what happened
            logger.exception('Could not record the end of the sync')
        dims = {'OrgId': org_id}
        emit_metric('OrgSyncDurationMs', result.duration_ms, 'Milliseconds', dims)
        if result.status in ('error', 'partial'):
            emit_metric('OrgSyncFailed', 1, 'Count', dims)
            # OrgSyncFailedAlarm reads the series WITHOUT a dimension, and an EMF line that names dimensions publishes only the
            # dimensioned series (observability.metrics.emit_metric), so the alarm needs a line of its own.
            emit_metric('OrgSyncFailed', 1, 'Count')
        if result.status != 'error' and not result.dry_run:
            emit_metric('OrgMembers', totals.members, 'Count', dims)
            emit_metric('OrgPendingRole', counts['pending_remaining'], 'Count', dims)
            emit_metric('OrgDeparted', counts['departed'], 'Count', dims)
        details = {**counts, 'status': result.status, 'sync_id': result.sync_id, 'dry_run': result.dry_run,
                   'duration_ms': result.duration_ms, 'requested_by': requested_by,
                   'departed_sample': totals.departed_sample, 'error_samples': totals.error_samples,
                   'widening_held_sample': totals.widening_sample}
        self._audit(ctx, events.ORGANIZATIONS_SYNCED, events.SUCCESS if result.status == 'ok' else events.ERROR,
                    resource={'org_id': org_id}, details=details, error=result.error or None)


# -- the Lambda entry point --------------------------------------------------------------------------------------------

def system_context(event: Mapping[str, Any], lambda_context: Any) -> RequestContext:
    """Synthetic request context of the sync: an approver-level system actor, like the fleet scan."""
    candidate = event.get('correlation_id')
    correlation_id = candidate if isinstance(candidate, str) and _CORRELATION_RE.match(candidate) else str(uuid.uuid4())
    actor = Actor(sub=ORG_SYNC_SUB, username='org-sync', email='',
                  groups=(os.environ.get('INCREASE_APPROVER_GROUP', 'quota-approvers'),), source_ip='', user_agent_hash='')
    return RequestContext(
        correlation_id=correlation_id, request_id=str(getattr(lambda_context, 'aws_request_id', '') or ''),
        actor=actor, method='SYNC', path='/organizations/sync', session_id=str(uuid.uuid4()), started_at=time.time(),
        account_id='', region=os.environ.get('AWS_REGION', ''))


def remaining_ms_fn(lambda_context: Any, inline_budget_ms: Optional[int] = None) -> Callable[[], int]:
    """Milliseconds left: the Lambda's own clock, and for an inline run also the budget of the API request."""
    clock = getattr(lambda_context, 'get_remaining_time_in_millis', None)
    started = time.monotonic()

    def remaining() -> int:
        left = clock() if clock else 10 ** 9
        if inline_budget_ms is not None:
            left = min(left, inline_budget_ms - int((time.monotonic() - started) * 1000))
        return int(left)
    return remaining


def build_syncer() -> OrgSyncer:
    from accounts.organizations import get_organization_registry
    return OrgSyncer(get_organization_registry())


def _flag(event: Mapping[str, Any], name: str, default: bool) -> bool:
    value = event.get(name, default)
    return value if isinstance(value, bool) else default


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Entry point of the OrgSync function. Returns a summary; never raises for a well-formed event.

    {"source": "multi-account-quota-agent.api", "action": "sync", "org_id", "sync_id", "correlation_id", "requested_by", "verify",
     "confirm_departures", "confirm_group_widening"} syncs one organization that the API queued;
    {"source": "multi-account-quota-agent.schedule", "action": "sync_all"} syncs every organization that has sync enabled, one after the other.
    """
    event = event or {}
    action = event.get('action')
    ctx = system_context(event, context)
    syncer = build_syncer()
    token = set_current_context(ctx)
    try:
        if action == 'sync':
            org_id, sync_id = event.get('org_id'), event.get('sync_id')
            if not (isinstance(org_id, str) and isinstance(sync_id, str) and ORG_ID_RE.match(org_id)
                    and _SYNC_ID_RE.match(sync_id)):
                return {'skipped': 'invalid_event', 'synced': 0}
            result = syncer.run(
                ctx, org_id, sync_id=sync_id, verify=_flag(event, 'verify', True),
                confirm_departures=_flag(event, 'confirm_departures', False),
                confirm_group_widening=_flag(event, 'confirm_group_widening', False),
                remaining_ms=remaining_ms_fn(context), scheduled=False, requested_by=str(event.get('requested_by') or ''))
            return {**result.as_dict(), 'synced': 1 if result.status in ('ok', 'partial') else 0}
        if action == 'sync_all':
            return sync_all(syncer, ctx, remaining_ms_fn(context))
        return {'skipped': 'unknown_action', 'synced': 0}
    finally:
        reset_current_context(token)


def sync_all(syncer: OrgSyncer, ctx: RequestContext, remaining: Callable[[], int]) -> Dict[str, Any]:
    """Every organization with sync enabled, one after the other inside the time of the invocation."""
    results: List[Dict[str, Any]] = []
    not_reached: List[str] = []
    for item in sorted(syncer.organizations.list_items(), key=lambda i: i['org_id']):
        if not item.get('sync_enabled', True):
            continue
        if remaining() < WRITE_STOP_MS + VERIFY_STOP_MS:
            not_reached.append(item['org_id'])
            continue
        outcome = syncer.run(ctx, item['org_id'], sync_id=str(uuid.uuid4()), verify=True, remaining_ms=remaining,
                             scheduled=True, requested_by='schedule')
        results.append({'org_id': outcome.org_id, 'status': outcome.status, 'skipped': outcome.skipped})
    return {'synced': sum(1 for r in results if r['status'] in ('ok', 'partial')), 'results': results,
            'not_reached': not_reached}
