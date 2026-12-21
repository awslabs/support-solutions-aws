# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The tools behind the MCP server and the ask_tal agent. Plain methods returning JSON-serialisable values.

Everything here is read-only except ``send_report_email`` (re-sends a stored report to the registered recipients).
Recipients can only be changed with the CLI, never through MCP, so a tool caller cannot redirect reports elsewhere."""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Callable, Optional

from .. import links, notify, report
from ..adapters import build_adapter
from ..config import Config, resolve_region
from ..engine import diagnose
from ..fleet import Fleet
from ..quotas import resolve_quotas
from ..remediation import PLANS, plan_for
from ..store import Store

MAX_TEXT = 20000


class ToolBox:
    def __init__(self, cfg: Config, store: Store, cw, sq, ssm, sesv2, adapter_for: Callable[[str], Any], now: Callable[[], dt.datetime] | None = None,
                 fleet: Optional[Fleet] = None, remote: Any = None, adapter_builder: Optional[Callable[[Any, str], Any]] = None):
        self.cfg, self.store, self.cw, self.sq, self.ssm, self.sesv2, self.adapter_for = cfg, store, cw, sq, ssm, sesv2, adapter_for
        self.fleet, self.remote, self.adapter_builder = fleet, remote, adapter_builder
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))

    @classmethod
    def from_aws(cls, prefix: Optional[str] = None, region: Optional[str] = None) -> "ToolBox":
        import boto3
        session = boto3.Session(region_name=resolve_region(region))
        ssm = session.client("ssm")
        cfg = Config.load(ssm, prefix)
        c = lambda n: boto3.Session(region_name=cfg.region).client(n)  # noqa: E731
        cw = c("cloudwatch")
        store = Store(c("dynamodb"), c("s3"), cfg.table, cfg.bucket, cfg.retention_days)
        from ..scope import build_remote
        return cls(cfg, store, cw, c("service-quotas"), boto3.Session(region_name=cfg.region).client("ssm"), c("sesv2"),
                   lambda m: build_adapter(cw, cfg, m), fleet=Fleet(c("dynamodb"), cfg.table, cfg.retention_days), remote=build_remote(cfg))

    # ------------------------------------------------------------ read tools
    def get_status(self) -> dict:
        prefix = self.cfg.prefix + "-"
        alarms, token = [], None
        while True:
            r = self.cw.describe_alarms(AlarmNamePrefix=prefix, **({"NextToken": token} if token else {}))
            alarms += [{"name": a["AlarmName"], "state": a["StateValue"]} for a in r.get("MetricAlarms", [])]
            token = r.get("NextToken")
            if not token:
                break
        open_inc = self.store.list(limit=50, status="OPEN")
        fleet = self._fleet_summary()
        return {"monitored_models": sorted({*self.cfg.models, *fleet.pop("_models")}), "fleet": fleet, "alarms": alarms, "alarms_in_alarm": [a["name"] for a in alarms if a["state"] == "ALARM"],
                "open_incidents": [self._brief(i) for i in open_inc], "registered_recipients": len(notify.get_recipients(self.ssm, self.cfg.recipients_param)),
                "dashboards": {k: links.dashboard(self.cfg.region, v) for k, v in self.cfg.dashboards.items()}}

    def _fleet_summary(self) -> dict:
        if not self.fleet:
            return {"_models": [], "spokes": 0, "workloads": 0}
        spokes, wls = self.fleet.list_spokes(self.now()), self.fleet.list_workloads(self.now())
        states: dict[str, int] = {}
        for w in wls:
            states[w["state"]] = states.get(w["state"], 0) + 1
        return {"_models": [w["model_id"] for w in wls if w["account"] == self.cfg.account and w["region"] == self.cfg.region], "spokes": len(spokes), "workloads": len(wls),
                "workload_states": states, "workloads_in_alarm": [f"{w['name']} ({w['account']}/{w['region']})" for w in wls if w["state"] == "ALARM"],
                "stale_spokes": [f"{s['account']}/{s['region']}" for s in spokes if s["stale"]],
                "spoke_notes": {f"{s['account']}/{s['region']}": s["notes"] for s in spokes if s["notes"]}}

    def list_workloads(self, owner: Optional[str] = None, account: Optional[str] = None, region: Optional[str] = None, state: Optional[str] = None,
                       name: Optional[str] = None, limit: int = 100) -> dict:
        """Every workload any spoke reports: name, model, owner, tier, account, Region and overall alarm state."""
        if not self.fleet:
            return {"error": "No fleet store available"}
        match = lambda w: all([not owner or w.get("owner") == owner, not account or w["account"] == account, not region or w["region"] == region,  # noqa: E731
                               not state or w["state"] == state.upper(), not name or name.lower() in w["name"].lower()])
        rows = [w for w in self.fleet.list_workloads(self.now()) if match(w)]
        order = {"ALARM": 0, "INSUFFICIENT_DATA": 1, "UNKNOWN": 2, "OK": 3}
        rows.sort(key=lambda w: (order.get(w["state"], 2), w["name"], w["account"], w["region"]))
        n = max(1, min(int(limit), 500))
        return {"total": len(rows), "workloads": rows[:n], "truncated": len(rows) > n,
                "spokes": [{"account": s["account"], "region": s["region"], "last_report": s["last_report"], "stale": s["stale"], "workloads": len(s["workloads"])}
                           for s in self.fleet.list_spokes(self.now())]}

    @staticmethod
    def _brief(i: dict) -> dict:
        keys = ("incident_id", "status", "subject", "workload", "owner", "account", "region", "opened_at", "recovered_at", "duration_s", "diagnosis_class", "confidence_pct", "summary", "alarms")
        return {k: i[k] for k in keys if k in i}

    def list_incidents(self, limit: int = 10, status: Optional[str] = None) -> dict:
        if status and status.upper() not in ("OPEN", "RECOVERED"):
            return {"error": "status must be OPEN or RECOVERED"}
        return {"incidents": [self._brief(i) for i in self.store.list(max(1, min(int(limit), 50)), status)]}

    def get_incident_report(self, incident_id: str, stage: str = "open", format: str = "text") -> dict:
        if stage not in ("open", "update", "recovery") or format not in ("text", "html", "json"):
            return {"error": "stage must be open|update|recovery and format text|html|json"}
        body = self.store.get_report(incident_id, stage, format)
        if body is None:
            return {"error": f"No {stage} report for incident {incident_id}", "hint": "Use list_incidents to find incident ids; recovery exists only after recovery."}
        return {"incident_id": incident_id, "stage": stage, "format": format, "content": body[:MAX_TEXT], "truncated": len(body) > MAX_TEXT}

    def get_remediation_plan(self, incident_id: Optional[str] = None, diagnosis_class: Optional[str] = None) -> dict:
        if incident_id:
            raw = self.store.get_report(incident_id, "open", "json")
            if raw is None:
                return {"error": f"Unknown incident {incident_id}"}
            plan = json.loads(raw)["result"]["plan"]
            return {"incident_id": incident_id, "advisory": True, "plan": plan}
        if diagnosis_class:
            if diagnosis_class.upper() not in PLANS:
                return {"error": f"Unknown class. Choose from: {', '.join(PLANS)}"}
            return {"advisory": True, "plan": plan_for(diagnosis_class.upper()).to_dict()}
        return {"error": "Pass incident_id or diagnosis_class", "classes": list(PLANS)}

    def _resolve(self, model_id: Optional[str], workload: Optional[str], account: Optional[str], region: Optional[str]):
        """-> (model, account, region, error). A workload name is looked up in the fleet; a model id may carry an account and Region."""
        if workload:
            hits = [w for w in (self.fleet.list_workloads(self.now()) if self.fleet else []) if w["name"] == workload and (not account or w["account"] == account)
                    and (not region or w["region"] == region)]
            if not hits:
                return None, None, None, f"No workload named {workload!r}. Use list_workloads to see them."
            if len({(w["account"], w["region"], w["model_id"]) for w in hits}) > 1:
                return None, None, None, {"error": f"{workload!r} runs in several places; pass account and region.", "matches": [{"account": w["account"], "region": w["region"], "model_id": w["model_id"]} for w in hits]}
            return hits[0]["model_id"], hits[0]["account"], hits[0]["region"], None
        model = model_id or (self.cfg.models[0] if self.cfg.models else None)
        if not model and self.fleet:
            local = [w["model_id"] for w in self.fleet.list_workloads(self.now()) if w["account"] == self.cfg.account and w["region"] == self.cfg.region]
            model = local[0] if local else None
        return model, account or self.cfg.account, region or self.cfg.region, None if model else "No model configured; pass model_id or workload"

    def diagnose_now(self, model_id: Optional[str] = None, window_minutes: int = 5, workload: Optional[str] = None,
                     account: Optional[str] = None, region: Optional[str] = None) -> dict:
        """Fresh diagnosis. Pass a workload name (and account/region if it runs in several places), or a model id."""
        model, acct, reg, err = self._resolve(model_id, workload, account, region)
        if err:
            return err if isinstance(err, dict) else {"error": err}
        local = (not self.cfg.account or acct == self.cfg.account) and reg == self.cfg.region
        if local:
            adapter, quotas = self.adapter_for(model), resolve_quotas(self.cfg, self.sq, model)
        elif self.remote is None:
            return {"error": "This deployment cannot read other accounts or Regions (no reader role configured)."}
        else:
            try:
                cw, sq = self.remote.clients(acct, reg)
            except Exception as e:  # noqa: BLE001 - usually: this identity is not trusted by the spoke's reader role
                return {"error": f"Could not assume the reader role in {acct}/{reg}: {type(e).__name__}. The caller must be the hub handler, the hosted MCP role, or listed in reader_trusted_roles."}
            build = self.adapter_builder or (lambda c, m: build_adapter(c, self.cfg, m))
            adapter, quotas = build(cw, model), resolve_quotas(self.cfg, sq, model)
        res = diagnose(adapter, self.now(), quotas, window_min=max(3, min(int(window_minutes), 60)))
        d = res.to_dict()
        inc = {"incident_id": "on-demand", "subject": model, "opened_at": res.at.isoformat(), "alarms": []}
        d["report_text"] = report.render_incident("ondemand", inc, d, d["plan"], [])["text"][:MAX_TEXT]
        return d

    # ------------------------------------------------------------ action tool
    def send_report_email(self, incident_id: str, stage: str = "open") -> dict:
        raw_html, raw_json = self.store.get_report(incident_id, stage, "html"), self.store.get_report(incident_id, stage, "json")
        if raw_html is None or raw_json is None:
            return {"error": f"No {stage} report for incident {incident_id}"}
        recipients = notify.get_recipients(self.ssm, self.cfg.recipients_param)
        if not recipients:
            return {"error": "No recipients registered. Register one with: tal-advisor recipients add <EMAIL>"}
        meta = json.loads(raw_json)
        res = notify.send(self.sesv2, self.cfg.sender, recipients, {"subject": meta["subject"], "html": raw_html,
                                                                     "text": self.store.get_report(incident_id, stage, "text") or ""})
        # every hosted MCP caller shares one role, so never hand back full recipient addresses (not even inside SES error text)
        return {"sent": len(res.sent), "failed": notify.masked(res)["failed"]}
