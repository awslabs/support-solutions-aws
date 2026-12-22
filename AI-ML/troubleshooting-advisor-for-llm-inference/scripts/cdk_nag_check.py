#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run the cdk-nag AWS Solutions rule pack over the hub, spoke and hosted MCP stacks and fail on anything not explicitly justified below.

    make security      # or: pip install "cdk-nag==3.1.0" "aws-cdk-lib==2.279.0" && python scripts/cdk_nag_check.py

cdk-nag 3.x is a CDK policy-validation plugin: app.synth() raises ValidationFailed when any rule fires and writes
validation-report.json. This script registers the plugin, reads that report and matches each finding against JUSTIFIED
(rule id, ignoring the [finding] suffix, plus a construct-path fragment), exactly as it did with cdk-nag 2.x annotations.
Every entry below has a reason. A finding that is not listed fails the check.

The check fails closed. It also fails when validation-report.json is missing, empty, unreadable or not the expected JSON
shape, and when a deliberately flagged canary queue (no dead-letter queue) (nag-canary stack, not part of the product) is absent from the
report, because that means the AwsSolutions plugin did not run. A clean run writes an empty ``pluginReports`` list, so the
canary is the only way to tell "checked and clean" from "not checked".
"""
import collections
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# (rule, resource-path fragment, reason)
JUSTIFIED = [
    ("AwsSolutions-IAM5", "HandlerRole/DefaultPolicy", "CloudWatch GetMetricData, Service Quotas ListServiceQuotas and the SES identity ARN family do not support narrower resources (SES is restricted by the ses:FromAddress condition); the log permission is the function's own log group and its streams."),
    ("AwsSolutions-IAM5", "McpRole/DefaultPolicy", "Same read-only metric and quota APIs, plus the AgentCore runtime's own log groups, which are created by the service with a generated name."),
    ("AwsSolutions-IAM4", "AWS679f53fac002430cb0da5b7982bd2287/ServiceRole", "Role of the CDK-provided custom-resource provider (used to seed recipients); managed by the CDK, not by this solution."),
    ("AwsSolutions-IAM5", "AWS679f53fac002430cb0da5b7982bd2287", "CDK-provided custom-resource provider."),
    ("AwsSolutions-L1", "AWS679f53fac002430cb0da5b7982bd2287", "Runtime of the CDK-provided custom-resource provider is chosen by the CDK."),
    ("AwsSolutions-IAM4", "Custom::S3AutoDeleteObjectsCustomResourceProvider", "CDK-provided provider that empties the buckets on destroy, so cleanup is one step."),
    ("AwsSolutions-L1", "Custom::S3AutoDeleteObjectsCustomResourceProvider", "Runtime chosen by the CDK."),
    ("AwsSolutions-L1", "Handler", "python3.14 is the latest generally available Lambda Python runtime; python3.15 is in public preview, which the documentation says is not for production workloads."),
    ("AwsSolutions-IAM5", "ReaderRole/DefaultPolicy", "CloudWatch GetMetricData and ListMetrics and Service Quotas ListServiceQuotas do not support resource-level permissions; the role is read-only, limited to one Region by a condition, and assumable only by the hub's named roles."),
    ("AwsSolutions-IAM5", "ReconcilerRole/DefaultPolicy", "DescribeAlarms, ListMetrics and the Bedrock inference-profile list/tag reads do not support resource-level permissions; writes are limited to alarms named with this deployment's prefix, and the log permission is the function's own log group."),
    ("AwsSolutions-L1", "Reconciler", "python3.14 is the latest generally available Lambda Python runtime; python3.15 is in public preview, which the documentation says is not for production workloads."),
    ("AwsSolutions-SQS3", "ForwardDlq", "This queue is itself the dead-letter queue of the forwarding rule."),
    ("AwsSolutions-SQS3", "EventsDlq", "This queue is itself the dead-letter queue."),
    ("AwsSolutions-S1", "ReportsAccessLogs", "This bucket is the access-log destination."),
    ("AwsSolutions-S10", "ReportsAccessLogs", "TLS is enforced through enforce_ssl (a bucket policy); the finding is reported when it cannot see through the construct."),
]

CANARY_RULE, CANARY_PATH = "AwsSolutions-SQS3", "nag-canary/CanaryQueue"  # a queue with no dead-letter queue, on purpose


class ReportError(Exception):
    """The cdk-nag report cannot be trusted, so the stacks cannot be confirmed as checked."""


def read_report(path):
    """Return [(SEVERITY, rule, construct path, full rule name)] from validation-report.json, or raise ReportError."""
    if not os.path.exists(path):
        raise ReportError(f"cdk-nag validation report not found at {path}; cannot confirm the stacks were checked")
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as e:
        raise ReportError(f"cdk-nag validation report at {path} is unreadable ({e}); cannot confirm the stacks were checked") from e
    if not raw.strip():
        raise ReportError(f"cdk-nag validation report at {path} is empty; cannot confirm the stacks were checked")
    try:
        data = json.loads(raw)
        plugins = data["pluginReports"]
        if not isinstance(plugins, list):
            raise TypeError("pluginReports is not a list")
        out = []
        for plugin in plugins:
            for v in plugin["violations"]:
                rule = v["ruleName"].split("[")[0]
                for c in v["violatingConstructs"]:
                    out.append((v["severity"].upper(), rule, c["constructPath"], v["ruleName"]))
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ReportError(f"cdk-nag validation report at {path} is not valid ({type(e).__name__}: {e}); cannot confirm the stacks were checked") from e
    if not any(r == CANARY_RULE and CANARY_PATH in p for _, r, p, _ in out):
        raise ReportError(f"cdk-nag validation report at {path} has no finding for the {CANARY_PATH} canary; the AwsSolutions plugin did not run, "
                          "so the stacks were not checked")
    return out


def classify(violations):
    """Split violations into justified (Counter by (rule, fragment), set of resources) and unjustified (list of text). Canary excluded."""
    unjustified, justified, seen = [], collections.Counter(), set()
    for level, rule, path, full in violations:
        if CANARY_PATH in path:
            continue
        hit = next((j for j in JUSTIFIED if j[0] == rule and j[1] in path), None)
        if hit:
            justified[(rule, hit[1])] += 1
            seen.add((rule, path))
        else:
            unjustified.append(f"{level} {full} {path}")
    return justified, seen, unjustified


def main():
    import aws_cdk as cdk
    from aws_cdk import Validations, aws_sqs as sqs
    from cdk_nag import AwsSolutionsChecks

    from tal_advisor_cdk.settings import Settings
    from tal_advisor_cdk.stacks.core_stack import TalCoreStack
    from tal_advisor_cdk.stacks.mcp_stack import HostedMcpStack
    from tal_advisor_cdk.stacks.spoke_stack import TalSpokeStack

    outdir = tempfile.mkdtemp(prefix="cdk-nag-")
    app = cdk.App(context={"destroying": "true"}, outdir=outdir)
    s = Settings(prefix="demo", models=["global.anthropic.claude-sonnet-4-6"], recipients=["me@example.com"], sender="me@example.com",
                 guardrails=[["global.anthropic.claude-sonnet-4-6", "arn:aws:bedrock:us-east-1:123456789012:guardrail/abc", "1"]])
    env = cdk.Environment(account="123456789012", region="us-east-1")
    core = TalCoreStack(app, "demo", settings=s, env=env)
    HostedMcpStack(app, "demo-mcp", settings=s, core=core, env=env)
    TalSpokeStack(app, "demo-spoke", settings=s, hub_bus_arn="arn:aws:events:us-east-1:123456789012:event-bus/demo-hub", hub_account="123456789012", env=env)
    nag_canary = cdk.Stack(app, "nag-canary", env=env)
    sqs.Queue(nag_canary, "CanaryQueue")
    Validations.of(app).add_plugins(AwsSolutionsChecks(app, verbose=True))
    try:
        app.synth()
    except RuntimeError as e:
        if "ValidationFailed" not in str(e):
            raise

    report_path = os.path.join(outdir, "validation-report.json")
    try:
        violations = read_report(report_path)
    except ReportError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    justified, seen, unjustified = classify(violations)
    print(f"justified findings: {len(seen)} resources / {sum(justified.values())} granular findings (each with a reason in this file)")
    for (rule, frag), n in sorted(justified.items()):
        print(f"  {rule:20} {frag}")
    if unjustified:
        print("\nUNJUSTIFIED:")
        print("\n".join(sorted(set(unjustified))))
        return 1
    print("\nPASS: no unjustified findings (the canary finding confirmed the AwsSolutions plugin ran)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
