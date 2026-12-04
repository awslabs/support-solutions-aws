# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Daily cap on the fleet scan's summarizing model calls, kept in STATE_TABLE.

Item: pk = FLEETSCAN#DAY#<yyyymmdd>, sk = MODEL, attribute `count`, expiring after three days.
The conditional ADD makes the cap exact when scans overlap.
"""

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, List

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

DEFAULT_MAX_PER_DAY = 4
_TTL_SECONDS = 3 * 86400
_CONDITION_FAILED = 'ConditionalCheckFailedException'


def max_per_day() -> int:
    raw = os.environ.get('FLEET_SCAN_MODEL_MAX_PER_DAY', '')
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_PER_DAY
    return value if value >= 0 else DEFAULT_MAX_PER_DAY


class ModelBudget:
    def __init__(self, dynamodb: Any, table_name: str, daily_max: int,
                 clock: Callable[[], float] = time.time):
        self._dynamodb = dynamodb
        self._table_name = table_name
        self._daily_max = daily_max
        self._clock = clock
        self._reserved_days: List[str] = []   # the day key of every reservation not yet refunded

    def _today(self) -> str:
        return datetime.fromtimestamp(int(self._clock()), tz=timezone.utc).strftime('%Y%m%d')

    def try_consume(self) -> bool:
        """Reserve one model call for today; False when the cap is reached or cannot be checked."""
        if self._daily_max <= 0:
            return False
        now = int(self._clock())
        day = self._today()
        try:
            self._dynamodb.update_item(
                TableName=self._table_name,
                Key={'pk': {'S': f'FLEETSCAN#DAY#{day}'}, 'sk': {'S': 'MODEL'}},
                UpdateExpression='ADD #count :one SET #ttl = :ttl',
                ConditionExpression='attribute_not_exists(#count) OR #count < :max',
                ExpressionAttributeNames={'#count': 'count', '#ttl': 'ttl'},
                ExpressionAttributeValues={':one': {'N': '1'}, ':max': {'N': str(self._daily_max)},
                                           ':ttl': {'N': str(now + _TTL_SECONDS)}},
            )
            self._reserved_days.append(day)
            return True
        except ClientError as exc:
            code = exc.response['Error']['Code']
            if code != _CONDITION_FAILED:
                # Fail closed: an unreadable counter must not allow unbounded model spend.
                logger.error('fleet model budget check failed: %s', code)
            return False

    def refund(self) -> None:
        """Give back the call that try_consume reserved when the model call was not made or failed before it started.

        One conditional decrement of the day that was reserved (today when this object holds no reservation), never below
        zero. It never raises: a failed refund only leaves the counter one higher, which is the safe side."""
        day = self._reserved_days.pop() if self._reserved_days else self._today()
        try:
            self._dynamodb.update_item(
                TableName=self._table_name,
                Key={'pk': {'S': f'FLEETSCAN#DAY#{day}'}, 'sk': {'S': 'MODEL'}},
                UpdateExpression='ADD #count :minus_one',
                ConditionExpression='attribute_exists(#count) AND #count > :zero',
                ExpressionAttributeNames={'#count': 'count'},
                ExpressionAttributeValues={':minus_one': {'N': '-1'}, ':zero': {'N': '0'}},
            )
        except ClientError as exc:
            code = exc.response['Error']['Code']
            if code != _CONDITION_FAILED:
                logger.error('fleet model budget refund failed: %s', code)
        except Exception:  # noqa: BLE001 - see docstring
            logger.error('fleet model budget refund failed')
