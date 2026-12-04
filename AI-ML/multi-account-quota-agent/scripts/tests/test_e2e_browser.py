# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import e2e_browser as e2e


def test_run_steps_stops_at_the_first_failure_and_takes_a_screenshot():
    seen = []

    def boom():
        raise RuntimeError("no button")

    outcomes = e2e.run_steps([("one", lambda: None), ("two", boom), ("three", lambda: seen.append(3))], seen.append)
    assert [(n, ok) for n, ok, _ in outcomes] == [("one", True), ("two", False)]
    assert seen == ["two"]
    assert "no button" in outcomes[1][2]


def test_exit_status_needs_every_step_to_pass():
    assert e2e.exit_status([("a", True, ""), ("b", True, "")], 2) == 0
    assert e2e.exit_status([("a", True, ""), ("b", False, "")], 2) == 1
    assert e2e.exit_status([("a", True, "")], 2) == 1


def test_missing_playwright_is_reported_with_the_install_command(monkeypatch, capsys):
    monkeypatch.setitem(__import__("sys").modules, "playwright.sync_api", None)
    assert e2e.main(["--stack", "s", "--region", "us-east-1"]) == 2
    assert "pip install playwright" in capsys.readouterr().err


# --- the nine steps (the last ones walk through the workloads) ----------------------------------------------------------------------------


class Anything:
    """Accepts every call and attribute access: the steps are built but never run, so no browser is needed."""

    def __getattr__(self, name):
        return Anything()

    def __call__(self, *args, **kwargs):
        return Anything()


def built_steps():
    return e2e.make_steps(Anything(), Anything(), Anything(), Anything(), "https://app.example", "e2e-abc", lambda *a, **k: Anything(), {})


def test_the_walk_through_has_nine_steps_in_the_documented_order():
    assert len(e2e.STEP_NAMES) == 9
    assert [name for name, _ in built_steps()] == [
        "sign in", "run pipeline", "ask a chat question", "runs survive a reload", "recover from an expired token",
        "open workloads", "create a workload", "scan the workload", "dashboard survives a reload"]
    assert all(callable(fn) for _, fn in built_steps())


def test_exit_status_expects_all_nine_steps():
    ok = [(name, True, "") for name in e2e.STEP_NAMES]
    assert e2e.exit_status(ok, len(e2e.STEP_NAMES)) == 0
    assert e2e.exit_status(ok[:-1], len(e2e.STEP_NAMES)) == 1


def test_the_workload_labels_are_constants_at_the_top_of_the_script():
    assert e2e.CREATE_WORKLOAD_BUTTON == "Create workload" and e2e.SCAN_NOW_BUTTON == "Scan now"
    assert e2e.SCAN_FINISHED_TEXT == "Scan finished. The dashboard shows the new numbers."
    assert e2e.NO_SCAN_YET_TEXT == "No scan yet" and e2e.NAV_WORKLOADS == "Workloads"


def test_the_workload_id_is_read_from_the_url_of_the_dashboard():
    assert e2e.WORKLOAD_URL.search("https://app.example/#/workloads/e2e-abc12345-9f3a").group(1) == "e2e-abc12345-9f3a"
    assert e2e.WORKLOAD_URL.search("https://app.example/#/workloads/new") is None
    assert e2e.WORKLOAD_URL.search("https://app.example/#/workloads/e2e-abc-9f3a/edit").group(1) == "e2e-abc-9f3a"


class FakeApi:
    def __init__(self, existing=(), status=200, raises=False):
        self.calls, self.existing, self.status, self.raises = [], existing, status, raises

    def call(self, method, path, token=None, *a, **k):
        self.calls.append((method, path, token))
        if self.raises:
            raise RuntimeError("network down")

        class Response:
            pass

        response = Response()
        response.status = self.status
        response.body = {"workloads": [{"workload_id": i, "name": n} for i, n in self.existing]}
        return response


def test_the_created_workload_is_removed_by_id_or_by_name():
    api = FakeApi()
    assert e2e.remove_workloads(api, "tok", "e2e-abc", "e2e-abc-9f3a") == []
    assert api.calls == [("DELETE", "/workloads/e2e-abc-9f3a", "tok")]
    api = FakeApi(existing=[("w-1111", "e2e-abc"), ("w-2222", "other")])
    assert e2e.remove_workloads(api, "tok", "e2e-abc", "") == []
    assert api.calls == [("GET", "/workloads", "tok"), ("DELETE", "/workloads/w-1111", "tok")]


def test_a_failed_removal_is_reported_not_raised():
    assert "HTTP 500" in e2e.remove_workloads(FakeApi(status=500), "tok", "e2e-abc", "w-1111")[0]
    assert "network down" in e2e.remove_workloads(FakeApi(raises=True), "tok", "e2e-abc", "w-1111")[0]


# --- the name field of the wizard: the label "Name" is also part of the step link "Step 1: Name and alert level" ---------------------------------------


class RecordingPage(Anything):
    """Remembers every get_by_label call with its keyword arguments; everything else is accepted and ignored."""

    url = "https://app.example/#/workloads/billing-9f3a"

    def __init__(self, calls):
        self.calls = calls

    def get_by_label(self, text, **kwargs):
        self.calls.append((text, kwargs))
        return Anything()

    def __getattr__(self, name):
        return Anything()


def test_the_wizard_name_field_is_found_by_an_exact_label_not_by_the_first_of_two_matches():
    """Found on a real stack: get_by_label("Name").first matched the wizard step link (aria-label "Step 1: Name and alert level")."""
    calls = []
    steps = dict(e2e.make_steps(Anything(), RecordingPage(calls), Anything(), Anything(), "https://app.example", "e2e-abc", lambda *a, **k: Anything(), {}))
    steps["create a workload"]()
    name_calls = [kwargs for text, kwargs in calls if text == e2e.WIZARD_NAME_LABEL]
    assert name_calls and all(kwargs.get("exact") is True for kwargs in name_calls), name_calls
