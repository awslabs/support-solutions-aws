#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Acceptance tests against a deployed Multi-Account Quota Agent stack.

The run creates four throw-away Cognito users (two viewers, an approver and a capped user), calls the API as
each of them, reads the audit table, the archive bucket, IAM, Bedrock and CloudTrail with the credentials you
run it with, and deletes what it created. It writes a JSON report and exits non-zero when any check fails.

What it changes in the stack's account, and removes again:
  - Cognito users (and one short-lived app client, only if the deployed client does not allow the admin flow)
  - a registered account for the same-account spoke demo role (multi_account group)
  - the demo spoke stack's ExternalId parameter (multi_account group; --no-update-spoke prevents it)
  - one SQS queue subscribed to the alert topic (fleet group)
  - throw-away workloads (workloads group), removed again; with --organization-id and the two flags that go with it, one registered
    organization and its imported accounts (organizations group), removed again with the accounts disabled. An organization that is
    already registered is not touched: the round trip is skipped for it
  - audit rows and session rows for the test users; audit rows are append-only by design and stay
Checks marked as spending model calls ask up to eight short chat questions and make two small probe calls. At the measured cost of the
default model, about 0.02 USD per question (docs/COST_ESTIMATE.md), that is roughly 0.2 USD at list price (Modelled); --no-model-calls
skips them.
"""

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import List, Optional

import boto3
from botocore.exceptions import ClientError

from qs_verify import checks_core, checks_tier2, checks_model, checks_r2  # noqa: F401  (importing registers the checks, in this order)
from qs_verify.audit import AuditProbe
from qs_verify.cognito import APPROVER_GROUP, VIEWER_GROUP, TestUsers
from qs_verify.context import Ctx, Settings, pick_spoke_role_arn
from qs_verify.framework import REGISTRY, build_report, exit_code, run_checks, select
from qs_verify.http import Api
from qs_verify.plan import render_plan

REQUIRED_OUTPUTS = ("ApiEndpoint", "UserPoolId", "UserPoolClientId", "AuditTableName", "StateTableName", "AgentFunctionName",
                    "EffectiveModelId", "EffectiveProactiveModelId")
USER_ROLES = {"viewer_a": VIEWER_GROUP, "viewer_b": VIEWER_GROUP, "approver": APPROVER_GROUP, "capped": VIEWER_GROUP}


def stack_outputs(cloudformation, stack: str) -> Optional[dict]:
    try:
        described = cloudformation.describe_stacks(StackName=stack)["Stacks"][0]
    except ClientError as err:
        if "does not exist" in str(err):
            return None
        raise
    return {o["OutputKey"]: o["OutputValue"] for o in described.get("Outputs", [])}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack", help="CloudFormation stack name of the deployment")
    parser.add_argument("--region", help="Region of the stack (required; the shell's AWS_REGION is not used)")
    parser.add_argument("--profile", help="AWS profile with permission to run the checks (see scripts/README.md)")
    parser.add_argument("--json", type=Path, dest="json_path", help="report path (default verify-report-<stack>.json)")
    parser.add_argument("--only", action="append", default=[], metavar="GROUP_OR_ID", help="run only these groups or checks")
    parser.add_argument("--skip", action="append", default=[], metavar="GROUP_OR_ID", help="skip these groups or checks")
    parser.add_argument("--list", action="store_true", help="list the checks and exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what the selected checks would call (routes, query parameters, body fields) and "
                             "verify it against the API, without any AWS or HTTP access")
    parser.add_argument("--no-model-calls", action="store_true", help="skip the checks that call the model")
    parser.add_argument("--strict", action="store_true", help="treat checks still pending at the end as failures")
    parser.add_argument("--spoke-stack", help="name of the same-account spoke demo stack (default <stack>-spoke-demo)")
    parser.add_argument("--spoke-role-arn", default="",
                        help="ARN of the same-account demo spoke role, when the outputs of the spoke demo stack do not hold exactly one; the role "
                             "must be in the hub account, because the multi_account checks register that account with it (check a spoke in "
                             "another account with Verify in the console)")
    parser.add_argument("--spoke-external-id", default=os.environ.get("QS_SPOKE_EXTERNAL_ID", ""),
                        help="external id the spoke demo stack was deployed with (CDK context spokeExternalId); the account is "
                             "registered with it (default: environment variable QS_SPOKE_EXTERNAL_ID)")
    parser.add_argument("--no-update-spoke", action="store_true", help="never update the spoke stack's ExternalId")
    parser.add_argument("--organization-id", default="", metavar="O-ID",
                        help="AWS organization id for the import round trip (needs --org-reader-role-arn and --org-external-id). The organization "
                             "must not be registered yet: the round trip registers it, imports its accounts and removes the registration "
                             "again; an organization that is already registered is skipped and left as it is")
    parser.add_argument("--org-reader-role-arn", default="", help="organization reader role in the management or delegated administrator account")
    parser.add_argument("--org-external-id", default=os.environ.get("QS_ORG_EXTERNAL_ID", ""),
                        help="organization-wide external id of that role, 16 to 64 characters (default: environment variable QS_ORG_EXTERNAL_ID)")
    parser.add_argument("--skip-organizations", action="store_true", help="skip the organizations group (the same as --skip organizations)")
    parser.add_argument("--test-alarm-notification", action="store_true",
                        help="force one alarm into ALARM (it notifies the subscribers of the alert topic) and check that CloudWatch records a successful action")
    parser.add_argument("--audit-wait", type=float, default=5.0, help="seconds an audit event may take to appear")
    parser.add_argument("--archive-wait", type=float, default=180.0, help="seconds to wait for the S3 archive object")
    parser.add_argument("--cloudtrail-wait", type=float, default=600.0, help="seconds to wait for the CloudTrail record")
    parser.add_argument("--fleet-wait", type=float, default=90.0, help="seconds to wait for a fleet scan")
    parser.add_argument("--workload-wait", type=float, default=180.0, help="seconds to wait for a scan to appear in a workload dashboard")
    parser.add_argument("--org-sync-wait", type=float, default=300.0, help="seconds an organization sync may take in the import round trip")
    parser.add_argument("--metrics-wait", type=float, default=300.0, help="seconds CloudWatch may take to list the Bedrock metrics of the model")
    return parser


def list_checks() -> int:
    for spec in REGISTRY:
        suffix = "  (calls the model)" if spec.spends_model else ""
        print(f"{spec.group:14} {spec.id:30} {spec.title}{suffix}")
    return 0


def organization_round_trip(args) -> str:
    """One line for the plan: whether the import round trip will run (the external id is never printed)."""
    given = [bool(args.organization_id), bool(args.org_reader_role_arn), bool(args.org_external_id)]
    if args.skip_organizations:
        return "skipped (--skip-organizations)"
    if all(given):
        return (f"will run for {args.organization_id} (skipped when it is already registered); "
                "the registration it makes is removed with its accounts disabled")
    return "skipped: needs --organization-id, --org-reader-role-arn and --org-external-id" if not any(given) else "incomplete: all three flags are needed"


def dry_run(args, specs) -> int:
    """The plan of this run, without touching AWS or the API. Non-zero when a check calls something the API does not have."""
    spoke_stack = args.spoke_stack or (f"{args.stack}-spoke-demo" if args.stack else "<stack>-spoke-demo")
    print(f"Dry run: nothing is read, created or called.\n"
          f"  stack       {args.stack or '<not given>'}\n  region      {args.region or '<not given>'}\n"
          f"  spoke stack {spoke_stack}\n"
          f"  external id {'given: the account is registered with it' if args.spoke_external_id else 'not given: the hub generates one and the spoke stack is updated with it'}\n"
          f"  model calls {'skipped' if args.no_model_calls else 'allowed'}\n"
          f"  organization round trip {organization_round_trip(args)}\n"
          "A real run creates four Cognito users, registers the demo account, subscribes one SQS queue to the alert topic, "
          "creates a few throw-away workloads and removes them again.\n")
    chosen = [s for s in specs if not (s.spends_model and args.no_model_calls)]
    plan, problems = render_plan(chosen)
    print(plan)
    skipped = [s.id for s in specs if s not in chosen]
    if skipped:
        print(f"\nSkipped because of --no-model-calls: {', '.join(skipped)}")
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    print(f"\n{len(chosen)} checks planned, {len(problems)} mismatches with the API.")
    return 2 if problems else 0


def finalize(ctx: Ctx, users: TestUsers) -> List[str]:
    """Undo what the run created, newest first, and report anything that could not be undone."""
    problems = []
    registered = ctx.state.get("registered")
    if registered and "approver" in users.users:
        try:
            ctx.api.call("DELETE", f"/accounts/{registered['account_id']}", ctx.token("approver"))
        except Exception as err:
            problems.append(f"registered account {registered['alias']} was not removed: {err}")
    for cleanup in reversed(ctx.cleanups):
        try:
            cleanup()
        except Exception as err:
            problems.append(f"cleanup failed: {err}")
    return problems + users.close()


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list:
        return list_checks()
    if not args.dry_run and (not args.stack or not args.region):
        print("error: --stack and --region are required", file=sys.stderr)
        return 2
    if args.skip_organizations:
        args.skip.append("organizations")
    given = [bool(args.organization_id), bool(args.org_reader_role_arn), bool(args.org_external_id)]
    if any(given) and not all(given) and not args.skip_organizations:
        print("error: --organization-id, --org-reader-role-arn and --org-external-id go together", file=sys.stderr)
        return 2
    try:
        specs = select(REGISTRY, args.only, args.skip)
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    if args.dry_run:
        return dry_run(args, specs)

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    cloudformation = session.client("cloudformation")
    outputs = stack_outputs(cloudformation, args.stack)
    if outputs is None:
        print(f"error: stack {args.stack} does not exist in {args.region}", file=sys.stderr)
        return 2
    missing = [k for k in REQUIRED_OUTPUTS if k not in outputs]
    if missing:
        print(f"error: stack {args.stack} lacks the outputs {', '.join(missing)}", file=sys.stderr)
        return 2

    spoke_stack = args.spoke_stack or f"{args.stack}-spoke-demo"
    spoke_outputs = stack_outputs(cloudformation, spoke_stack) or {}
    run_id = uuid.uuid4().hex[:8]
    settings = Settings(
        stack=args.stack, region=args.region, outputs=outputs, origin=outputs.get("FrontendUrl", "").rstrip("/"),
        hub_account_id=session.client("sts").get_caller_identity()["Account"], spoke_stack=spoke_stack,
        spoke_role_arn=pick_spoke_role_arn(spoke_outputs, args.spoke_role_arn) or "",
        audit_wait_s=args.audit_wait, archive_wait_s=args.archive_wait, cloudtrail_wait_s=args.cloudtrail_wait,
        fleet_wait_s=args.fleet_wait, update_spoke=not args.no_update_spoke, spoke_external_id=args.spoke_external_id,
        organization_id=args.organization_id, org_reader_role_arn=args.org_reader_role_arn, org_external_id=args.org_external_id,
        org_sync_wait_s=args.org_sync_wait, workload_wait_s=args.workload_wait, metrics_wait_s=args.metrics_wait, test_alarm_notification=args.test_alarm_notification,
    )
    users = TestUsers(session.client("cognito-idp"), outputs["UserPoolId"], outputs["UserPoolClientId"], run_id)
    ctx = Ctx(settings=settings, session=session, api=Api(outputs["ApiEndpoint"], settings.origin), users=users,
              audit=AuditProbe(session.resource("dynamodb"), outputs["AuditTableName"]), run_id=run_id)

    problems: List[str] = []
    try:
        for role, group in USER_ROLES.items():
            users.create(role, [group])
        print(f"Verifying stack {args.stack} in {args.region}: {len(specs)} checks, run {run_id}", flush=True)
        results = run_checks(specs, ctx, allow_model=not args.no_model_calls)
    finally:
        problems = finalize(ctx, users)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)

    report = build_report(results, {
        "stack": args.stack, "region": args.region, "run_id": run_id,
        "hub_account": "..." + settings.hub_account_id[-4:], "cleanup_problems": problems,
    })
    path = args.json_path or Path(f"verify-report-{args.stack}.json")
    path.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(f"\n{summary['pass']} passed, {summary['fail']} failed, {summary['skip']} skipped, "
          f"{summary['pending']} pending. Report: {path}")
    return exit_code(report, args.strict) or (3 if problems else 0)


if __name__ == "__main__":
    sys.exit(main())
