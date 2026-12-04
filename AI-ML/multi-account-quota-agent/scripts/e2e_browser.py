#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Browser walk-through of the Multi-Account Quota Agent UI (optional; needs Playwright).

Signs in through the Cognito hosted UI as throw-away users it creates and deletes (a viewer and an approver), runs a
pipeline, asks a chat question, reloads the Runs page to prove runs survive a reload, expires the stored token to prove
the UI recovers on its own, then walks the workloads: a viewer sees the page and no Create button, an approver creates a
workload and scans it, and its dashboard survives a reload (nine steps in all). The workload it creates is removed again
through the API. One chat question costs a few US cents at list price.

    pip install playwright && playwright install chromium
    python scripts/e2e_browser.py --stack service-quota-agent --region us-east-1 [--headed]

The page texts and roles below follow the Cloudscape UI in frontend/src. If you rename a button, change the
constants here. The workload labels follow docs/WORKLOADS.md (Console labels).
"""

import argparse
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SIGN_IN_BUTTON = "Sign in"
NAV_PIPELINE, NAV_CHAT, NAV_RUNS, NAV_WORKLOADS = "Pipeline", "Chat", "Runs", "Workloads"
RUN_BUTTON = "Run pipeline"
WORKLOADS_HEADING = "Workloads"
CREATE_WORKLOAD_BUTTON = "Create workload"
WIZARD_NAME_LABEL = "Name"
WIZARD_NEXT_BUTTON = "Next"
WIZARD_SERVICE_INPUT = "Add another service code"
WIZARD_ADD_BUTTON = "Add"
WIZARD_SUBMIT_BUTTON = "Create workload"
SCAN_NOW_BUTTON = "Scan now"
SCAN_FINISHED_TEXT = "Scan finished. The dashboard shows the new numbers."
NO_SCAN_YET_TEXT = "No scan yet"
LAST_SCAN_TEXT = "Last scan"
WORKLOAD_SERVICE_CODE = "lambda"
WORKLOAD_URL = re.compile(r"#/workloads/([a-z0-9-]+-[0-9a-f]{4})(?:[/?].*)?$")
REPORT_HEADING = "Severity:"
CHAT_PROMPT = "Use scan_live_quotas for the lambda service with threshold_pct 0 and show usage against limit as a table."
TRACE_MARKER = "trace:"
STEP_TIMEOUT_MS = 90_000
LOCAL_STORAGE_EXPIRED_AT = "token_expiry"

Step = Tuple[str, Callable[[], None]]

STEP_NAMES = (
    "sign in", "run pipeline", "ask a chat question", "runs survive a reload", "recover from an expired token",
    "open workloads", "create a workload", "scan the workload", "dashboard survives a reload",
)


def run_steps(steps: List[Step], on_failure: Callable[[str], None]) -> List[Tuple[str, bool, str]]:
    """Run steps in order, stop at the first failure, and report each step's outcome."""
    outcomes = []
    for name, fn in steps:
        started = time.monotonic()
        try:
            fn()
        except Exception as err:
            on_failure(name)
            outcomes.append((name, False, f"{type(err).__name__}: {err}"))
            print(f"[FAIL] {name}: {err}", flush=True)
            break
        outcomes.append((name, True, f"{time.monotonic() - started:.1f}s"))
        print(f"[ OK ] {name} ({outcomes[-1][2]})", flush=True)
    return outcomes


def exit_status(outcomes: List[Tuple[str, bool, str]], expected: int) -> int:
    return 0 if len(outcomes) == expected and all(ok for _, ok, _ in outcomes) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--stack", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    parser.add_argument("--screenshots", type=Path, default=Path("e2e-screenshots"), help="where failure screenshots go")
    return parser


