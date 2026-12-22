# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""EventBridge target: CloudWatch alarm state changes -> incident open / update / recovery, with emails.

An alarm created by this solution carries a JSON marker in its description, ``{"tal": 1, "model_id": "..."}``.
Alarms without the marker are ignored. Failures sending email are logged and recorded, never raised, so an email
problem cannot lose an incident."""
from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .. import links, notify, report
from ..config import Config
from ..engine import Result, diagnose
from ..fleet import Fleet
from ..quotas import resolve_quotas
from ..remediation import plan_for
from ..scope import Target, build_remote, target_from_event
from ..store import Store


@dataclass
class Deps:
    cfg: Config
    store: Store
    ssm: Any
    sesv2: Any
    adapter_for: Callable[[str], Any]          # subject -> MetricAdapter
    quotas_for: Callable[[str], Any]           # subject -> Quotas
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)
    emit: Callable[..., None] = lambda *a, **k: None
    fleet: Optional[Fleet] = None
    remote: Any = None                         # scope.RemoteAccess: clients for other accounts and Regions
    adapter_builder: Optional[Callable[[Any, str], Any]] = None   # (cloudwatch client, model) -> MetricAdapter; set with ``remote``
    quotas_builder: Optional[Callable[[Any, str], Any]] = None    # (service-quotas client, model) -> Quotas


def log(event: str, **kw) -> None:
    print(json.dumps({"event": event, **kw}, default=str))


def parse_marker(detail: dict) -> Optional[dict]:
    try:
        desc = json.loads(detail.get("configuration", {}).get("description") or "")
        return desc if isinstance(desc, dict) and desc.get("tal") else None
    except (ValueError, TypeError):
        return None


def _links(cfg: Config) -> list[tuple[str, str]]:
    r = cfg.region
    out = []
    if cfg.dashboards.get("investigation"):
        out.append(("Investigation dashboard", links.dashboard(r, cfg.dashboards["investigation"])))
    if cfg.dashboards.get("overview"):
        out.append(("Overview dashboard", links.dashboard(r, cfg.dashboards["overview"])))
    out.append(("Bedrock service quotas", links.service_quotas(r)))
    if cfg.handler_log_group:
        out.append(("Handler logs", links.log_group(r, cfg.handler_log_group)))
    return out


def _deliver(d: Deps, rendered: dict, iid: str, kind: str) -> dict:
    recipients = notify.get_recipients(d.ssm, d.cfg.recipients_param)
    if not recipients:
        log("email_skipped", incident_id=iid, reason="no recipients registered")
        return {"sent": [], "failed": {}}
    res = notify.send(d.sesv2, d.cfg.sender, recipients, rendered)
    log("email", incident_id=iid, kind=kind, **notify.masked(res))      # addresses are masked: logs are readable by more people than the recipient list
    d.emit("EmailsSent", len(res.sent), kind=kind)
    if res.failed:
        d.emit("EmailsFailed", len(res.failed), kind=kind)
    return {"sent": res.sent, "failed": res.failed}


def _sources(d: Deps, t: Target) -> tuple[Any, Any]:
    """-> (adapter, quotas) for the target: local clients, or the spoke's reader role for another account or Region."""
    if t.local or d.remote is None:
        return d.adapter_for(t.model), d.quotas_for(t.model)
    cw, sq = d.remote.clients(t.account, t.region)
    return d.adapter_builder(cw, t.model), d.quotas_builder(sq, t.model)


