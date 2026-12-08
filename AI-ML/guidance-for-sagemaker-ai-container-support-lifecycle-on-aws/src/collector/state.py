# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Durable per-image band state, used to alert only on band transitions.

Backed by a DynamoDB table keyed on a stable image key. Kept behind a small
interface (``get_bands`` / ``put_bands``) so the alerting logic can be unit
tested with an in-memory fake and never needs a live table.
"""

from __future__ import annotations

from typing import Any, Iterable

_GET_BATCH = 100  # BatchGetItem limit
_WRITE_BATCH = 25  # BatchWriteItem limit


def _chunks(items: list[Any], size: int) -> Iterable[list[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class InMemoryStateStore:
    """Non-durable state store (first run sees everything as new). Useful as a
    no-table fallback and in tests."""

    def __init__(self, initial: dict[str, str] | None = None):
        self._bands = dict(initial or {})

    def get_bands(self, keys: list[str]) -> dict[str, str]:
        return {k: self._bands[k] for k in keys if k in self._bands}

    def put_bands(self, bands: dict[str, str], run_time: Any) -> None:
        self._bands.update(bands)


class DynamoStateStore:
    """DynamoDB-backed band state. ``client`` is a boto3 ``dynamodb`` client."""

    def __init__(self, table_name: str, client: Any):
        self._table = table_name
        self._client = client

    def get_bands(self, keys: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        unique = list(dict.fromkeys(keys))
        for chunk in _chunks(unique, _GET_BATCH):
            request = {self._table: {"Keys": [{"image_key": {"S": k}} for k in chunk]}}
            while request:
                resp = self._client.batch_get_item(RequestItems=request)
                for item in resp.get("Responses", {}).get(self._table, []):
                    band = item.get("band", {}).get("S")
                    if band is not None:
                        out[item["image_key"]["S"]] = band
                request = resp.get("UnprocessedKeys") or {}
        return out

    def put_bands(self, bands: dict[str, str], run_time: Any) -> None:
        iso = run_time.isoformat()
        requests = [
            {
                "PutRequest": {
                    "Item": {
                        "image_key": {"S": key},
                        "band": {"S": band},
                        "last_seen": {"S": iso},
                    }
                }
            }
            for key, band in bands.items()
        ]
        for chunk in _chunks(requests, _WRITE_BATCH):
            request = {self._table: chunk}
            while request:
                resp = self._client.batch_write_item(RequestItems=request)
                request = resp.get("UnprocessedItems") or {}
