# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Acceptance checks for organizations, workloads and the scale prerequisites.

Every call goes through ``ctx.api.call`` with a literal method and a path that the planner can read, so ``--dry-run`` can prove that
the routes, query parameters and body fields used here exist in the API (see ``plan.py``).
"""

import json
import time
from typing import Any, Dict, List, Optional

from .checks_core import assert_events, expect_status
from .context import Ctx
from .evaluators import coverage_verdict
from .framework import CheckFailed, CheckPending, CheckSkipped, check, poll
from .http import extract_list, new_correlation_id
from .names import (ATTEMPT_ORGANIZATIONS_REGISTER, ATTEMPT_WORKLOADS_CREATE, ERROR_ORGANIZATIONS_DISABLED, ERROR_REQUEST_TOO_LARGE,
                    ERROR_REVISION_CONFLICT, ERROR_SCAN_ALREADY_REQUESTED, ERROR_WORKLOAD_NOT_FOUND, MAX_REQUEST_BODY_BYTES, SELECT_ALL,
                    SELECT_HUB, SPOKE_ROLE_NAME, WAF_BODY_DEFAULT_BYTES)

ORG_PROBE_ID = "o-aaaaaaaaaa"            # a well-formed organization id that no deployment registers
ORG_UNKNOWN_ID = "o-zzzzzzzzzz"
PLACEHOLDER_ACCOUNT = "111122223333"
WORKLOAD_UNKNOWN_ID = "nope-0000"
FULL_SCAN_REUSE_S = 100.0                # the request lock of a scan lasts 120 s; a scan started by this run is reused inside it
DASHBOARD_COUNTS = ("critical", "warning", "watch", "inspected", "trackable", "measured", "metric_queries")
SYNC_DONE = ("ok", "partial")


# --- helpers -------------------------------------------------------------------------------------------------------

def comparable(body: Any) -> Any:
    """A response body without the per-request correlation id, for comparing two answers."""
    if isinstance(body, dict):
        return {k: v for k, v in body.items() if k != "correlation_id"}
    return body


def stack_parameters(ctx: Ctx) -> Dict[str, str]:
    """The parameters of the hub stack as {key: value}; empty when the operator may not read them."""
    cached = ctx.state.get("stack_parameters")
    if cached is None:
        try:
            described = ctx.client("cloudformation").describe_stacks(StackName=ctx.settings.stack)["Stacks"][0]
            cached = {p["ParameterKey"]: p.get("ParameterValue", "") for p in described.get("Parameters", [])}
        except Exception:
            cached = {}
        ctx.state["stack_parameters"] = cached
    return cached


def agent_environment(ctx: Ctx) -> Dict[str, str]:
    return ctx.lambda_config().get("Environment", {}).get("Variables", {})


def error_code(response) -> str:
    body = response.body if isinstance(response.body, dict) else {}
    return str(body.get("error", ""))


# =================================================================================================================
# organizations
# =================================================================================================================

@check("organizations", "organizations_authz", "a viewer cannot register an organization (403, audited) and an anonymous caller gets 401")
def organizations_authz(ctx: Ctx):
    cid = new_correlation_id()
    body = {"alias": "verify", "discovery_account_id": PLACEHOLDER_ACCOUNT, "include_ou_ids": [SELECT_ALL], "exclude_ou_ids": [],
            "exclude_account_ids": [], "include_management_account": False}
    denied = ctx.api.call("PUT", f"/organizations/{ORG_PROBE_ID}", ctx.token("viewer_a"), body, correlation_id=cid)
    expect_status(denied, 403, what="a viewer registers an organization")
    assert_events(ctx, {"correlation_id": cid, "sub": ctx.user("viewer_a").sub}, {"auth.denied": "denied"})
    event = ctx.audit.wait_for(cid, "auth.denied", 1) or {}
    attempted = (event.get("details") or {}).get("attempted")
    if attempted != ATTEMPT_ORGANIZATIONS_REGISTER:
        raise CheckFailed(f"auth.denied records attempted={attempted!r}, expected {ATTEMPT_ORGANIZATIONS_REGISTER!r}")
    anonymous = ctx.api.call("PUT", f"/organizations/{ORG_PROBE_ID}", None, body)
    expect_status(anonymous, 401, what="an anonymous caller registers an organization")
    return {"detail": "viewer refused with 403 and auth.denied (organizations.register); anonymous refused with 401"}


@check("organizations", "organizations_disabled_or_empty", "with AllowedOrganizationIds empty every organization write is 409; otherwise the list is readable")
def organizations_disabled_or_empty(ctx: Ctx):
    allowed = agent_environment(ctx).get("ALLOWED_ORGANIZATION_IDS", "").strip()
    listing = ctx.api.call("GET", "/organizations", ctx.token("approver"))
    expect_status(listing, 200, what="GET /organizations as an approver")
    body = listing.body if isinstance(listing.body, dict) else {}
    if not isinstance(body.get("organizations"), list):
        raise CheckFailed("GET /organizations does not return an organizations list", {"keys": sorted(body)})
    if allowed:
        if body.get("enabled") is not True:
            raise CheckFailed("AllowedOrganizationIds is set but GET /organizations says enabled is not true")
        return {"detail": f"organizations are enabled for {len(allowed.split(','))} listed id(s); the list is readable "
                          f"({len(body['organizations'])} registered)"}
    if body.get("enabled") is not False or body["organizations"]:
        raise CheckFailed("AllowedOrganizationIds is empty, so GET /organizations must be an empty list with enabled=false", {"body": body})
    cid = new_correlation_id()
    put = ctx.api.call("PUT", f"/organizations/{ORG_PROBE_ID}", ctx.token("approver"), {
        "alias": "verify", "discovery_account_id": PLACEHOLDER_ACCOUNT, "include_ou_ids": [SELECT_ALL], "exclude_ou_ids": [],
        "exclude_account_ids": [], "include_management_account": False}, correlation_id=cid)
    expect_status(put, 409, what="an approver registers an organization while the list is empty")
    if error_code(put) != ERROR_ORGANIZATIONS_DISABLED:
        raise CheckFailed(f"409 carries error={error_code(put)!r}, expected {ERROR_ORGANIZATIONS_DISABLED!r}", {"body": put.body})
    return {"detail": "organization onboarding is off (AllowedOrganizationIds is empty): approver PUT is 409 organizations_disabled"}


def known_organizations(ctx: Ctx) -> List[Dict[str, Any]]:
    listing = ctx.api.call("GET", "/organizations", ctx.token("approver"))
    expect_status(listing, 200, what="GET /organizations as an approver")
    return [o for o in extract_list(listing.body, "organizations") if isinstance(o, dict)]


@check("organizations", "organizations_isolation", "a viewer sees no organization: empty list, the uniform 404, and no foreign alias or id anywhere")
def organizations_isolation(ctx: Ctx):
    organizations = known_organizations(ctx)
    ids = [o["org_id"] for o in organizations if o.get("org_id")]

    listing = ctx.api.call("GET", "/organizations", ctx.token("viewer_a"))
    expect_status(listing, 200, what="GET /organizations as a viewer")
    if extract_list(listing.body, "organizations"):
        raise CheckFailed("a viewer receives organizations from GET /organizations")
    summary = ctx.api.call("GET", "/accounts/summary", ctx.token("viewer_a"))
    expect_status(summary, 200, what="GET /accounts/summary as a viewer")

    unknown = ctx.api.call("GET", f"/organizations/{ORG_UNKNOWN_ID}", ctx.token("viewer_a"))
    unknown_tree = ctx.api.call("GET", f"/organizations/{ORG_UNKNOWN_ID}/ous", ctx.token("viewer_a"))
    expect_status(unknown, 404, what="a viewer reads an unknown organization")
    expect_status(unknown_tree, 404, what="a viewer reads the OU tree of an unknown organization")
    for org_id in ids[:3]:
        detail = ctx.api.call("GET", f"/organizations/{org_id}", ctx.token("viewer_a"))
        expect_status(detail, 404, what="a viewer reads a registered organization")
        if comparable(detail.body) != comparable(unknown.body):
            raise CheckFailed("a registered organization and an unknown one are answered differently for a viewer (GET /organizations/{id})",
                              {"registered": comparable(detail.body), "unknown": comparable(unknown.body)})
        tree = ctx.api.call("GET", f"/organizations/{org_id}/ous", ctx.token("viewer_a"))
        expect_status(tree, 404, what="a viewer reads the OU tree of a registered organization")
        if comparable(tree.body) != comparable(unknown_tree.body):
            raise CheckFailed("the OU tree of a registered organization is answered differently from an unknown one for a viewer")

    # Organizations that a viewer may legitimately meet are those with a member the viewer can use. Everything else must not leak.
    visible = {o.get("org_id") for o in extract_list(summary.body, "organizations") if isinstance(o, dict)}
    foreign = [o for o in organizations if o.get("org_id") not in visible]
    secrets = [v for o in foreign for v in (o.get("org_id"), o.get("alias"))]
    for label, response in (("GET /organizations", listing), ("GET /accounts/summary", summary)):
        for secret in secrets:
            if secret and secret in response.text:
                raise CheckFailed(f"{label} for a viewer contains {secret!r}, which belongs to an organization the viewer cannot use")
    for org_id in sorted(v for v in visible if v):
        members = ctx.api.call("GET", "/accounts", ctx.token("viewer_a"), params={"org_id": org_id, "limit": "1"})
        expect_status(members, 200, what="GET /accounts?org_id= as a viewer")
        if not (members.body or {}).get("total"):
            raise CheckFailed("GET /accounts/summary lists an organization of which the viewer can use no member", {"org_id": org_id})
    return {"detail": f"empty list and uniform 404 for a viewer ({len(ids)} registered organization(s) checked); no foreign alias or id in any body"}


def unlisted_account_id(listed: List[str]) -> str:
    """An account id that is not in ``listed``: a repeated digit, so that it is obviously a placeholder."""
    return next(str(digit) * 12 for digit in range(9, 0, -1) if str(digit) * 12 not in listed)


@check("organizations", "spoke_allow_list_is_iam_enforced", "AllowedSpokeAccountIds: IAM denies an unlisted account, or the registry enforces it and the check says so")
def spoke_allow_list_is_iam_enforced(ctx: Ctx):
    parameters = stack_parameters(ctx)
    environment = agent_environment(ctx)
    listed = [i for i in (parameters.get("AllowedSpokeAccountIds") or environment.get("ALLOWED_SPOKE_ACCOUNT_IDS", "")).split(",") if i]
    organizations = (parameters.get("AllowedOrganizationIds") or environment.get("ALLOWED_ORGANIZATION_IDS", "")).strip()
    if not listed:
        raise CheckSkipped("AllowedSpokeAccountIds is empty: the spoke role name is allowed in any account")
    if organizations:
        return {"detail": "not enforced by IAM: the registry enforces the list (docs/SECURITY_SCOPE.md); organizations are listed, "
                          "so the hub roles may assume the spoke role name in any account", "enforced_by": "registry"}
    role_name = environment.get("SPOKE_ROLE_NAME", SPOKE_ROLE_NAME)
    foreign = unlisted_account_id(listed)
    iam = ctx.client("iam")
    problems = []
    roles = [("agent role", ctx.lambda_config()["Role"])]
    scanner = ctx.settings.outputs.get("FleetScannerFunctionName")
    if scanner:
        roles.append(("scanner role", ctx.client("lambda").get_function_configuration(FunctionName=scanner)["Role"]))
    for label, role_arn in roles:
        for account, expected in ((listed[0], "allowed"), (foreign, "implicitDeny")):
            result = iam.simulate_principal_policy(
                PolicySourceArn=role_arn, ActionNames=["sts:AssumeRole"],
                ResourceArns=[f"arn:aws:iam::{account}:role/{role_name}"])["EvaluationResults"][0]["EvalDecision"]
            if result != expected:
                problems.append(f"{label}: sts:AssumeRole on {'a listed' if expected == 'allowed' else 'an unlisted'} account is {result}, expected {expected}")
    if problems:
        raise CheckFailed("; ".join(problems))
    return {"detail": "IAM allows sts:AssumeRole on the listed account ids only", "enforced_by": "iam"}


@check("organizations", "import_roundtrip", "register an organization, count its accounts (dry run), import them, and remove the registration")
def import_roundtrip(ctx: Ctx):
    settings = ctx.settings
    if not (settings.organization_id and settings.org_reader_role_arn and settings.org_external_id):
        raise CheckSkipped("needs --organization-id, --org-reader-role-arn and --org-external-id")
    org_id = settings.organization_id
    token = ctx.token("approver")
    # The round trip replaces the configuration, imports the accounts and, at the end, removes the registration with its accounts
    # disabled. It must never do that to an organization that someone registered on purpose.
    existing = ctx.api.call("GET", f"/organizations/{org_id}", token)
    if existing.status == 200:
        raise CheckSkipped(f"{org_id} is already registered in this stack. The round trip would replace its configuration, import its "
                           "accounts and remove the registration with its accounts disabled, so it was not started and the registration "
                           "is unchanged. To run it, use an organization that is not registered yet")
    expect_status(existing, 404, what=f"look for an existing registration of {org_id}")
    discovery_account = settings.org_reader_role_arn.split(":")[4] if settings.org_reader_role_arn.count(":") >= 5 else ""
    created = ctx.api.call("PUT", f"/organizations/{org_id}", token, {
        "alias": f"verify-{ctx.run_id}", "discovery_account_id": discovery_account, "discovery_role_arn": settings.org_reader_role_arn,
        "include_ou_ids": [SELECT_ALL], "exclude_ou_ids": [], "exclude_account_ids": [], "include_management_account": False,
        "default_regions": [settings.region], "default_allowed_groups": [], "sync_enabled": True, "external_id": settings.org_external_id},
        correlation_id=new_correlation_id())
    expect_status(created, 200, what="register the organization")
    try:
        verify = (created.body or {}).get("verify") or {}
        if verify.get("ok") is not True:
            raise CheckFailed("the organization reader role could not be verified: " + str(verify.get("error") or "no reason given"),
                              {"error_code": verify.get("error_code")})

        def sync(options_import: bool):
            before = ((ctx.api.call("GET", f"/organizations/{org_id}", token).body or {}).get("organization") or {}).get("sync") or {}
            started = ctx.api.call("POST", f"/organizations/{org_id}/sync", token, {"import": options_import},
                                   correlation_id=new_correlation_id())
            expect_status(started, 202, what=f"start a {'sync with import' if options_import else 'dry-run sync'}")
            sync_id = (started.body or {}).get("sync_id")

            def finished():
                reply = ctx.api.call("GET", f"/organizations/{org_id}", token)
                current = ((reply.body or {}).get("organization") or {}).get("sync") or {}
                done = current.get("status") in SYNC_DONE and current.get("sync_id") == sync_id and current.get("finished_at") != before.get("finished_at")
                return current if done else None

            result = poll(finished, settings.org_sync_wait_s, interval_s=5)
            if not result:
                raise CheckFailed(f"the sync did not finish within {settings.org_sync_wait_s:.0f}s", {"sync_id": sync_id})
            return result

        dry = sync(False)
        if dry.get("dry_run") is not True:
            raise CheckFailed("the first sync of a new organization must be a dry run (import_confirmed is false)", {"sync": dry})
        imported = sync(True)
        if imported.get("dry_run") is True:
            raise CheckFailed("the sync that carried import=true was still a dry run", {"sync": imported})
        organization = (ctx.api.call("GET", f"/organizations/{org_id}", token).body or {}).get("organization") or {}
        members = ctx.api.call("GET", "/accounts", token, params={"org_id": org_id, "source": "org", "limit": "1"})
        expect_status(members, 200, what="GET /accounts for the imported members")
        counted = (organization.get("counts") or {}).get("imported")
        total = (members.body or {}).get("total")
        if counted != total:
            raise CheckFailed(f"counts.imported is {counted!r} but GET /accounts lists {total!r} members of the organization")
        return {"detail": f"dry run found {(dry or {}).get('status')}, import finished {imported.get('status')}; {total} accounts imported", "imported": total}
    finally:
        ctx.api.call("DELETE", f"/organizations/{org_id}", token, params={"members": "disable"}, correlation_id=new_correlation_id())


# =================================================================================================================
# workloads
# =================================================================================================================

def create_workload(ctx: Ctx, suffix: str, allowed_groups: Optional[List[str]] = None) -> str:
    """Create a throw-away workload (the hub account, the lambda service, scheduled scans off) and register its removal."""
    body = {"name": f"verify-{ctx.run_id}-{suffix}", "description": "Created by the acceptance run; removed when it ends.",
            "services": ["lambda"], "accounts": [SELECT_HUB], "regions": [], "allowed_groups": allowed_groups or [],
            "watch_threshold_pct": 60, "scan_enabled": False}
    response = ctx.api.call("POST", "/workloads", ctx.token("approver"), body, correlation_id=new_correlation_id())
    expect_status(response, 201, what="create a workload")
    workload_id = ((response.body or {}).get("workload") or {}).get("workload_id")
    if not workload_id:
        raise CheckFailed("the create answer carries no workload.workload_id", {"keys": sorted(response.body or {})})

    def remove():
        ctx.api.call("DELETE", f"/workloads/{workload_id}", ctx.token("approver"))

    ctx.cleanups.append(remove)
    return workload_id


@check("workloads", "crud_and_audit", "an approver creates, updates (stale revision refused) and deletes a workload, each audited")
def crud_and_audit(ctx: Ctx):
    token, sub = ctx.token("approver"), ctx.user("approver").sub
    created_cid, updated_cid, deleted_cid = new_correlation_id(), new_correlation_id(), new_correlation_id()
    created = ctx.api.call("POST", "/workloads", token, {
        "name": f"verify-{ctx.run_id}-crud", "description": "Created by the acceptance run.", "services": ["lambda"],
        "accounts": [SELECT_HUB], "regions": [], "allowed_groups": [], "watch_threshold_pct": 60, "scan_enabled": False},
        correlation_id=created_cid)
    expect_status(created, 201, what="create a workload")
    workload = (created.body or {}).get("workload") or {}
    workload_id = workload.get("workload_id")
    if not workload_id or workload.get("revision") != 1 or "warnings" not in (created.body or {}):
        raise CheckFailed("the create answer lacks workload_id, revision 1 or warnings", {"workload": workload})

    def remove():
        ctx.api.call("DELETE", f"/workloads/{workload_id}", token)

    ctx.cleanups.append(remove)
    listed = ctx.api.call("GET", "/workloads", token)
    expect_status(listed, 200, what="list workloads")
    if workload_id not in [w.get("workload_id") for w in extract_list(listed.body, "workloads")]:
        raise CheckFailed("the new workload is not in GET /workloads")
    updated = ctx.api.call("PUT", f"/workloads/{workload_id}", token, {
        "name": f"verify-{ctx.run_id}-crud", "description": "Updated by the acceptance run.", "services": ["lambda"],
        "accounts": [SELECT_HUB], "regions": [], "allowed_groups": [], "watch_threshold_pct": 60, "scan_enabled": False, "revision": 1},
        correlation_id=updated_cid)
    expect_status(updated, 200, what="update the workload")
    if ((updated.body or {}).get("workload") or {}).get("revision") != 2:
        raise CheckFailed("the revision did not become 2 after the first update")
    stale = ctx.api.call("PUT", f"/workloads/{workload_id}", token, {
        "name": f"verify-{ctx.run_id}-crud", "description": "A write with an old revision.", "services": ["lambda"],
        "accounts": [SELECT_HUB], "regions": [], "allowed_groups": [], "watch_threshold_pct": 60, "scan_enabled": False, "revision": 1})
    expect_status(stale, 409, what="update with a stale revision")
    if error_code(stale) != ERROR_REVISION_CONFLICT or (stale.body or {}).get("current_revision") != 2:
        raise CheckFailed("the stale update did not answer revision_conflict with current_revision 2", {"body": stale.body})
    deleted = ctx.api.call("DELETE", f"/workloads/{workload_id}", token, correlation_id=deleted_cid)
    expect_status(deleted, 200, what="delete the workload")
    if (deleted.body or {}).get("removed") is not True:
        raise CheckFailed("the delete answer does not say removed=true", {"body": deleted.body})
    ctx.cleanups.remove(remove)
    for action, cid in (("workloads.created", created_cid), ("workloads.updated", updated_cid), ("workloads.deleted", deleted_cid)):
        assert_events(ctx, {"correlation_id": cid, "sub": sub}, {action: "success"})
    return {"detail": "created, listed, updated, stale update refused with revision_conflict, deleted; three audit events present"}


@check("workloads", "viewer_read_only", "a viewer cannot create a workload (403, audited)")
def viewer_read_only(ctx: Ctx):
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/workloads", ctx.token("viewer_a"), {
        "name": f"verify-{ctx.run_id}-viewer", "services": ["lambda"], "accounts": [SELECT_HUB]}, correlation_id=cid)
    expect_status(response, 403, what="a viewer creates a workload")
    assert_events(ctx, {"correlation_id": cid, "sub": ctx.user("viewer_a").sub}, {"auth.denied": "denied"})
    attempted = ((ctx.audit.wait_for(cid, "auth.denied", 1) or {}).get("details") or {}).get("attempted")
    if attempted != ATTEMPT_WORKLOADS_CREATE:
        raise CheckFailed(f"auth.denied records attempted={attempted!r}, expected {ATTEMPT_WORKLOADS_CREATE!r}")
    return {"detail": "viewer refused with 403 and auth.denied (workloads.create)"}


def large_workload_body(run_id: str) -> Dict[str, Any]:
    """A valid workload of about 10 KB: 120 organization-unit selectors of 65 characters and 40 service codes, as a large estate
    would send. No selector matches an account, so the create answer carries warnings and the workload scans nothing."""
    selectors = [f"o-qsverify{index:04d}{'a' * 18}/ou-ab12-{index:04d}{'b' * 20}" for index in range(120)]
    services = [f"qsverify-service-{index:03d}" for index in range(40)]
    return {"name": f"verify-{run_id}-body", "description": ("Created by the acceptance run to send a large body. " * 8)[:300],
            "services": services, "accounts": selectors, "regions": ["us-east-1"], "allowed_groups": [], "watch_threshold_pct": 60,
            "scan_enabled": False}


@check("workloads", "request_body_limits", "a workload body of about 10 KB is accepted and a body above 128 KiB is refused with 413")
def request_body_limits(ctx: Ctx):
    token = ctx.token("approver")
    large = large_workload_body(ctx.run_id)
    size = len(json.dumps(large).encode("utf-8"))
    if not WAF_BODY_DEFAULT_BYTES < size < MAX_REQUEST_BODY_BYTES:
        raise CheckFailed(f"the check builds a body of {size} bytes, which must lie between {WAF_BODY_DEFAULT_BYTES} and {MAX_REQUEST_BODY_BYTES}")
    created = ctx.api.call("POST", "/workloads", token, large, correlation_id=new_correlation_id())
    if created.status == 403:
        raise CheckFailed(f"a workload body of {size} bytes was refused with HTTP 403: the web ACL blocks bodies above "
                          f"{WAF_BODY_DEFAULT_BYTES} bytes, but its body-size rule should only count them", {"body": created.text[:200]})

    def remove_if_created(response) -> None:
        workload_id = ((response.body or {}).get("workload") or {}).get("workload_id") if isinstance(response.body, dict) else None
        if workload_id:
            ctx.cleanups.append(lambda: ctx.api.call("DELETE", f"/workloads/{workload_id}", token))

    remove_if_created(created)
    expect_status(created, 201, what=f"create a workload with a {size}-byte body")
    huge = {"name": f"verify-{ctx.run_id}-huge", "description": "x" * (MAX_REQUEST_BODY_BYTES + 1024)}
    refused = ctx.api.call("POST", "/workloads", token, huge, correlation_id=new_correlation_id())
    remove_if_created(refused)             # a stack without the cap could store it: never leave it behind
    expect_status(refused, 413, what="send a body above 128 KiB")
    answer = refused.body if isinstance(refused.body, dict) else {}
    if answer.get("error") != ERROR_REQUEST_TOO_LARGE or answer.get("max_bytes") != MAX_REQUEST_BODY_BYTES:
        raise CheckFailed(f"the 413 answer is not request_too_large with max_bytes {MAX_REQUEST_BODY_BYTES}", {"body": refused.text[:200]})
    return {"detail": f"a {size}-byte workload was created; a body above {MAX_REQUEST_BODY_BYTES} bytes answered 413 request_too_large"}


@check("workloads", "visibility", "a viewer lists only the workloads permitted to them; a hidden workload and an unknown id give the same 404")
def workload_visibility(ctx: Ctx):
    open_id = create_workload(ctx, "open")
    hidden_id = create_workload(ctx, "hidden", [f"qs-verify-nobody-{ctx.run_id}"])
    listing = ctx.api.call("GET", "/workloads", ctx.token("viewer_a"))
    expect_status(listing, 200, what="GET /workloads as a viewer")
    seen = [w.get("workload_id") for w in extract_list(listing.body, "workloads")]
    if hidden_id in seen:
        raise CheckFailed("a viewer outside allowed_groups lists the hidden workload")
    if open_id not in seen or "all" not in seen:
        raise CheckFailed("a viewer does not list the open workload or the All accounts workload", {"seen": seen})
    hidden = ctx.api.call("GET", f"/workloads/{hidden_id}/dashboard", ctx.token("viewer_a"))
    unknown = ctx.api.call("GET", f"/workloads/{WORKLOAD_UNKNOWN_ID}/dashboard", ctx.token("viewer_a"))
    expect_status(hidden, 404, what="a viewer reads the dashboard of a hidden workload")
    expect_status(unknown, 404, what="a viewer reads the dashboard of an unknown workload")
    if error_code(hidden) != ERROR_WORKLOAD_NOT_FOUND or comparable(hidden.body) != comparable(unknown.body):
        raise CheckFailed("a hidden workload and an unknown one are answered differently", {"hidden": comparable(hidden.body), "unknown": comparable(unknown.body)})
    control = ctx.api.call("GET", f"/workloads/{hidden_id}/dashboard", ctx.token("approver"))
    expect_status(control, 200, what="an approver reads the hidden workload (control)")
    return {"detail": "the viewer lists the open workload only; hidden equals unknown (identical 404); an approver reads both"}


def dashboard_snapshot(ctx: Ctx, workload_id: str, scan_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The dashboard snapshot of a workload once it belongs to ``scan_id`` (any non-null snapshot when ``scan_id`` is None)."""
    reply = ctx.api.call("GET", f"/workloads/{workload_id}/dashboard", ctx.token("approver"))
    if reply.status != 200:
        return None
    snapshot = (reply.body or {}).get("snapshot")
    if isinstance(snapshot, dict) and (scan_id is None or snapshot.get("scan_id") == scan_id):
        return snapshot
    return None


