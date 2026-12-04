# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Read the audit table the way an operator would, with the caller's own AWS credentials."""

from typing import Any, Callable, Dict, List, Optional

from boto3.dynamodb.conditions import Key

from .framework import poll

CORRELATION_INDEX = "corr"


class AuditProbe:
    def __init__(self, ddb_resource, table_name: str, sleep: Optional[Callable[[float], None]] = None):
        self.table = ddb_resource.Table(table_name)
        self._sleep = sleep

    def events(self, correlation_id: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        kwargs = {"IndexName": CORRELATION_INDEX, "KeyConditionExpression": Key("gsi2pk").eq(f"CORR#{correlation_id}")}
        while True:
            page = self.table.query(**kwargs)
            items += page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def wait_for(self, correlation_id: str, action: str, timeout_s: float = 5.0) -> Optional[Dict[str, Any]]:
        def find():
            return next((e for e in self.events(correlation_id) if e.get("action") == action), None)
        return poll(find, timeout_s, **({"sleep": self._sleep} if self._sleep else {}))