def on_alarm(d: Deps, subject: str, alarm: str, target: Optional[Target] = None) -> dict:
    t = target or Target(subject)
    subject = t.key
    now = d.now()
    adapter, quotas = _sources(d, t)
    res: Result = diagnose(adapter, now, quotas)
    diag = res.diagnosis
    inc, created = d.store.open_or_get(subject, alarm, now, diag.cls, diag.confidence, diag.summary, extra=t.extra())
    result = res.to_dict()
    if diag.cls == "HEALTHY":                    # alarm fired but the window looks normal: offer the evidence-gathering plan
        result["plan"] = plan_for("UNKNOWN").to_dict()
    if created:
        incident = {**inc, "alarms": inc["alarms"]}
        rendered = report.render_incident("open", incident, result, result["plan"], _links(d.cfg))
        d.store.put_report(inc["incident_id"], "open", rendered, result)
        out = _deliver(d, rendered, inc["incident_id"], "open")
        d.emit("IncidentsOpened", 1, diagnosis=diag.cls)
        log("incident_opened", incident_id=inc["incident_id"], subject=subject, diagnosis=diag.cls, alarm=alarm)
        return {"action": "opened", "incident_id": inc["incident_id"], "email": out}
    inc = d.store.add_alarm(inc["incident_id"], alarm) | {"subject": subject}
    changed = diag.cls not in (inc.get("diagnosis_class"), "HEALTHY")
    if changed:
        d.store.update(inc["incident_id"], diagnosis_class=diag.cls, confidence_pct=int(diag.confidence * 100), summary=diag.summary)
        rendered = report.render_incident("update", inc, result, result["plan"], _links(d.cfg))
        d.store.put_report(inc["incident_id"], "update", rendered, result)
        out = _deliver(d, rendered, inc["incident_id"], "update")
        log("incident_updated", incident_id=inc["incident_id"], diagnosis=diag.cls, alarm=alarm)
        return {"action": "updated", "incident_id": inc["incident_id"], "email": out}
    log("alarm_added", incident_id=inc["incident_id"], alarm=alarm)
    return {"action": "alarm_added", "incident_id": inc["incident_id"]}


def on_ok(d: Deps, subject: str, alarm: str, target: Optional[Target] = None) -> dict:
    t = target or Target(subject)
    subject = t.key
    pointer = d.store.get_open(subject)
    if not pointer:
        log("ok_without_incident", subject=subject, alarm=alarm)
        return {"action": "ignored"}
    inc = d.store.remove_alarm(pointer, alarm)
    if inc.get("alarms"):
        log("alarm_cleared_incident_still_open", incident_id=pointer, remaining=inc["alarms"])
        return {"action": "alarm_cleared", "incident_id": pointer, "remaining": inc["alarms"]}
    now = d.now()
    duration = int((now - dt.datetime.fromisoformat(inc["opened_at"])).total_seconds())
    opened = json.loads(d.store.get_report(pointer, "open", "json") or "{}").get("result")
    adapter, quotas = _sources(d, t)
    res_now = diagnose(adapter, now, quotas).to_dict()
    incident = {**inc, "recovered_at": now.isoformat(), "duration_s": duration}
    rendered = report.render_recovery(incident, opened or res_now, res_now, _links(d.cfg))
    d.store.put_report(pointer, "recovery", rendered, res_now)
    d.store.close(pointer, subject, now, duration)
    out = _deliver(d, rendered, pointer, "recovered")
    d.emit("IncidentsRecovered", 1)
    d.emit("RecoverySeconds", duration, unit="Seconds")
    log("incident_recovered", incident_id=pointer, subject=subject, duration_s=duration)
    return {"action": "recovered", "incident_id": pointer, "duration_s": duration, "email": out}


def process(event: dict, d: Deps) -> dict:
    """Entry for tests and the Lambda handler."""
    if event.get("action") == "test_email":
        rendered = report.render_incident("open", {"incident_id": "test", "subject": "example-model", "opened_at": d.now().isoformat(), "alarms": ["test-alarm"]},
                                          _sample_result(), _sample_result()["plan"], _links(d.cfg))
        rendered["subject"] = "[Troubleshooting Advisor for LLM Inference] TEST: sample incident email"
        return {"action": "test_email", "email": _deliver(d, rendered, "test", "test")}
    detail = event.get("detail") or {}
    if event.get("source") == "tal.advisor" and event.get("detail-type") == "WorkloadInventory":
        return _inventory(d, event, detail)
    marker = parse_marker(detail)
    if not marker:
        return {"action": "ignored", "reason": "not an alarm created by the advisor"}
    state, alarm = detail.get("state", {}).get("value"), detail.get("alarmName", "")
    target = target_from_event(event, marker, d.cfg)
    log("alarm_event", alarm=alarm, state=state, subject=target.key, workload=target.workload)
    if marker.get("kind") == "composite":            # overall state of a workload: recorded for the fleet view, never opens an incident
        return _record_state(d, event, marker, state)
    if not target.local and d.remote is None:
        return {"action": "ignored", "reason": "alarm from another account or Region, but this deployment has no reader role configured"}
    if state == "ALARM":
        return on_alarm(d, target.key, alarm, target)
    if state == "OK":
        return on_ok(d, target.key, alarm, target)
    return {"action": "ignored", "reason": f"state {state}"}