@check("workloads", "scan_now_snapshot", "Scan now on a workload writes a snapshot that the dashboard shows, with the seven counts and coverage")
def scan_now_snapshot(ctx: Ctx):
    workload_id = create_workload(ctx, "scan")
    cid = new_correlation_id()
    started = ctx.api.call("POST", "/fleet/scan", ctx.token("approver"), {"workload_id": workload_id}, correlation_id=cid)
    if started.status == 409:
        raise CheckFailed("a scan of this workload was requested a moment ago (409 scan_already_requested); rerun in two minutes")
    expect_status(started, 200, 202, what="Scan now on a workload")
    scan_id = started.correlation_body or cid
    snapshot = poll(lambda: dashboard_snapshot(ctx, workload_id, scan_id), ctx.settings.workload_wait_s, interval_s=5)
    if not snapshot:
        raise CheckFailed(f"the dashboard shows no snapshot of scan {scan_id} within {ctx.settings.workload_wait_s:.0f}s "
                          "(a scan that overlapped a running one is skipped; rerun when no scan is running)")
    counts = snapshot.get("counts") or {}
    missing = [c for c in DASHBOARD_COUNTS if not isinstance(counts.get(c), int)]
    if missing:
        raise CheckFailed("the snapshot lacks the counts " + ", ".join(missing), {"counts": counts})
    if counts["measured"] > counts["inspected"]:
        raise CheckFailed(f"measured ({counts['measured']}) exceeds inspected ({counts['inspected']})")
    if not isinstance(snapshot.get("coverage"), dict):
        raise CheckFailed("the snapshot has no coverage block")
    return {"detail": f"snapshot of scan {scan_id[:8]}: {counts['inspected']} inspected, {counts['measured']} measured, "
                      f"{counts['trackable']} trackable, health {snapshot.get('health')}", "counts": counts}


