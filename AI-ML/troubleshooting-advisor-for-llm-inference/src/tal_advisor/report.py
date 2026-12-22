# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Render the incident and recovery emails (HTML + plain text). Pure functions: dicts in, strings out.

All dynamic values are HTML-escaped. Wording is advisory: "likely", "potential", never "compliant"."""
from __future__ import annotations

import html
import datetime as dt

DISCLAIMER = ("This report is generated automatically from CloudWatch metrics. Findings are advisory heuristics and must be "
              "independently verified before you act. The advisor is read-only and has not changed anything in your account.")
_SEV = {"open": ("#b42318", "#fef3f2", "INCIDENT OPEN"), "recovered": ("#067647", "#ecfdf3", "RECOVERED"),
        "update": ("#b54708", "#fffaeb", "INCIDENT UPDATED"), "ondemand": ("#175cd3", "#eff8ff", "ON-DEMAND DIAGNOSIS")}
_e = html.escape
_HEALTHY_AT_ALARM = ("An alarm fired, but the last 5 minutes look normal against the recent baseline. The breach may have been brief, traffic may be too low "
                     "to judge, or the signal is outside the patterns the advisor classifies. The alarm stays open until CloudWatch clears it.")


def _dur(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return (f"{h}h " if h else "") + (f"{m}m " if m or h else "") + f"{sec}s"


def _ts(iso: str) -> str:
    try:
        return dt.datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, TypeError):
        return str(iso)


def headline(diagnosis: dict, kind: str = "open") -> str:
    """An alarm that fires while the latest window looks normal must not read as 'no anomaly detected'.
    An on-demand diagnosis has no alarm, so it keeps the plain label."""
    if diagnosis["class"] == "HEALTHY" and kind != "ondemand":
        return "Alarm raised, but the latest window looks normal"
    return diagnosis["label"]


def subject_line(kind: str, incident: dict, diagnosis: dict) -> str:
    tag = {"open": "Incident", "update": "Incident update", "recovered": "Recovered", "ondemand": "Diagnosis"}[kind]
    return f"[Troubleshooting Advisor for LLM Inference] {tag}: {headline(diagnosis, kind)} on {incident['subject']}"


def _table(rows: list[list[str]], head: list[str]) -> str:
    th = "".join(f'<th align="left" style="padding:6px 8px;border-bottom:2px solid #d0d5dd;font-size:12px;color:#475467">{_e(h)}</th>' for h in head)
    body = "".join("<tr>" + "".join(f'<td style="padding:6px 8px;border-bottom:1px solid #eaecf0;font-size:13px">{_e(str(c))}</td>' for c in r) + "</tr>" for r in rows)
    return f'<table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse"><tr>{th}</tr>{body}</table>'


def _h(t: str) -> str:
    return f'<h2 style="font-size:16px;margin:24px 0 8px;color:#101828">{_e(t)}</h2>'


def _option_html(o: dict, idx: int) -> str:
    badge = ' <span style="background:#e0f2fe;color:#075985;border-radius:10px;padding:1px 8px;font-size:11px">recommended first</span>' if o.get("recommended") else ""
    steps = "".join(f"<li style='margin:2px 0'>{_e(s)}</li>" for s in o["steps"])
    cmds = "".join(f'<pre style="background:#f2f4f7;border-radius:6px;padding:10px;font-size:12px;overflow:auto;white-space:pre-wrap">{_e(c["code"])}</pre>' for c in o.get("commands", []))
    verify = f'<p style="margin:6px 0;font-size:13px"><b>How to verify:</b> {_e(o["verify"])}</p>' if o.get("verify") else ""
    return (f'<div style="border:1px solid #eaecf0;border-radius:8px;padding:12px;margin:10px 0">'
            f'<div style="font-weight:600">{idx}. {_e(o["title"])}{badge}</div>'
            f'<div style="font-size:12px;color:#667085;margin:2px 0 6px">Effort: {_e(o["effort"])} &middot; Risk: {_e(o["risk"])}</div>'
            f'<p style="margin:4px 0;font-size:13px">{_e(o["why"])}</p><ol style="font-size:13px;padding-left:20px;margin:6px 0">{steps}</ol>{cmds}{verify}</div>')


def _links_html(links: list[tuple[str, str]]) -> str:
    return "<ul style='font-size:13px;padding-left:20px'>" + "".join(f'<li><a href="{_e(u, quote=True)}" style="color:#175cd3">{_e(t)}</a></li>' for t, u in links) + "</ul>"


def _page(kind: str, title: str, inner: str) -> str:
    color, bg, label = _SEV[kind]
    return (f'<!doctype html><html><body style="margin:0;background:#f9fafb;font-family:Arial,Helvetica,sans-serif;color:#101828">'
            f'<table width="100%" cellspacing="0" cellpadding="0"><tr><td align="center" style="padding:16px">'
            f'<table width="680" cellspacing="0" cellpadding="0" style="background:#fff;border:1px solid #eaecf0;border-radius:10px"><tr><td style="padding:0">'
            f'<div style="background:{bg};border-bottom:3px solid {color};padding:16px 24px;border-radius:10px 10px 0 0">'
            f'<div style="font-size:12px;letter-spacing:1px;color:{color};font-weight:700">{label}</div>'
            f'<div style="font-size:20px;font-weight:700;margin-top:4px">{_e(title)}</div></div>'
            f'<div style="padding:8px 24px 24px">{inner}'
            f'<p style="margin-top:28px;padding-top:12px;border-top:1px solid #eaecf0;font-size:11px;color:#667085">{_e(DISCLAIMER)}</p>'
            f'</div></td></tr></table></td></tr></table></body></html>')


def _evidence_rows(d: dict) -> list[list[str]]:
    return [[e["metric"], e["current"], e["baseline"], e.get("note", "")] for e in d["evidence"]]


def render_incident(kind: str, incident: dict, result: dict, plan: dict, links: list[tuple[str, str]]) -> dict:
    """kind: 'open' | 'update'. -> {'subject','html','text'}"""
    d = result["diagnosis"]
    if d["class"] == "HEALTHY" and kind != "ondemand":
        d = {**d, "summary": _HEALTHY_AT_ALARM}
    when = "Checked" if kind == "ondemand" else "Opened"
    inner = (f'<p style="font-size:14px">{when} {_e(_ts(incident["opened_at"]))} &middot; watching <b>{_e(incident["subject"])}</b> &middot; '
             f'alarms: {_e(", ".join(incident.get("alarms", [])) or "n/a")}</p>'
             + _h("What the advisor found") + f'<p style="font-size:14px;margin:4px 0"><b>{_e(headline(d, kind))}</b> (confidence {int(d["confidence"] * 100)}%)</p>'
             f'<p style="font-size:14px;margin:4px 0">{_e(d["summary"])}</p>'
             + ("".join(f'<p style="font-size:12px;color:#b54708;margin:4px 0">Note: {_e(c)}</p>' for c in d["caveats"]))
             + _h("Evidence (last window vs recent baseline)") + _table(_evidence_rows(d), ["Metric", "Now", "Baseline", "Note"])
             + (_h("Ruled out") + "<ul style='font-size:13px;padding-left:20px'>" + "".join(f"<li>{_e(r)}</li>" for r in d["ruled_out"]) + "</ul>" if d["ruled_out"] else "")
             + (_h("Why the obvious fix may not work") + f'<p style="font-size:13px">{_e(plan["obvious_fix_fails"])}</p>' if plan["obvious_fix_fails"] else "")
             + _h("Suggested actions (advisory, nothing was applied)")
             + "".join(_option_html(o, i) for i, o in enumerate(plan["options"], 1))
             + _h("Where to look") + _links_html(links))
    if len(d["candidates"]) > 1:
        rows = [[c["cls"], f'{int(c["confidence"] * 100)}%', c["reason"]] for c in d["candidates"][1:]]
        inner += _h("Other possibilities considered") + _table(rows, ["Class", "Confidence", "Reason"])
    title = headline(d, kind)
    text = [f"{_SEV[kind][2]}: {title}", f"Watching: {incident['subject']}  {when}: {_ts(incident['opened_at'])}",
            "", f"Finding: {d['summary']} (confidence {int(d['confidence'] * 100)}%)", ""] + [f"Note: {c}" for c in d["caveats"]]
    text += ["", "EVIDENCE (now vs baseline)"] + [f"- {m}: {c} (baseline {b}) {n}".rstrip() for m, c, b, n in _evidence_rows(d)]
    if d["ruled_out"]:
        text += ["", "RULED OUT"] + [f"- {r}" for r in d["ruled_out"]]
    if plan["obvious_fix_fails"]:
        text += ["", "WHY THE OBVIOUS FIX MAY NOT WORK", plan["obvious_fix_fails"]]
    text += ["", "SUGGESTED ACTIONS (advisory)"]
    for i, o in enumerate(plan["options"], 1):
        text += [f"{i}. {o['title']}{' [recommended first]' if o.get('recommended') else ''}  (effort {o['effort']}, risk {o['risk']})", f"   {o['why']}"]
        text += [f"   - {s}" for s in o["steps"]]
        for c in o.get("commands", []):
            text += ["", *[f"     {ln}" for ln in c["code"].splitlines()], ""]
        if o.get("verify"):
            text.append(f"   Verify: {o['verify']}")
    text += ["", "WHERE TO LOOK"] + [f"- {t}: {u}" for t, u in links] + ["", DISCLAIMER]
    return {"subject": subject_line(kind, incident, d), "html": _page(kind, title, inner), "text": "\n".join(text)}


def render_recovery(incident: dict, opened: dict, now_result: dict, links: list[tuple[str, str]]) -> dict:
    """Recovery email. ``opened`` is the diagnosis dict recorded when the incident opened; ``now_result`` is the fresh diagnosis."""
    d0, d1 = opened["diagnosis"], now_result["diagnosis"]
    if d0["class"] == "HEALTHY":                 # the incident opened on an alarm whose window looked normal
        d0 = {**d0, "label": headline(d0, "recovered"), "summary": _HEALTHY_AT_ALARM}
    dur = _dur(incident["duration_s"])
    healthy = d1["class"] == "HEALTHY"
    inner = (f'<p style="font-size:14px"><b>{_e(incident["subject"])}</b> returned to normal after <b>{_e(dur)}</b> '
             f'({_e(_ts(incident["opened_at"]))} to {_e(_ts(incident["recovered_at"]))}).</p>'
             + _h("What the incident was") + f'<p style="font-size:14px;margin:4px 0"><b>{_e(d0["label"])}</b> (confidence {int(d0["confidence"] * 100)}%)</p>'
             f'<p style="font-size:14px;margin:4px 0">{_e(d0["summary"])}</p>'
             + _h("State now" + ("" if healthy else " (not fully clean)")) + _table(_evidence_rows(d1), ["Metric", "Now", "Baseline", "Note"])
             + ("" if healthy else f'<p style="font-size:13px;color:#b54708">The latest window still shows: {_e(d1["summary"])}</p>')
             + _h("How it recovered")
             + '<p style="font-size:13px">The advisor is read-only and does not apply fixes, and it cannot tell whether recovery came from a change you made or from demand easing. '
               'If you changed something, record it so the cause is documented.</p>'
             + _h("To reduce the chance of recurrence")
             + "".join(_option_html(o, i) for i, o in enumerate([o for o in opened["plan"]["options"] if o.get("recommended")] or opened["plan"]["options"][:1], 1))
             + _h("Where to look") + _links_html(links))
    text = [f"RECOVERED: {incident['subject']} after {dur}", f"Incident: {d0['label']} - {d0['summary']}", "", "STATE NOW"] \
        + [f"- {m}: {c} (baseline {b})" for m, c, b, _ in _evidence_rows(d1)] \
        + ["", "The advisor is read-only and does not apply fixes; it cannot tell whether recovery came from your change or from demand easing.", "", "WHERE TO LOOK"] \
        + [f"- {t}: {u}" for t, u in links] + ["", DISCLAIMER]
    return {"subject": subject_line("recovered", incident, d0) + f" after {dur}", "html": _page("recovered", f"Recovered after {dur}: {d0['label']}", inner), "text": "\n".join(text)}
