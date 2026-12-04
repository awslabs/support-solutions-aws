# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Per-user daily usage caps, enforced in DynamoDB.

Item: pk = USAGE#<actor_sub>, sk = DAY#<yyyymmdd> (UTC) in STATE_TABLE. The request
counter is incremented with a conditional update, so concurrent requests can never
exceed the cap. Token counts are added after the model call. The caps protect
spend, so members of the approver group are not exempt.
"""

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

import boto3
from botocore.exceptions import ClientError

from settings import env_int

_ITEM_TTL_SECONDS = 3 * 86400
_CONDITION_FAILED = 'ConditionalCheckFailedException'


class LimitExceeded(Exception):
    def __init__(self, limit: int, used: int, resets_at: str, kind: str = 'requests'):
        super().__init__(f'daily {kind} limit of {limit} reached')
        self.limit = limit
        self.used = used
        self.resets_at = resets_at
        self.kind = kind


class UsageLimiter:
    def __init__(self, table_name: Optional[str] = None, ddb_resource: Any = None,
                 clock: Callable[[], float] = time.time):
        name = table_name or os.environ.get('STATE_TABLE', '')
        if not name:
            raise ValueError('STATE_TABLE is not configured')
        self._table = (ddb_resource or boto3.resource('dynamodb')).Table(name)
        self._clock = clock
        self._max_requests = env_int('USER_DAILY_MAX_REQUESTS', 300)
        self._max_tokens = env_int('USER_DAILY_MAX_TOKENS', 1500000)

    def start_request(self, actor_sub: str) -> None:
        """Count one request against today's cap; raise LimitExceeded when a cap is already reached."""
        now = self._now()
        try:
            self._table.update_item(
                Key=self._key(actor_sub, now),
                UpdateExpression='ADD #requests :one SET #ttl = :ttl',
                ConditionExpression=('(attribute_not_exists(#requests) OR #requests < :max_requests) '
                                     'AND (attribute_not_exists(#total) OR #total < :max_tokens)'),
                ExpressionAttributeNames={'#requests': 'requests', '#total': 'total_tokens', '#ttl': 'ttl'},
                ExpressionAttributeValues={
                    ':one': 1, ':max_requests': self._max_requests, ':max_tokens': self._max_tokens,
                    ':ttl': int(now.timestamp()) + _ITEM_TTL_SECONDS,
                },
            )
        except ClientError as exc:
            if exc.response['Error']['Code'] != _CONDITION_FAILED:
                raise
            raise self._exceeded(actor_sub, now) from exc

    def record_tokens(self, actor_sub: str, input_tokens: int, output_tokens: int) -> None:
        now = self._now()
        self._table.update_item(
            Key=self._key(actor_sub, now),
            UpdateExpression='ADD #in :i, #out :o, #total :t SET #ttl = :ttl',
            ExpressionAttributeNames={
                '#in': 'input_tokens', '#out': 'output_tokens', '#total': 'total_tokens', '#ttl': 'ttl',
            },
            ExpressionAttributeValues={
                ':i': int(input_tokens), ':o': int(output_tokens), ':t': int(input_tokens) + int(output_tokens),
                ':ttl': int(now.timestamp()) + _ITEM_TTL_SECONDS,
            },
        )

    def _exceeded(self, actor_sub: str, now: datetime) -> LimitExceeded:
        item = self._table.get_item(Key=self._key(actor_sub, now), ConsistentRead=True).get('Item', {})
        used_requests = int(item.get('requests', 0))
        resets_at = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        if used_requests >= self._max_requests:
            return LimitExceeded(self._max_requests, used_requests, resets_at, 'requests')
        return LimitExceeded(self._max_tokens, int(item.get('total_tokens', 0)), resets_at, 'tokens')

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc)

    @staticmethod
    def _key(actor_sub: str, now: datetime) -> Dict[str, str]:
        if not actor_sub:
            raise ValueError('actor_sub is required')
        return {'pk': f'USAGE#{actor_sub}', 'sk': f'DAY#{now:%Y%m%d}'}