def make_steps(viewer_page: Any, approver_page: Any, viewer: Any, approver: Any, frontend_url: str, workload_name: str,
               expect: Callable[..., Any], state: Dict[str, str]) -> List[Step]:
    """The nine steps. ``viewer_page`` and ``approver_page`` are two Playwright pages with their own storage; ``state`` receives the
    id of the workload the approver creates, so the caller can remove it again."""

    def sign_in_as(page, user):
        page.goto(frontend_url)
        page.get_by_role("button", name=SIGN_IN_BUTTON).first.click()
        page.locator('input[name="username"]:visible').fill(user.username)
        page.locator('input[name="password"]:visible').fill(user.password)
        page.locator('input[name="password"]:visible').press("Enter")
        expect(page.get_by_role("button", name=f"User menu for {user.username}")).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def sign_in():
        sign_in_as(viewer_page, viewer)

    def run_pipeline():
        viewer_page.get_by_role("link", name=NAV_PIPELINE).click()
        viewer_page.get_by_role("button", name=RUN_BUTTON).click()
        expect(viewer_page.get_by_text(REPORT_HEADING).first).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def ask_chat():
        viewer_page.get_by_role("link", name=NAV_CHAT).click()
        viewer_page.get_by_role("textbox").last.fill(CHAT_PROMPT)
        viewer_page.get_by_role("textbox").last.press("Enter")
        expect(viewer_page.get_by_text(TRACE_MARKER).first).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def runs_survive_reload():
        viewer_page.get_by_role("link", name=NAV_RUNS).click()
        viewer_page.reload()
        expect(viewer_page.get_by_role("row").nth(1)).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def recover_from_expired_token():
        viewer_page.evaluate(f"localStorage.setItem('{LOCAL_STORAGE_EXPIRED_AT}', '0')")
        viewer_page.get_by_role("link", name=NAV_CHAT).click()
        box = viewer_page.get_by_role("textbox").last
        box.fill("Use scan_live_quotas for the lambda service with threshold_pct 0.")
        # Recovery may end in a silent sign-in round trip that clears the on-screen conversation, so the proof is
        # a successful POST /query after the expiry, not a count of messages on the page.
        with viewer_page.expect_response(lambda r: r.request.method == "POST" and r.url.rstrip("/").endswith("/query")
                                         and r.status == 200, timeout=STEP_TIMEOUT_MS):
            box.press("Enter")
        expect(viewer_page.get_by_text(TRACE_MARKER).last).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def open_workloads():
        viewer_page.get_by_role("link", name=NAV_WORKLOADS).click()
        expect(viewer_page.get_by_role("heading", name=WORKLOADS_HEADING).first).to_be_visible(timeout=STEP_TIMEOUT_MS)
        expect(viewer_page.get_by_role("button", name=CREATE_WORKLOAD_BUTTON)).to_have_count(0)

    def create_workload():
        sign_in_as(approver_page, approver)
        approver_page.get_by_role("link", name=NAV_WORKLOADS).click()
        approver_page.get_by_role("button", name=CREATE_WORKLOAD_BUTTON).first.click()
        approver_page.get_by_label(WIZARD_NAME_LABEL, exact=True).fill(workload_name)   # "Name" alone also matches the step link "Step 1: Name and alert level"
        approver_page.get_by_role("button", name=WIZARD_NEXT_BUTTON).click()
        approver_page.get_by_label(WIZARD_SERVICE_INPUT).fill(WORKLOAD_SERVICE_CODE)
        approver_page.get_by_role("button", name=WIZARD_ADD_BUTTON).click()
        approver_page.get_by_role("button", name=WIZARD_NEXT_BUTTON).click()
        approver_page.get_by_role("button", name=WIZARD_NEXT_BUTTON).click()   # accounts and Regions: the defaults (All accounts I can scan)
        approver_page.get_by_role("button", name=WIZARD_SUBMIT_BUTTON).click()
        expect(approver_page).to_have_url(WORKLOAD_URL, timeout=STEP_TIMEOUT_MS)
        state["workload_id"] = WORKLOAD_URL.search(approver_page.url).group(1)
        expect(approver_page.get_by_text(workload_name).first).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def scan_the_workload():
        approver_page.get_by_role("button", name=SCAN_NOW_BUTTON).first.click()
        expect(approver_page.get_by_text(SCAN_FINISHED_TEXT).first).to_be_visible(timeout=STEP_TIMEOUT_MS)

    def dashboard_survives_a_reload():
        approver_page.reload()
        expect(approver_page.get_by_text(workload_name).first).to_be_visible(timeout=STEP_TIMEOUT_MS)
        expect(approver_page.get_by_text(LAST_SCAN_TEXT).first).to_be_visible(timeout=STEP_TIMEOUT_MS)
        expect(approver_page.get_by_text(NO_SCAN_YET_TEXT)).to_have_count(0)

    functions = (sign_in, run_pipeline, ask_chat, runs_survive_reload, recover_from_expired_token, open_workloads, create_workload,
                 scan_the_workload, dashboard_survives_a_reload)
    return list(zip(STEP_NAMES, functions))


