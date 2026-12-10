# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The one-click deploy script, run against stand-ins for the AWS CLI and the SAM CLI.

The stand-ins record every call, so these tests check what the script would do: which checks come first,
which template it builds, and which parameters reach the deploy. Nothing here touches an AWS account.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")

SCRIPT = Path(__file__).resolve().parent.parent / "deployment" / "deploy.sh"
TOPIC = "arn:aws:sns:us-east-1:123456789012:eol-topic"

STUB = """#!/bin/bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0")" in
  aws)
    case "$*" in
      *"sts get-caller-identity"*) echo 123456789012 ;;
      *"describe-stacks"*"AlertTopicArn"*) echo "$STUB_TOPIC" ;;
      *"describe-stacks"*"StateMachineArn"*) echo arn:aws:states:us-east-1:123456789012:stateMachine:eol ;;
      *"describe-stack-resources"*) echo "$STUB_TOPIC" ;;
      *"lambda invoke"*)
        for last in "$@"; do :; done
        echo '{"succeeded":[{"a":1}],"failed":[],"records":[{"band":"PAST_EOL"},{"band":"PAST_EOL"},{"band":"SUPPORTED"}]}' > "$last"
        ;;
    esac
    ;;
esac
"""


@pytest.fixture()
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("aws", "sam"):
        stub = bin_dir / name
        stub.write_text(STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    log.write_text("")
    environment = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "STUB_LOG": str(log),
        "STUB_TOPIC": TOPIC,
    }
    return environment, log, bin_dir


def run(env, *args, stdin=""):
    environment, log, _ = env
    done = subprocess.run(  # nosec B603 B607 - runs the repository's own script with fixed arguments
        ["bash", str(SCRIPT), *args], input=stdin, capture_output=True, text=True, env=environment, timeout=60
    )
    return done, log.read_text().splitlines()


def test_a_single_account_deploy_checks_then_validates_builds_and_deploys(env):
    done, calls = run(env, "--yes")
    assert done.returncode == 0, done.stderr
    kinds = [" ".join(c.split()[:3]) for c in calls]
    assert kinds[0].startswith("aws --region us-east-1") or "sts" in calls[0]
    assert "sts get-caller-identity" in calls[0]
    assert calls[1].startswith("sam validate --lint --template-file template.yaml")
    assert calls[2] == "sam build --template-file template.yaml"
    deploy = calls[3]
    assert deploy.startswith("sam deploy --stack-name eol-scanner --region us-east-1")
    for flag in ("--resolve-s3", "--capabilities CAPABILITY_NAMED_IAM", "--no-confirm-changeset", "--no-fail-on-empty-changeset"):
        assert flag in deploy
    assert "--parameter-overrides" not in deploy
    assert "describe-stacks" in calls[4]


def test_it_names_the_account_and_region_before_it_deploys(env):
    done, _ = run(env, "--yes", "--region", "eu-west-1")
    assert "Account:   123456789012" in done.stdout and "Region:    eu-west-1" in done.stdout


def test_parameters_reach_the_deploy(env):
    _, calls = run(env, "--yes", "--param", "EnableDataRefresh=true", "--param", "ScanRegions=us-east-1,us-west-2")
    deploy = next(c for c in calls if c.startswith("sam deploy"))
    assert "--parameter-overrides EnableDataRefresh=true ScanRegions=us-east-1,us-west-2" in deploy


def test_a_parameter_value_with_a_space_is_quoted_for_sam(env):
    _, calls = run(env, "--yes", "--param", "ScheduleExpression=rate(10 minutes)", "--param", "ScanRegions=us-east-1,us-west-2")
    deploy = next(c for c in calls if c.startswith("sam deploy"))
    assert 'ScheduleExpression="rate(10 minutes)"' in deploy
    assert "ScanRegions=us-east-1,us-west-2" in deploy and 'ScanRegions="' not in deploy


def test_a_dry_run_shows_the_quoted_value(env):
    done, _ = run(env, "--dry-run", "--param", "ScheduleExpression=rate(10 minutes)")
    assert 'ScheduleExpression="rate(10 minutes)"' in done.stdout


def test_the_profile_is_passed_to_every_command(env):
    _, calls = run(env, "--yes", "--profile", "work")
    assert calls and all("--profile work" in c for c in calls if not c.startswith("sam build"))


def test_the_organization_stack_builds_its_own_template_under_its_own_name(env):
    done, calls = run(env, "--yes", "--stack", "org", "--param", "ExternalId=abc123")
    assert done.returncode == 0, done.stderr
    assert "sam build --template-file template-organization.yaml" in calls
    assert any(c.startswith("sam deploy --stack-name eol-scanner-org") for c in calls)


def test_the_organization_stack_refuses_to_deploy_without_an_external_id(env):
    done, calls = run(env, "--yes", "--stack", "org")
    assert done.returncode != 0 and "ExternalId" in done.stderr
    assert calls == []


