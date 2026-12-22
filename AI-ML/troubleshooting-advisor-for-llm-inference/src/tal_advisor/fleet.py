# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The fleet view kept in the hub table: what each spoke says it watches, and each workload's overall alarm state.

Everything arrives as events (EventBridge delivers them across accounts and Regions), so the hub needs no access to the spokes' storage."""
from __future__ import annotations

import datetime as dt
import json
import time
from typing import Optional

from .store import _item, _plain

STALE_AFTER = dt.timedelta(hours=1)        # a spoke reports about every 15 minutes by default


class Fleet:
    def __init__(self, ddb, table: str, retention_days: int = 90):
        self.ddb, self.table, self.ttl_s = ddb, table, retention_days * 86400

    # ---- inventories
    def put_inventory(self, account: str, region: str, detail: dict) -> dict:
        part = int(detail.get("part") or 1)
        self.ddb.put_item(TableName=self.table, Item=_item({
            "PK": f"SPOKE#{account}/{region}", "SK": f"INV#{part:03d}", "GSI1PK": "SPOKES", "GSI1SK": f"{account}/{region}#{part:03d}",
            "account": account, "region": region, "at": detail.get("at") or dt.datetime.now(dt.timezone.utc).isoformat(), "parts": int(detail.get("parts") or 1),
            "auto_discover": bool(detail.get("auto_discover", True)), "workloads_json": json.dumps(detail.get("workloads", [])),
            "changes_json": json.dumps(detail.get("changes") or {}), "notes_json": json.dumps(detail.get("notes") or []),
            "ttl": int(time.time()) + self.ttl_s}))
        return {"account": account, "region": region, "part": part, "workloads": len(detail.get("workloads", []))}

    def list_spokes(self, now: Optional[dt.datetime] = None) -> list[dict]:
        """-> one entry per (account, Region): its workloads, when it last reported, whether that is recent."""
        now = now or dt.datetime.now(dt.timezone.utc)
        items = self._query("SPOKES")
        by: dict[str, list[dict]] = {}
        for i in items:
            by.setdefault(f"{i['account']}/{i['region']}", []).append(i)
        out = []
        for key, parts in sorted(by.items()):
            newest = max(p["at"] for p in parts)
            cur = sorted((p for p in parts if p["at"] == newest), key=lambda p: p["SK"])
            workloads = [w for p in cur for w in json.loads(p["workloads_json"])]
            age = now - dt.datetime.fromisoformat(newest)
            out.append({"account": cur[0]["account"], "region": cur[0]["region"], "last_report": newest, "stale": age > STALE_AFTER,
                        "auto_discover": cur[0]["auto_discover"], "workloads": workloads,
                        "notes": json.loads(cur[0].get("notes_json") or "[]"), "changes": json.loads(cur[0].get("changes_json") or "{}")})
        return out

    # ---- overall state per workload (composite alarms)
    def put_state(self, account: str, region: str, workload: str, state: str, owner: str = "", at: str = "") -> None:
        self.ddb.put_item(TableName=self.table, Item=_item({
            "PK": f"WLSTATE#{account}/{region}/{workload}", "SK": "META", "GSI1PK": "WLSTATE", "GSI1SK": f"{account}/{region}/{workload}",
            "account": account, "region": region, "workload": workload, "state": state, "owner": owner, "at": at or dt.datetime.now(dt.timezone.utc).isoformat(),
            "ttl": int(time.time()) + self.ttl_s}))

    def states(self) -> dict[tuple[str, str, str], dict]:
        return {(i["account"], i["region"], i["workload"]): i for i in self._query("WLSTATE")}

    def list_workloads(self, now: Optional[dt.datetime] = None) -> list[dict]:
        states = self.states()
        out = []
        for s in self.list_spokes(now):
            for w in s["workloads"]:
                st = states.get((s["account"], s["region"], w["name"]), {})
                out.append({**w, "account": s["account"], "region": s["region"], "state": st.get("state", "UNKNOWN"), "state_since": st.get("at"), "spoke_stale": s["stale"]})
        return out

    def _query(self, pk: str) -> list[dict]:
        kwargs, out = dict(TableName=self.table, IndexName="GSI1", KeyConditionExpression="GSI1PK = :p", ExpressionAttributeValues={":p": {"S": pk}}), []
        while True:
            r = self.ddb.query(**kwargs)
            out += [_plain(i) for i in r.get("Items", [])]
            if not r.get("LastEvaluatedKey"):
                return out
            kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