def full_scan(ctx: Ctx) -> Dict[str, Any]:
    """Start one full-union scan, or reuse the one this run started less than 100 s ago (the request lock lasts 120 s).

    ``correlation_id`` is None when somebody else holds the request lock: the scan is running but its id is unknown.
    """
    known = ctx.state.get("full_scan")
    if known and time.monotonic() - known["at"] < FULL_SCAN_REUSE_S:
        return known
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/fleet/scan", ctx.token("approver"), {}, correlation_id=cid)
    if response.status == 409 and error_code(response) == ERROR_SCAN_ALREADY_REQUESTED:
        return {"correlation_id": None, "at": time.monotonic()}
    expect_status(response, 200, 202, what="POST /fleet/scan")
    ctx.state["full_scan"] = {"correlation_id": response.correlation_body or cid, "at": time.monotonic()}
    return ctx.state["full_scan"]


@check("workloads", "all_workload_snapshot", "after a full scan the All accounts workload has a snapshot, so the Dashboard has server data")
def all_workload_snapshot(ctx: Ctx):
    scan_id = full_scan(ctx)["correlation_id"]
    snapshot = poll(lambda: dashboard_snapshot(ctx, "all", scan_id), ctx.settings.workload_wait_s, interval_s=5)
    if not snapshot:
        raise CheckFailed(f"GET /workloads/all/dashboard shows no snapshot{' of scan ' + scan_id if scan_id else ''} "
                          f"within {ctx.settings.workload_wait_s:.0f}s")
    return {"detail": "GET /workloads/all/dashboard returns a snapshot (it survives a reload)", "scan_id": snapshot.get("scan_id")}


