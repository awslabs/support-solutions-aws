# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import verify_deployment as vd


def test_list_prints_every_registered_check(capsys):
    assert vd.main(["--list"]) == 0
    out = capsys.readouterr().out
    for expected in ("session", "daily_cap_429", "register_and_verify", "cloudtrail_actor", "sns_publish", "catalog_pipeline"):
        assert expected in out


def test_stack_and_region_are_required(capsys):
    assert vd.main(["--stack", "x"]) == 2
    assert "--stack and --region are required" in capsys.readouterr().err


def test_an_unknown_check_name_is_rejected_before_any_aws_call(capsys):
    assert vd.main(["--stack", "x", "--region", "us-east-1", "--only", "no_such_check"]) == 2
    assert "Unknown check or group" in capsys.readouterr().err


def test_finalize_removes_a_registration_left_behind_and_reports_failures():
    calls = []

    class Api:
        def call(self, method, path, token=None, *a, **k):
            calls.append((method, path))

    class Users:
        users = {"approver": object()}

        def close(self):
            return ["leftover user"]

    class Ctx:
        api = Api()
        state = {"registered": {"account_id": "111122223333", "alias": "a"}}  # pragma: allowlist secret  # gitleaks:allow
        cleanups = [lambda: calls.append("cleanup-1"), lambda: (_ for _ in ()).throw(RuntimeError("late"))]

        def token(self, role):
            return "t"

    problems = vd.finalize(Ctx(), Users())
    assert calls[0] == ("DELETE", "/accounts/111122223333") and "cleanup-1" in calls
    assert any("cleanup failed: late" in p for p in problems) and "leftover user" in problems
