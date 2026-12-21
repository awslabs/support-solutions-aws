# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Operator CLI: register who receives reports, send a test email, run a diagnosis, read incidents.

Registering a recipient is an operator action (it needs IAM permissions on SES and SSM), so it lives here and
is intentionally not exposed through the MCP server."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

import boto3

from . import notify
from .config import Config, resolve_region

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _cfg(args):
    session = boto3.Session(region_name=resolve_region(args.region))
    prefix = args.prefix or os.environ.get("TAL_PREFIX", "tal-advisor")
    try:
        cfg = Config.load(session.client("ssm"), prefix)
    except session.client("ssm").exceptions.ParameterNotFound:
        raise SystemExit(f"No deployment of the advisor found for prefix '{prefix}' in Region '{session.region_name}'. "
                         "Pass --prefix and --region, or set TAL_PREFIX and AWS_REGION.")
    return boto3.Session(region_name=cfg.region), cfg


def add_recipient(session, cfg: Config, email: str, create_identity: bool = True) -> dict:
    if not _EMAIL.match(email):
        raise SystemExit(f"Not a valid email address: {email}")
    ssm = session.client("ssm")
    current = notify.get_recipients(ssm, cfg.recipients_param)
    notify.set_recipients(ssm, cfg.recipients_param, current + [email])
    status = "not requested"
    if create_identity:
        ses = session.client("sesv2")
        try:
            ses.create_email_identity(EmailIdentity=email)
            status = "verification email sent: the recipient must click the link before reports can be delivered (SES sandbox)"
        except ses.exceptions.AlreadyExistsException:
            verified = ses.get_email_identity(EmailIdentity=email).get("VerifiedForSendingStatus")
            status = "already verified" if verified else "identity exists but is not verified yet"
    return {"added": email, "ses": status, "recipients": sorted(set(current + [email]))}


def remove_recipient(session, cfg: Config, email: str) -> dict:
    ssm = session.client("ssm")
    current = notify.get_recipients(ssm, cfg.recipients_param)
    notify.set_recipients(ssm, cfg.recipients_param, [r for r in current if r != email])
    return {"removed": email, "recipients": [r for r in current if r != email]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tal-advisor", description="Troubleshooting Advisor for LLM Inference operator CLI")
    ap.add_argument("--prefix", help="deployment prefix (default: $TAL_PREFIX or tal-advisor)")
    ap.add_argument("--region")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recipients", help="manage who receives reports")
    rs = r.add_subparsers(dest="rcmd", required=True)
    rs.add_parser("list")
    a = rs.add_parser("add"); a.add_argument("email"); a.add_argument("--no-ses-identity", action="store_true", help="do not create an SES identity")
    d = rs.add_parser("remove"); d.add_argument("email")
    wl = sub.add_parser("workloads", help="list every workload watched in every account and Region")
    wl.add_argument("--owner"); wl.add_argument("--account"); wl.add_argument("--region", dest="wl_region"); wl.add_argument("--state"); wl.add_argument("--name")
    sub.add_parser("test-email", help="send a sample incident email to the registered recipients")
    dg = sub.add_parser("diagnose", help="diagnose a workload or model now"); dg.add_argument("--model"); dg.add_argument("--workload"); dg.add_argument("--account"); dg.add_argument("--target-region", dest="target_region"); dg.add_argument("--window", type=int, default=5); dg.add_argument("--format", choices=["text", "json"], default="text")
    ic = sub.add_parser("incidents", help="list recent incidents"); ic.add_argument("--limit", type=int, default=10)
    rp = sub.add_parser("report", help="print an incident report"); rp.add_argument("incident_id"); rp.add_argument("--stage", default="open"); rp.add_argument("--format", default="text")
    args = ap.parse_args(argv)
    session, cfg = _cfg(args)

    if args.cmd == "recipients":
        if args.rcmd == "list":
            out = {"recipients": notify.get_recipients(session.client("ssm"), cfg.recipients_param), "sender": cfg.sender}
        elif args.rcmd == "add":
            out = add_recipient(session, cfg, args.email, not args.no_ses_identity)
        else:
            out = remove_recipient(session, cfg, args.email)
        print(json.dumps(out, indent=2))
    elif args.cmd == "test-email":
        resp = session.client("lambda").invoke(FunctionName=f"{cfg.prefix}-handler", Payload=json.dumps({"action": "test_email"}).encode())
        print(resp["Payload"].read().decode())
    else:
        from .mcp_server.toolbox import ToolBox
        tb = ToolBox.from_aws(cfg.prefix, cfg.region)
        if args.cmd == "diagnose":
            res = tb.diagnose_now(args.model, args.window, args.workload, args.account, args.target_region)
            print(res["report_text"] if args.format == "text" and "report_text" in res else json.dumps(res, indent=2, default=str))
        elif args.cmd == "workloads":
            print(json.dumps(tb.list_workloads(args.owner, args.account, args.wl_region, args.state, args.name), indent=2))
        elif args.cmd == "incidents":
            print(json.dumps(tb.list_incidents(args.limit), indent=2))
        elif args.cmd == "report":
            res = tb.get_incident_report(args.incident_id, args.stage, args.format)
            print(res.get("content") or json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