@check("workloads", "chat_scoped", "a chat question scoped to a workload is answered and its audit record names the workload", spends_model=True)
def chat_scoped(ctx: Ctx):
    workload_id = create_workload(ctx, "chat")
    cid = new_correlation_id()
    response = ctx.api.call("POST", "/query", ctx.token("approver"), {
        "message": "Give me a one sentence summary of the quota health of this workload.", "workload_id": workload_id},
        correlation_id=cid)
    expect_status(response, 200, what="a chat question scoped to a workload")
    event = ctx.audit.wait_for(cid, "chat.query", ctx.settings.audit_wait_s)
    if not event:
        raise CheckFailed("no chat.query audit event for the scoped question")
    recorded = (event.get("details") or {}).get("workload_id")
    if recorded != workload_id:
        raise CheckFailed(f"chat.query details.workload_id is {recorded!r}, expected {workload_id!r}")
    return {"detail": "scoped question answered; chat.query audit names the workload"}


# =================================================================================================================
# scale
# =================================================================================================================

@check("scale", "accounts_paging", "GET /accounts is paged: a total, a next_token and a second page that differs")
def accounts_paging(ctx: Ctx):
    first = ctx.api.call("GET", "/accounts", ctx.token("approver"), params={"limit": "1"})
    expect_status(first, 200, what="GET /accounts?limit=1")
    body = first.body if isinstance(first.body, dict) else {}
    total = body.get("total")
    if not isinstance(total, int) or len(extract_list(body, "accounts")) != 1:
        raise CheckFailed("GET /accounts?limit=1 must return one account and an integer total", {"keys": sorted(body)})
    if total < 2:
        return {"detail": f"{total} account(s): paging cannot be exercised with fewer than two"}
    token = body.get("next_token")
    if not token:
        raise CheckFailed("total is at least 2 but the first page has no next_token")
    second = ctx.api.call("GET", "/accounts", ctx.token("approver"), params={"limit": "1", "next_token": token})
    expect_status(second, 200, what="GET /accounts with next_token")
    ids = [extract_list(first.body, "accounts")[0].get("account_id"), (extract_list(second.body, "accounts") or [{}])[0].get("account_id")]
    if not ids[1] or ids[0] == ids[1]:
        raise CheckFailed("the second page repeats the first account or is empty", {"ids": ids})
    return {"detail": f"{total} accounts; two pages of one are distinct"}


