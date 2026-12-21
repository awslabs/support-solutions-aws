# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Spoke stack: one per account and Region that has workloads.

A reconciler Lambda finds the workloads (auto discovery plus tags), keeps their CloudWatch alarms in step, and reports an inventory to the
hub. A rule forwards the alarms' state changes to the hub bus. A read-only role lets the hub read this account's metrics when it diagnoses.

With ``standalone=true`` the stack uses no CDK assets (the code location is a CloudFormation parameter), so it can be packaged and
installed in an account that has no CDK, see ``scripts/package_spoke.py``."""
from __future__ import annotations

import hashlib
import json
import os

from aws_cdk import (CfnCustomResource, CfnOutput, CfnParameter, Duration, RemovalPolicy, Stack, aws_events as events, aws_events_targets as targets,
                     aws_iam as iam, aws_lambda as _lambda, aws_logs as logs, aws_sqs as sqs)
from constructs import Construct

from ..settings import Settings
from .dashboards import build_spoke_overview

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
# the spoke needs only its own package; everything else is hub or MCP code
SPOKE_EXCLUDES = ["**/__pycache__", "**/*.pyc", "tal_advisor/mcp_server", "tal_advisor/handlers", "tal_advisor/adapters", "tal_advisor/cli.py",
                  "tal_advisor/report.py", "tal_advisor/remediation.py", "tal_advisor/classifier.py", "tal_advisor/engine.py", "tal_advisor/fleet.py",
                  "tal_advisor/notify.py", "tal_advisor/quotas.py", "tal_advisor/signals.py", "tal_advisor/store.py", "tal_advisor/scope.py",
                  "tal_advisor/links.py", "tal_advisor/config.py"]


class TalSpokeStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, settings: Settings, hub_bus_arn: str, hub_account: str, **kw):
        super().__init__(scope, cid, **kw)
        s = self.s = settings
        p = self.p = settings.prefix
        hub_bus = events.EventBus.from_event_bus_arn(self, "HubBus", hub_bus_arn)

        # ---- the role the hub assumes to read metrics and quotas when it diagnoses (read-only, this Region only)
        trusted = [f"arn:{self.partition}:iam::{hub_account}:role/{p}-handler-role", f"arn:{self.partition}:iam::{hub_account}:role/{p}-mcp-role"]
        trusted += [a.strip() for a in (self.node.try_get_context("reader_trusted_roles") or "").split(",") if a.strip()]
        reader = iam.Role(self, "ReaderRole", role_name=f"{p}-reader-{self.region}", max_session_duration=Duration.hours(1),
                          description="Troubleshooting Advisor for LLM Inference hub: read-only access to metrics and quotas for diagnosis",
                          assumed_by=iam.PrincipalWithConditions(iam.AccountPrincipal(hub_account), {"ArnEquals": {"aws:PrincipalArn": trusted}}))
        reader.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:GetMetricData", "cloudwatch:ListMetrics", "servicequotas:ListServiceQuotas"], resources=["*"],
                                                 conditions={"StringEquals": {"aws:RequestedRegion": self.region}}))

        # ---- forward this account's advisor alarm events to the hub (a dead-letter queue keeps what could not be delivered)
        fwd_dlq = sqs.Queue(self, "ForwardDlq", enforce_ssl=True, retention_period=Duration.days(14))
        events.Rule(self, "ForwardAlarms", rule_name=f"{p}-forward-alarms",
                    event_pattern=events.EventPattern(source=["aws.cloudwatch"], detail_type=["CloudWatch Alarm State Change"],
                                                      detail={"alarmName": [{"prefix": f"{p}-"}], "state": {"value": ["ALARM", "OK"]}}),
                    targets=[targets.EventBus(hub_bus, dead_letter_queue=fwd_dlq)])

        if s.create_default_alarms:
            self._reconciler(hub_bus_arn)
        if s.create_dashboards and s.deploy == "spoke":
            build_spoke_overview(self, prefix=p)
        CfnOutput(self, "ReaderRoleArn", value=reader.role_arn)
        CfnOutput(self, "SpokeAccountRegion", value=f"{self.account}/{self.region}")

    def _code(self) -> _lambda.Code:
        if self.s.standalone:      # location supplied at install time; no CDK asset, no bootstrap
            self.code_key = CfnParameter(self, "CodeKey", type="String", description="S3 key of code.zip")
            return _lambda.Code.from_cfn_parameters(bucket_name_param=CfnParameter(self, "CodeBucket", type="String", description="S3 bucket holding code.zip"),
                                                    object_key_param=self.code_key)
        return _lambda.Code.from_asset(os.path.join(ROOT, "src"), exclude=SPOKE_EXCLUDES)

    def _reconciler(self, hub_bus_arn: str) -> None:
        s, p = self.s, self.p
        log = logs.LogGroup(self, "ReconcilerLogs", log_group_name=f"/aws/lambda/{p}-reconciler", retention=logs.RetentionDays.ONE_MONTH,
                            removal_policy=RemovalPolicy.DESTROY)
        role = iam.Role(self, "ReconcilerRole", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        role.add_to_policy(iam.PolicyStatement(actions=["logs:CreateLogStream", "logs:PutLogEvents"], resources=[f"{log.log_group_arn}:*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms"],
                                               resources=[f"arn:{self.partition}:cloudwatch:{self.region}:{self.account}:alarm:{p}-*"]))
        # CloudWatch authorizes PutCompositeAlarm against alarm:* (it cannot be limited by alarm name); the code only ever writes names with this prefix
        role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:PutCompositeAlarm"], resources=[f"arn:{self.partition}:cloudwatch:{self.region}:{self.account}:alarm:*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:DescribeAlarms", "cloudwatch:ListMetrics", "bedrock:ListInferenceProfiles", "bedrock:ListTagsForResource"],
                                               resources=["*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["events:PutEvents"], resources=[hub_bus_arn]))
        env = {"TAL_PREFIX": p, "HUB_BUS_ARN": hub_bus_arn, "AUTO_DISCOVER": str(s.auto_discover).lower(), "STATIC_MODELS": json.dumps(s.models),
               "GUARDRAILS": json.dumps(s.guardrails), "THROTTLE_THRESHOLD": str(s.throttle_threshold), "SERVER_ERROR_THRESHOLD": str(s.server_error_threshold),
               "LATENCY_ALARM": str(s.latency_alarm).lower(), "GUARDRAIL_BLOCK_PCT": str(s.guardrail_block_pct)}
        fn = _lambda.Function(self, "Reconciler", function_name=f"{p}-reconciler", runtime=_lambda.Runtime.PYTHON_3_14, architecture=_lambda.Architecture.ARM_64,
                              role=role, handler="tal_advisor.spoke.handler.handler", timeout=Duration.minutes(5), memory_size=256, code=self._code(),
                              environment=env, log_group=log)
        events.Rule(self, "ReconcileSchedule", rule_name=f"{p}-reconcile", schedule=events.Schedule.rate(Duration.minutes(s.discovery_minutes)),
                    targets=[targets.LambdaFunction(fn, retry_attempts=1)])
        # run once now and after every settings change, so a deployment is monitored immediately; deleting the stack removes the alarms it created
        run = CfnCustomResource(self, "ReconcileNow", service_token=fn.function_arn)
        run.add_property_override("Settings", hashlib.sha1(json.dumps(env, sort_keys=True).encode(), usedforsecurity=False).hexdigest()[:12])
        if s.standalone:
            run.add_property_override("CodeKey", self.code_key.value_as_string)       # new code: reconcile again
        run.node.add_dependency(role)
        run.node.add_dependency(log)
