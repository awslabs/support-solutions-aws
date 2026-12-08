# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from datetime import datetime, timezone

from src.collector.state import DynamoStateStore, InMemoryStateStore

RUN = datetime(2026, 11, 3, tzinfo=timezone.utc)


class FakeDDB:
    def __init__(self, existing=None):
        self.store = dict(existing or {})
        self.get_calls = 0
        self.write_calls = 0

    def batch_get_item(self, RequestItems):
        self.get_calls += 1
        table = next(iter(RequestItems))
        keys = [k["image_key"]["S"] for k in RequestItems[table]["Keys"]]
        responses = [
            {"image_key": {"S": k}, "band": {"S": self.store[k]}} for k in keys if k in self.store
        ]
        return {"Responses": {table: responses}}

    def batch_write_item(self, RequestItems):
        self.write_calls += 1
        table = next(iter(RequestItems))
        for req in RequestItems[table]:
            item = req["PutRequest"]["Item"]
            self.store[item["image_key"]["S"]] = item["band"]["S"]
        return {}


def test_in_memory_roundtrip():
    store = InMemoryStateStore({"k1": "PAST_EOL"})
    assert store.get_bands(["k1", "k2"]) == {"k1": "PAST_EOL"}
    store.put_bands({"k2": "RUNWAY"}, RUN)
    assert store.get_bands(["k2"]) == {"k2": "RUNWAY"}


def test_dynamo_get_and_put_roundtrip():
    ddb = FakeDDB({"k1": "PAST_EOL"})
    store = DynamoStateStore("t", ddb)
    assert store.get_bands(["k1", "k2"]) == {"k1": "PAST_EOL"}
    store.put_bands({"k2": "RUNWAY", "k1": "SUPPORTED"}, RUN)
    assert ddb.store["k2"] == "RUNWAY"
    assert ddb.store["k1"] == "SUPPORTED"


def test_dynamo_batches_large_sets():
    ddb = FakeDDB()
    store = DynamoStateStore("t", ddb)
    bands = {f"k{i}": "SUPPORTED" for i in range(60)}  # > 25 write-batch limit
    store.put_bands(bands, RUN)
    assert ddb.write_calls == 3  # 25 + 25 + 10
    assert len(ddb.store) == 60
    assert len(store.get_bands([f"k{i}" for i in range(60)])) == 60
