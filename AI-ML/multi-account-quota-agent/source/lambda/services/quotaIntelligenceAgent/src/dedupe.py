# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Cooldown and daily budget for proactive (event or scan driven) analyses.

Without this, every WARN/ERROR event would start a model run, so a noisy quota
costs one invocation per event. Two guards bound the spend:

* a per-quota cooldown (default 24 h) that is lifted early when severity escalates
  from WARN to ERROR, and
* a daily cap on analyses (default 50). Event-driven analyses and the scheduled fleet scan keep separate
  counters (`scope`), so a burst of events cannot starve the scan and the reverse.

Both live in STATE_TABLE: pk = ANALYSIS#<account>#<region>#<service>#<quota_code>,
sk = COOLDOWN, and pk = ANALYSIS#DAY#<yyyymmdd>, sk = BUDGET (BUDGET#<scope> for a named scope).
"""

import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from settings import env_int

SEVERITY_RANK = {'WARN': 1, 'ERROR': 2}
_BUDGET_TTL_SECONDS = 3 * 86400
_CONDITION_FAILED = 'ConditionalCheckFailedException'

ADMITTED = 'admitted'
SKIPPED_COOLDOWN = 'cooldown'
SKIPPED_DAILY_CAP = 'daily_cap'
BATCH_GET_KEYS = 100
UNPROCESSED_RETRIES = 3

FindingKey = Tuple[str, str, str, str]                    # account id, Region, service code, quota code
Finding = Tuple[str, str, str, str, str]                  # the same and the severity


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class CooldownState:
    """What the cooldown row of one finding says, without changing it."""
    held: bool              # admit() would answer 'cooldown' for the severity that was asked about
    last_admitted: int      # epoch seconds of the last admission the row records; 0 when there is no row


def _cooldown_key(account_id: str, region: str, service_code: str, quota_code: str) -> dict:
    return {'pk': f'ANALYSIS#{account_id}#{region}#{service_code}#{quota_code}', 'sk': 'COOLDOWN'}


class ProactiveDeduper:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time, scope: str = ''):
        name = table_name or os.environ.get('STATE_TABLE', '')
        if not name:
            raise ValueError('STATE_TABLE is not configured')
        self._name = name
        self._ddb = ddb_resource or boto3.resource('dynamodb')
        self._table = self._ddb.Table(name)
        self._clock = clock
        self._budget_sk = f'BUDGET#{scope}' if scope else 'BUDGET'
        self._cooldown_seconds = env_int('PROACTIVE_COOLDOWN_SECONDS', 86400)
        self._daily_max = env_int('PROACTIVE_DAILY_MAX', 50)

    def admit(self, account_id: str, region: str, service_code: str, quota_code: str, severity: str) -> Admission:
        """Decide whether this finding may start a model analysis, and reserve the slot if so."""
        rank = SEVERITY_RANK.get(severity.upper())
        if rank is None:
            raise ValueError(f'severity must be one of {sorted(SEVERITY_RANK)}, got {severity!r}')
        key = _cooldown_key(account_id, region, service_code, quota_code)
        now = int(self._clock())
        if not self._claim_cooldown(key, rank, now):
            return Admission(False, SKIPPED_COOLDOWN)
        if not self._claim_daily_slot(now):
            # Give the quota its cooldown back so a later event can still be analyzed.
            self._table.delete_item(Key=key)
            return Admission(False, SKIPPED_DAILY_CAP)
        return Admission(True, ADMITTED)

    def is_held(self, account_id: str, region: str, service_code: str, quota_code: str, severity: str) -> bool:
        """Would admit() answer 'cooldown' for this finding now? A read-only look at its cooldown row: it reserves nothing."""
        states = self.cooldown_states([(account_id, region, service_code, quota_code, severity)])
        return next(iter(states.values())).held

    def cooldown_states(self, findings: Iterable[Finding]) -> Dict[FindingKey, CooldownState]:
        """The cooldown state of many findings, read in batches of 100 (BatchGetItem, no write of any kind).

        A finding is held while its row exists, has not expired (compared with the clock: DynamoDB deletes an expired row
        some time later) and was written for the same or a higher severity, which is the condition under which admit()
        refuses it. `last_admitted` is when the row says the finding was last announced, also after the cooldown ended and
        until DynamoDB removes the row, so that a caller can announce the one waiting longest first."""
        wanted: Dict[FindingKey, int] = {}
        for account_id, region, service_code, quota_code, severity in findings:
            rank = SEVERITY_RANK.get(severity.upper())
            if rank is None:
                raise ValueError(f'severity must be one of {sorted(SEVERITY_RANK)}, got {severity!r}')
            wanted.setdefault((account_id, region, service_code, quota_code), rank)
        now = int(self._clock())
        stored: Dict[str, Any] = {}
        keys = list(wanted)
        for start in range(0, len(keys), BATCH_GET_KEYS):
            request = [_cooldown_key(*key) for key in keys[start:start + BATCH_GET_KEYS]]
            for _attempt in range(UNPROCESSED_RETRIES + 1):
                response = self._ddb.batch_get_item(RequestItems={self._name: {'Keys': request}})
                for item in response.get('Responses', {}).get(self._name, []):
                    stored[item['pk']] = item
                request = response.get('UnprocessedKeys', {}).get(self._name, {}).get('Keys', [])
                if not request:
                    break
        states: Dict[FindingKey, CooldownState] = {}
        for key, rank in wanted.items():
            item = stored.get(_cooldown_key(*key)['pk'])
            if item is None:
                states[key] = CooldownState(held=False, last_admitted=0)
                continue
            expires = int(item.get('ttl', 0))
            held = expires >= now and int(item.get('severity_rank', 0)) >= rank
            states[key] = CooldownState(held=held, last_admitted=max(0, expires - self._cooldown_seconds))
        return states

    def daily_slots_left(self) -> int:
        """How many more findings this scope may admit today: a read-only look at the day's counter (0 when it is used up).

        A caller that is about to offer many findings can stop offering when it is 0. Every offer made after the cap is
        reached writes a cooldown row and deletes it again, and the delete takes the memory of when the finding was last
        announced with it."""
        day = datetime.fromtimestamp(int(self._clock()), tz=timezone.utc)
        item = self._table.get_item(Key={'pk': f'ANALYSIS#DAY#{day:%Y%m%d}', 'sk': self._budget_sk}, ConsistentRead=True).get('Item')
        return max(0, self._daily_max - int((item or {}).get('count', 0)))

    def release(self, account_id: str, region: str, service_code: str, quota_code: str) -> None:
        """Undo an admission whose notification was never delivered, so the next scan reports the finding again.

        Frees the cooldown row and gives back the daily slot (never below zero). Raises on a DynamoDB failure.
        """
        self._table.delete_item(Key=_cooldown_key(account_id, region, service_code, quota_code))
        now = int(self._clock())
        day = datetime.fromtimestamp(now, tz=timezone.utc)
        try:
            self._table.update_item(
                Key={'pk': f'ANALYSIS#DAY#{day:%Y%m%d}', 'sk': self._budget_sk},
                UpdateExpression='ADD #count :minus_one',
                ConditionExpression='attribute_exists(#count) AND #count > :zero',
                ExpressionAttributeNames={'#count': 'count'},
                ExpressionAttributeValues={':minus_one': -1, ':zero': 0},
            )
        except ClientError as exc:
            if exc.response['Error']['Code'] != _CONDITION_FAILED:
                raise

    def _claim_cooldown(self, key: dict, rank: int, now: int) -> bool:
        try:
            self._table.put_item(
                Item={**key, 'severity_rank': rank, 'ttl': now + self._cooldown_seconds},
                ConditionExpression='attribute_not_exists(pk) OR #ttl < :now OR severity_rank < :rank',
                ExpressionAttributeNames={'#ttl': 'ttl'},
                ExpressionAttributeValues={':now': now, ':rank': rank},
            )
            return True
        except ClientError as exc:
            if exc.response['Error']['Code'] != _CONDITION_FAILED:
                raise
            return False

    def _claim_daily_slot(self, now: int) -> bool:
        day = datetime.fromtimestamp(now, tz=timezone.utc)
        try:
            self._table.update_item(
                Key={'pk': f'ANALYSIS#DAY#{day:%Y%m%d}', 'sk': self._budget_sk},
                UpdateExpression='ADD #count :one SET #ttl = :ttl',
                ConditionExpression='attribute_not_exists(#count) OR #count < :max',
                ExpressionAttributeNames={'#count': 'count', '#ttl': 'ttl'},
                ExpressionAttributeValues={':one': 1, ':max': self._daily_max, ':ttl': now + _BUDGET_TTL_SECONDS},
            )
            return True
        except ClientError as exc:
            if exc.response['Error']['Code'] != _CONDITION_FAILED:
                raise
            return False
