# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""scripts/cdk_nag_check.py must fail closed: a missing or untrustworthy cdk-nag report is an error, never a pass."""
import importlib.util
import json
import os

import pytest

_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "cdk_nag_check.py")
_spec = importlib.util.spec_from_file_location("cdk_nag_check", _PATH)
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)  # heavy imports (aws_cdk, cdk_nag) are inside main(), so loading needs neither


def _report(*violations):
    return {"version": "55.0.0", "title": "Validation Report",
            "pluginReports": [{"pluginName": "AwsSolutions", "conclusion": "failure", "violations": list(violations)}]}


def _v(rule, path, severity="error"):
    return {"ruleName": rule, "description": "d", "severity": severity, "violatingConstructs": [{"constructPath": path}]}


CANARY = _v("AwsSolutions-SQS3", "nag-canary/CanaryQueue/Resource")


def _write(tmp_path, text):
    p = tmp_path / "validation-report.json"
    p.write_text(text)
    return str(p)


def test_missing_report_is_an_error(tmp_path):
    with pytest.raises(M.ReportError, match="not found at .*validation-report.json; cannot confirm the stacks were checked"):
        M.read_report(str(tmp_path / "validation-report.json"))


@pytest.mark.parametrize("text, word", [("", "empty"), ("  \n", "empty"), ("{not json", "not valid"), ("[]", "not valid"),
                                        ("{}", "not valid"), ('{"pluginReports": {}}', "not valid"),
                                        ('{"pluginReports": [{"pluginName": "AwsSolutions"}]}', "not valid")])
def test_empty_or_malformed_report_is_an_error(tmp_path, text, word):
    with pytest.raises(M.ReportError, match=word):
        M.read_report(_write(tmp_path, text))


def test_unreadable_report_is_an_error(tmp_path):
    p = tmp_path / "validation-report.json"
    p.mkdir()  # a directory where the file should be: open() raises
    with pytest.raises(M.ReportError):
        M.read_report(str(p))


def test_report_without_plugin_entry_or_canary_is_an_error(tmp_path):
    """A clean run writes an empty pluginReports list, so 'plugin never ran' looks the same; the canary tells them apart."""
    with pytest.raises(M.ReportError, match="canary"):
        M.read_report(_write(tmp_path, json.dumps({"version": "55.0.0", "pluginReports": []})))
    with pytest.raises(M.ReportError, match="canary"):
        M.read_report(_write(tmp_path, json.dumps(_report(_v("AwsSolutions-L1", "demo/Handler/Resource")))))


def test_valid_report_is_parsed_and_canary_is_not_reported_as_unjustified(tmp_path):
    out = M.read_report(_write(tmp_path, json.dumps(_report(CANARY, _v("AwsSolutions-L1[x]", "demo/Handler/Resource")))))
    justified, seen, unjustified = M.classify(out)
    assert unjustified == [] and seen == {("AwsSolutions-L1", "demo/Handler/Resource")}


def test_unlisted_finding_is_unjustified(tmp_path):
    out = M.read_report(_write(tmp_path, json.dumps(_report(CANARY, _v("AwsSolutions-S1", "demo/Reports/Resource")))))
    _, _, unjustified = M.classify(out)
    assert len(unjustified) == 1 and "AwsSolutions-S1" in unjustified[0]