def remove_workloads(api: Any, token: str, workload_name: str, workload_id: str) -> List[str]:
    """Delete the workload the walk-through created: by the id taken from the URL, else by its name. Returns the problems met."""
    problems = []
    try:
        ids = [workload_id] if workload_id else []
        if not ids:
            listing = api.call("GET", "/workloads", token)
            ids = [w["workload_id"] for w in (listing.body or {}).get("workloads", []) if w.get("name") == workload_name]
        for found in ids:
            response = api.call("DELETE", f"/workloads/{found}", token)
            if response.status not in (200, 404):
                problems.append(f"could not delete workload {found}: HTTP {response.status}")
    except Exception as err:
        problems.append(f"could not delete the workload {workload_name}: {err}")
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError:
        print("Playwright is not installed: pip install playwright && playwright install chromium", file=sys.stderr)
        return 2
    import boto3

    from qs_verify.cognito import APPROVER_GROUP, VIEWER_GROUP, TestUsers
    from qs_verify.http import Api
    from verify_deployment import stack_outputs

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    outputs = stack_outputs(session.client("cloudformation"), args.stack)
    if not outputs or "FrontendUrl" not in outputs:
        print(f"error: stack {args.stack} not found or has no FrontendUrl output", file=sys.stderr)
        return 2
    run_id = uuid.uuid4().hex[:8]
    users = TestUsers(session.client("cognito-idp"), outputs["UserPoolId"], outputs["UserPoolClientId"], run_id)
    workload_name = f"e2e-{run_id}"
    state: Dict[str, str] = {}
    outcomes: List[Tuple[str, bool, str]] = []
    approver = None
    try:
        viewer = users.create("e2e", [VIEWER_GROUP])
        approver = users.create("e2e_approver", [APPROVER_GROUP])
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not args.headed)
            viewer_page, approver_page = browser.new_context().new_page(), browser.new_context().new_page()
            for page in (viewer_page, approver_page):
                page.set_default_timeout(STEP_TIMEOUT_MS)
            args.screenshots.mkdir(parents=True, exist_ok=True)

            def screenshot(name: str):
                (approver_page if name in STEP_NAMES[6:] else viewer_page).screenshot(path=str(args.screenshots / f"{name.replace(' ', '-')}.png"))

            steps = make_steps(viewer_page, approver_page, viewer, approver, outputs["FrontendUrl"], workload_name, expect, state)
            outcomes = run_steps(steps, screenshot)
            browser.close()
    finally:
        api = Api(outputs["ApiEndpoint"], outputs["FrontendUrl"].rstrip("/"))
        removal = remove_workloads(api, approver.id_token, workload_name, state.get("workload_id", "")) if approver else []
        for problem in removal + users.close():
            print(f"warning: {problem}", file=sys.stderr)
    return exit_status(outcomes, len(STEP_NAMES))


if __name__ == "__main__":
    sys.exit(main())