def _record_state(d: Deps, event: dict, marker: dict, state: Optional[str]) -> dict:
    if d.fleet and state:
        d.fleet.put_state(event.get("account") or d.cfg.account, event.get("region") or d.cfg.region, marker.get("workload", "unknown"), state, marker.get("owner", ""))
    return {"action": "state_recorded", "workload": marker.get("workload"), "state": state}


def _inventory(d: Deps, event: dict, detail: dict) -> dict:
    sender = event.get("account")
    if not d.fleet or not sender or detail.get("account") != sender:     # EventBridge stamps the real sender account; a report cannot claim another one
        return {"action": "ignored", "reason": "inventory rejected: missing fleet store or account mismatch"}
    out = d.fleet.put_inventory(sender, detail.get("region") or event.get("region") or "", detail)
    log("inventory", **out)
    return {"action": "inventory_stored", **out}


def _sample_result() -> dict:
    from ..classifier import Quotas
    from ..signals import Window
    from ..classifier import classify
    from ..remediation import plan_for
    cur = Window(5, requests=420, throttles=90, input_tokens=378_000, output_tokens=294_000, p95_ms=3200, tpm_peak=1_950_000)
    base = Window(180, requests=18_000, input_tokens=5_400_000, output_tokens=4_500_000, p95_ms=1500)
    diag = classify(cur, base, Quotas(rpm=1000, tpm=2_000_000, rpm_name="example per-minute request quota", tpm_name="example per-minute token quota"))
    return {"diagnosis": diag.to_dict(), "plan": plan_for(diag.cls).to_dict()}


_deps: Optional[Deps] = None


def _emf(namespace: str):
    def emit(name: str, value: float, unit: str = "Count", **dims):
        keys = list(dims)
        print(json.dumps({"_aws": {"Timestamp": int(dt.datetime.now().timestamp() * 1000),
                                   "CloudWatchMetrics": [{"Namespace": namespace, "Dimensions": [keys] if keys else [[]],
                                                          "Metrics": [{"Name": name, "Unit": unit}]}]}, name: value, **dims}))
    return emit


def build_deps() -> Deps:
    import boto3
    from ..adapters import build_adapter
    region = os.environ.get("AWS_REGION", "us-east-1")
    ssm = boto3.client("ssm", region_name=region)
    cfg = Config.load(ssm, os.environ.get("TAL_PREFIX"))
    cw, sq = boto3.client("cloudwatch", region_name=region), boto3.client("service-quotas", region_name=region)
    store = Store(boto3.client("dynamodb", region_name=region), boto3.client("s3", region_name=region), cfg.table, cfg.bucket, cfg.retention_days)
    return Deps(cfg, store, ssm, boto3.client("sesv2", region_name=region), lambda s: build_adapter(cw, cfg, s),
                lambda s: resolve_quotas(cfg, sq, s), emit=_emf("TalAdvisor"), fleet=Fleet(boto3.client("dynamodb", region_name=region), cfg.table, cfg.retention_days),
                remote=build_remote(cfg), adapter_builder=lambda c, m: build_adapter(c, cfg, m), quotas_builder=lambda q, m: resolve_quotas(cfg, q, m))


def handler(event, context):
    global _deps
    _deps = _deps or build_deps()
    out = process(event, _deps)
    log("done", **{k: v for k, v in out.items() if k != "email"})
    return out
