# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Small compressed cache in the state table (quota lists, fleet results).

Items are {pk, sk, data (zlib JSON), ttl}. The cache is an optimisation: every failure is
logged and treated as a miss, never surfaced to the model.
"""

import json
import logging
import os
import time
import zlib
from typing import Any, Optional

from accounts.factory import get_client_factory

logger = logging.getLogger(__name__)

MAX_ITEM_BYTES = 350_000


def _enabled() -> bool:
    return bool(os.environ.get('STATE_TABLE'))


def get(pk: str, sk: str) -> Optional[Any]:
    if not _enabled():
        return None
    try:
        item = get_client_factory().client('dynamodb').get_item(
            TableName=os.environ['STATE_TABLE'], Key={'pk': {'S': pk}, 'sk': {'S': sk}}).get('Item')
        if not item or int(item['ttl']['N']) <= time.time():
            return None
        return json.loads(zlib.decompress(item['data']['B']))
    except Exception as exc:
        logger.warning('Cache read failed: %s', type(exc).__name__)
        return None


def put(pk: str, sk: str, value: Any, ttl_seconds: int) -> None:
    if not _enabled():
        return
    try:
        data = zlib.compress(json.dumps(value, separators=(',', ':'), default=str).encode('utf-8'))
        if len(data) > MAX_ITEM_BYTES:
            return
        get_client_factory().client('dynamodb').put_item(
            TableName=os.environ['STATE_TABLE'],
            Item={'pk': {'S': pk}, 'sk': {'S': sk}, 'data': {'B': data},
                  'ttl': {'N': str(int(time.time()) + ttl_seconds)}})
    except Exception as exc:
        logger.warning('Cache write failed: %s', type(exc).__name__)