def test_spoke_roles_without_an_external_id_are_refused(env):
    done, calls = run(env, "--yes", "--param", "SpokeRoleArns=arn:aws:iam::123456789012:role/eol-scanner-spoke")
    assert done.returncode != 0 and "ExternalId" in done.stderr
    assert calls == []


def test_the_external_id_is_not_printed(env):
    done, _ = run(env, "--yes", "--param", "ExternalId=do-not-print-me")
    assert "do-not-print-me" not in done.stdout and "do-not-print-me" not in done.stderr
    assert "ExternalId=<set>" in done.stdout


def test_it_asks_first_and_stops_on_no(env):
    done, calls = run(env, stdin="n\n")
    assert done.returncode != 0 and "cancelled" in done.stderr
    assert not any(c.startswith("sam ") for c in calls)


def test_it_goes_ahead_on_yes(env):
    done, calls = run(env, stdin="y\n")
    assert done.returncode == 0
    assert any(c.startswith("sam deploy") for c in calls)


def test_a_dry_run_runs_nothing(env):
    done, calls = run(env, "--dry-run", "--invoke", "--subscribe-email", "ops@example.com")
    assert done.returncode == 0
    assert calls == []
    assert "+ sam build --template-file template.yaml" in done.stdout
    assert "+ aws sns subscribe" in done.stdout and "ops@example.com" in done.stdout


def test_it_subscribes_an_address_to_the_alert_topic(env):
    _, calls = run(env, "--yes", "--subscribe-email", "ops@example.com")
    subscribe = next(c for c in calls if " sns subscribe" in c)
    assert f"--topic-arn {TOPIC}" in subscribe and "--protocol email" in subscribe
    assert "--notification-endpoint ops@example.com" in subscribe


def test_a_topic_you_supply_is_the_one_it_subscribes_to(env):
    given = "arn:aws:sns:us-east-1:123456789012:mine"
    _, calls = run(env, "--yes", "--param", f"AlarmNotificationTopicArn={given}", "--subscribe-email", "a@example.com")
    assert f"--topic-arn {given}" in next(c for c in calls if " sns subscribe" in c)


def test_invoke_runs_one_scan_and_summarizes_it(env):
    done, calls = run(env, "--yes", "--invoke")
    assert any("lambda invoke" in c and "--function-name eol-scanner-collector" in c for c in calls)
    assert "Scanned 1 targets (0 failed)." in done.stdout
    assert "'PAST_EOL': 2" in done.stdout and "'SUPPORTED': 1" in done.stdout


def test_invoke_waits_for_the_new_code_before_it_scans(env):
    _, calls = run(env, "--yes", "--invoke")
    wait = next(i for i, c in enumerate(calls) if "lambda wait function-updated" in c)
    scan = next(i for i, c in enumerate(calls) if "lambda invoke" in c)
    assert wait < scan


def test_invoke_starts_the_state_machine_for_the_organization_stack(env):
    _, calls = run(env, "--yes", "--invoke", "--stack", "org", "--param", "ExternalId=x1")
    assert any("stepfunctions start-execution" in c for c in calls)


def test_an_unknown_option_is_refused(env):
    done, calls = run(env, "--nope")
    assert done.returncode != 0 and "unknown option" in done.stderr
    assert calls == []


def test_an_unknown_stack_kind_is_refused(env):
    done, _ = run(env, "--stack", "everything")
    assert done.returncode != 0 and "--stack must be single or org" in done.stderr


def test_a_malformed_parameter_is_refused(env):
    done, _ = run(env, "--param", "NoEqualsSign")
    assert done.returncode != 0 and "KEY=VALUE" in done.stderr


def test_an_option_with_no_value_is_refused(env):
    done, _ = run(env, "--region")
    assert done.returncode != 0 and "needs a value" in done.stderr


def test_a_missing_tool_stops_it_before_anything_else(env):
    environment, log, bin_dir = env
    (bin_dir / "sam").unlink()
    done, calls = run(env, "--yes")
    assert done.returncode != 0 and "sam is not installed" in done.stderr
    assert calls == []


def test_help_describes_the_options(env):
    done, calls = run(env, "--help")
    assert done.returncode == 0 and "--dry-run" in done.stdout and "--param" in done.stdout
    assert calls == []


def test_it_works_from_any_directory(env, tmp_path):
    environment, log, _ = env
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    done = subprocess.run(  # nosec B603 B607 - runs the repository's own script with fixed arguments
        ["bash", str(SCRIPT), "--yes"], capture_output=True, text=True, env=environment, cwd=elsewhere, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert "sam build --template-file template.yaml" in log.read_text()


def test_the_script_is_executable_and_names_the_non_production_message():
    assert os.access(SCRIPT, os.X_OK)
    assert "sample code, for non-production usage" in SCRIPT.read_text()


def test_it_passes_bash_syntax_checking():
    done = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)  # nosec B603 B607 - syntax check of the repository's own script
    assert done.returncode == 0, done.stderr


def test_the_stub_json_summary_is_valid():
    assert json.loads('{"succeeded":[],"failed":[],"records":[]}')["records"] == []