@check("scale", "selection_beyond_25", "a pipeline over all accessible accounts is not refused with the old 25-entry limit and reports a cut selection at the top level")
def selection_beyond_25(ctx: Ctx):
    response = ctx.api.call("POST", "/pipeline", ctx.token("approver"), {"services": ["lambda"], "threshold_pct": 0, "accounts": [SELECT_ALL]},
                            correlation_id=new_correlation_id())
    text = response.text.lower()
    if response.status == 400 and ("25" in text or "at most" in text):
        raise CheckFailed("POST /pipeline with accounts=['*'] is refused with the old limit", {"body": response.text[:300]})
    problem = coverage_verdict(response.status, response.elapsed_s, response.body, 25.0)
    if problem:
        raise CheckFailed(problem, {"status": response.status})
    body = response.body if isinstance(response.body, dict) else {}
    selection = body.get("selection")
    if selection is None and "selection" in (body.get("config") or {}):
        raise CheckFailed("the selection block is inside config; it belongs at the top level of the answer, where the console reads it")
    note = ""
    if selection is not None:
        if not isinstance(selection, dict) or {"matched", "used", "truncated"} - set(selection):
            raise CheckFailed("the selection block lacks matched, used or truncated", {"selection": selection})
        note = f"; the selection matched {selection['matched']} accounts and used {selection['used']}"
    return {"detail": f"accounts=['*'] answered HTTP {response.status} in {response.elapsed_s:.1f}s{note}"}


@check("scale", "scan_truncation_visible", "a full scan records truncated, targets_skipped and next_cursor in its audit record")
def scan_truncation_visible(ctx: Ctx):
    scan_id = full_scan(ctx)["correlation_id"]
    if not scan_id:
        raise CheckPending("a full scan was requested within the last two minutes by another caller; rerun this check")
    completed = ctx.audit.wait_for(scan_id, "fleet.scan_completed", ctx.settings.fleet_wait_s)
    if not completed:
        raise CheckFailed(f"no fleet.scan_completed audit event within {ctx.settings.fleet_wait_s:.0f}s")
    details = completed.get("details") or {}
    missing = [k for k in ("truncated", "targets_skipped", "next_cursor") if k not in details]
    if missing:
        raise CheckFailed("fleet.scan_completed lacks " + ", ".join(f"details.{k}" for k in missing), {"keys": sorted(details)})
    return {"detail": f"truncated={details['truncated']}, targets_skipped={details['targets_skipped']}, next_cursor recorded",
            "truncated": details["truncated"]}
