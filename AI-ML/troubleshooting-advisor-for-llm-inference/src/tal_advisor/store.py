# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Incident persistence: DynamoDB for state, S3 for rendered reports (private, encrypted by the bucket)."""
from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from typing import Optional

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

_ser, _de = TypeSerializer(), TypeDeserializer()


def _item(d: dict) -> dict:
    return {k: _ser.serialize(v) for k, v in d.items() if v is not None}


def _plain(item: dict) -> dict:
    out = {k: _de.deserialize(v) for k, v in item.items()}
    for k, v in list(out.items()):
        if isinstance(v, set):
            out[k] = sorted(v)
        elif hasattr(v, "as_tuple"):
            out[k] = int(v) if v == int(v) else float(v)
    return out


class Store:
    def __init__(self, ddb, s3, table: str, bucket: str, retention_days: int = 90):
        self.ddb, self.s3, self.table, self.bucket, self.ttl_s = ddb, s3, table, bucket, retention_days * 86400

    # ---- incidents
    def open_or_get(self, subject: str, alarm: str, now: dt.datetime, diagnosis_class: str, confidence: float, summary: str,
                    extra: Optional[dict] = None) -> tuple[dict, bool]:
        """Create the open incident for ``subject`` or return the existing one. -> (incident, created)."""
        iid = uuid.uuid4().hex[:12]
        base = {"incident_id": iid, "subject": subject, "status": "OPEN", "opened_at": now.isoformat(), "alarms": {alarm},
                "diagnosis_class": diagnosis_class, "confidence_pct": int(confidence * 100), "summary": summary,
                "GSI1PK": "INCIDENTS", "GSI1SK": now.isoformat(), "ttl": int(time.time()) + self.ttl_s,
                **{k: v for k, v in (extra or {}).items() if v}}
        try:
            self.ddb.transact_write_items(TransactItems=[
                {"Put": {"TableName": self.table, "Item": _item({"PK": f"OPEN#{subject}", "SK": "POINTER", "incident_id": iid}),
                         "ConditionExpression": "attribute_not_exists(PK)"}},
                {"Put": {"TableName": self.table, "Item": _item({"PK": f"INC#{iid}", "SK": "META", **base})}}])
            return _plain(_item({**base})), True
        except self.ddb.exceptions.TransactionCanceledException:
            pointer = self.ddb.get_item(TableName=self.table, Key=_item({"PK": f"OPEN#{subject}", "SK": "POINTER"}), ConsistentRead=True)["Item"]
            return self.get(_plain(pointer)["incident_id"]), False

    def get_open(self, subject: str) -> Optional[str]:
        r = self.ddb.get_item(TableName=self.table, Key=_item({"PK": f"OPEN#{subject}", "SK": "POINTER"}), ConsistentRead=True).get("Item")
        return _plain(r)["incident_id"] if r else None

    def add_alarm(self, iid: str, alarm: str) -> dict:
        r = self.ddb.update_item(TableName=self.table, Key=_item({"PK": f"INC#{iid}", "SK": "META"}), UpdateExpression="ADD alarms :a",
                                 ExpressionAttributeValues={":a": {"SS": [alarm]}}, ReturnValues="ALL_NEW")
        return _plain(r["Attributes"])

    def remove_alarm(self, iid: str, alarm: str) -> dict:
        r = self.ddb.update_item(TableName=self.table, Key=_item({"PK": f"INC#{iid}", "SK": "META"}), UpdateExpression="DELETE alarms :a",
                                 ExpressionAttributeValues={":a": {"SS": [alarm]}}, ReturnValues="ALL_NEW")
        return _plain(r["Attributes"])

    def update(self, iid: str, **fields) -> None:
        names = {f"#{k}": k for k in fields}
        vals = {f":{k}": _ser.serialize(v) for k, v in fields.items() if v is not None}
        self.ddb.update_item(TableName=self.table, Key=_item({"PK": f"INC#{iid}", "SK": "META"}),
                             UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in fields if fields[k] is not None),
                             ExpressionAttributeNames={n: v for n, v in names.items() if fields[v] is not None}, ExpressionAttributeValues=vals)

    def close(self, iid: str, subject: str, recovered_at: dt.datetime, duration_s: int) -> None:
        self.update(iid, status="RECOVERED", recovered_at=recovered_at.isoformat(), duration_s=duration_s)
        self.ddb.delete_item(TableName=self.table, Key=_item({"PK": f"OPEN#{subject}", "SK": "POINTER"}))

    def get(self, iid: str) -> Optional[dict]:
        r = self.ddb.get_item(TableName=self.table, Key=_item({"PK": f"INC#{iid}", "SK": "META"}), ConsistentRead=True).get("Item")
        return _plain(r) if r else None

    def list(self, limit: int = 20, status: Optional[str] = None) -> list[dict]:
        out: list[dict] = []
        kwargs = dict(TableName=self.table, IndexName="GSI1", KeyConditionExpression="GSI1PK = :p", ExpressionAttributeValues={":p": {"S": "INCIDENTS"}},
                      ScanIndexForward=False, Limit=max(limit, 50))
        if status:
            kwargs.update(FilterExpression="#s = :s", ExpressionAttributeNames={"#s": "status"})
            kwargs["ExpressionAttributeValues"][":s"] = {"S": status.upper()}
        while len(out) < limit:
            r = self.ddb.query(**kwargs)
            out += [_plain(i) for i in r.get("Items", [])]
            if not r.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
        return out[:limit]

    # ---- reports
    def put_report(self, iid: str, stage: str, rendered: dict, result: dict) -> None:
        pre = f"incidents/{iid}/{stage}"
        for ext, body, ct in (("html", rendered["html"], "text/html"), ("txt", rendered["text"], "text/plain"),
                              ("json", json.dumps({"subject": rendered["subject"], "result": result}, default=str), "application/json")):
            self.s3.put_object(Bucket=self.bucket, Key=f"{pre}.{ext}", Body=body.encode(), ContentType=ct + "; charset=utf-8")

    def get_report(self, iid: str, stage: str = "open", fmt: str = "html") -> Optional[str]:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=f"incidents/{iid}/{stage}.{ {'text': 'txt'}.get(fmt, fmt) }")["Body"].read().decode()
        except self.s3.exceptions.NoSuchKey:
            return None
