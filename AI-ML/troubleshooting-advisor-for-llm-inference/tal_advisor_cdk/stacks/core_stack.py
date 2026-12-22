# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Hub stack: event bus -> incident handler -> DynamoDB/S3/SES, plus dashboards. Alarms live in the spoke stack."""
from __future__ import annotations

import json
import os

from aws_cdk import (CfnOutput, Duration, RemovalPolicy, Stack, aws_dynamodb as ddb, aws_events as events,
                     aws_events_targets as targets, aws_iam as iam, aws_lambda as _lambda, aws_logs as logs, aws_s3 as s3,
                     aws_ses as ses, aws_sqs as sqs, aws_ssm as ssm, custom_resources as cr)
from constructs import Construct

from ..settings import Settings
from .dashboards import build as build_dashboards

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


class TalCoreStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, settings: Settings, **kw):
        super().__init__(scope, cid, **kw)
        s = self.s = settings
        p = s.prefix

        # ---- data
        self.table = ddb.Table(self, "Incidents", partition_key=ddb.Attribute(name="PK", type=ddb.AttributeType.STRING),
                               sort_key=ddb.Attribute(name="SK", type=ddb.AttributeType.STRING), billing_mode=ddb.BillingMode.PAY_PER_REQUEST,
                               point_in_time_recovery_specification=ddb.PointInTimeRecoverySpecification(point_in_time_recovery_enabled=True),
                               time_to_live_attribute="ttl", removal_policy=RemovalPolicy.DESTROY)
        self.table.add_global_secondary_index(index_name="GSI1", partition_key=ddb.Attribute(name="GSI1PK", type=ddb.AttributeType.STRING),
                                              sort_key=ddb.Attribute(name="GSI1SK", type=ddb.AttributeType.STRING))
        self.access_logs = s3.Bucket(self, "ReportsAccessLogs", encryption=s3.BucketEncryption.S3_MANAGED, block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                                     enforce_ssl=True, removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True,
                                     object_ownership=s3.ObjectOwnership.BUCKET_OWNER_PREFERRED, lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(s.retention_days))])
        self.bucket = s3.Bucket(self, "Reports", server_access_logs_bucket=self.access_logs, server_access_logs_prefix="reports/", encryption=s3.BucketEncryption.S3_MANAGED, block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                                enforce_ssl=True, removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True,
                                lifecycle_rules=[s3.LifecycleRule(expiration=Duration.days(s.retention_days))])

        # ---- email identities (sandbox accounts can only send to verified addresses)
        if s.create_ses_identities:
            for i, addr in enumerate(sorted({s.sender, *s.recipients})):
                ses.EmailIdentity(self, f"Identity{i}", identity=ses.Identity.email(addr))

        # ---- handler
        self.log_group = logs.LogGroup(self, "HandlerLogs", log_group_name=f"/aws/lambda/{p}-handler", retention=logs.RetentionDays.ONE_MONTH,
                                       removal_policy=RemovalPolicy.DESTROY)
        recipients_param = f"/{p}/notifications/recipients"
        # explicit role: logging limited to this function's own log group instead of the broad AWS managed policy
        self.handler_role_name = f"{p}-handler-role"          # fixed name: spokes in other accounts trust this exact role
        role = iam.Role(self, "HandlerRole", role_name=self.handler_role_name, assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        role.add_to_policy(iam.PolicyStatement(actions=["logs:CreateLogStream", "logs:PutLogEvents"], resources=[f"{self.log_group.log_group_arn}:*"]))
        self.fn = _lambda.Function(
            self, "Handler", function_name=f"{p}-handler", runtime=_lambda.Runtime.PYTHON_3_14, architecture=_lambda.Architecture.ARM_64, role=role,
            handler="tal_advisor.handlers.incident_handler.handler", timeout=Duration.seconds(90), memory_size=256,
            code=_lambda.Code.from_asset(os.path.join(ROOT, "src"), exclude=["**/__pycache__", "**/*.pyc", "tal_advisor/mcp_server"]),
            environment={"TAL_PREFIX": p}, log_group=self.log_group,
            reserved_concurrent_executions=s.handler_concurrency or None)   # optional cap for alarm storms; extra async events wait in Lambda's queue
        # exact actions, the one index, and only the incidents/ prefix (the convenience grants add wildcard actions)
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"],
                                                       resources=[self.table.table_arn, f"{self.table.table_arn}/index/GSI1"]))
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["s3:GetObject", "s3:PutObject"], resources=[self.bucket.arn_for_objects("incidents/*")]))
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["cloudwatch:GetMetricData"], resources=["*"]))
        # other accounts and Regions: only the read-only role each spoke creates for this hub (the spoke's trust policy names this role back)
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[f"arn:{self.partition}:iam::*:role/{p}-reader-*"]))
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["servicequotas:ListServiceQuotas"], resources=["*"]))
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["ssm:GetParameter"], resources=[self.param_arn(f"/{p}/*")]))
        self.fn.add_to_role_policy(iam.PolicyStatement(actions=["ses:SendEmail"], resources=[f"arn:{self.partition}:ses:{self.region}:{self.account}:identity/*"],
                                                       conditions={"StringEquals": {"ses:FromAddress": s.sender}}))

        # ---- events -> handler (with retries and a dead-letter queue). Spokes forward alarm events and inventories to the hub bus.
        dlq = sqs.Queue(self, "EventsDlq", queue_name=f"{p}-events-dlq", enforce_ssl=True, retention_period=Duration.days(14))
        self.dlq = dlq
        self.bus = events.EventBus(self, "HubBus", event_bus_name=f"{p}-hub")
        self._allow_spokes()
        target = targets.LambdaFunction(self.fn, dead_letter_queue=dlq, retry_attempts=2, max_event_age=Duration.hours(1))
        pattern = events.EventPattern(source=["aws.cloudwatch"], detail_type=["CloudWatch Alarm State Change"],
                                      detail={"alarmName": [{"prefix": f"{p}-"}], "state": {"value": ["ALARM", "OK"]}})
        events.Rule(self, "HubAlarmRule", event_bus=self.bus, rule_name=f"{p}-hub-alarm-events", event_pattern=pattern, targets=[target])
        events.Rule(self, "HubInventoryRule", event_bus=self.bus, rule_name=f"{p}-hub-inventory", targets=[target],
                    event_pattern=events.EventPattern(source=["tal.advisor"], detail_type=["WorkloadInventory"]))
        if not s.has_spoke:      # hub only: alarms you create yourself in this account reach the handler directly (with a spoke, its rule forwards them)
            events.Rule(self, "AlarmRule", rule_name=f"{p}-alarm-events", event_pattern=pattern, targets=[target])

        # ---- dashboards
        dash = {}
        if s.create_dashboards:
            overview, inv = build_dashboards(self, prefix=p, models=[], guardrails=s.guardrails, handler_log_group=self.log_group.log_group_name,
                                             handler_function=self.fn.function_name, dlq_name=dlq.queue_name)
            dash = {"overview": overview.dashboard_name, "investigation": inv.dashboard_name}

        # ---- shared configuration + initial recipients (seeded once; change later with the CLI)
        cfg = {"prefix": p, "region": self.region, "table": self.table.table_name, "bucket": self.bucket.bucket_name, "sender": s.sender,
               "recipients_param": recipients_param, "models": s.models, "guardrails": s.guardrails,
               "dashboards": dash, "handler_log_group": self.log_group.log_group_name, "llm_model_id": s.llm_model_id,
               "retention_days": s.retention_days, "adapter": s.adapter, "account": self.account, "hub_bus_arn": self.bus.event_bus_arn,
               "reader_role": f"{p}-reader", "auto_discover": s.auto_discover}
        ssm.StringParameter(self, "Config", parameter_name=f"/{p}/config", string_value=self.to_json_string(cfg))
        seed = cr.AwsSdkCall(service="SSM", action="putParameter", physical_resource_id=cr.PhysicalResourceId.of(f"{p}-recipients"),
                             parameters={"Name": recipients_param, "Type": "String", "Overwrite": True, "Value": json.dumps(sorted(s.recipients))})
        cr.AwsCustomResource(self, "SeedRecipients", on_create=seed, install_latest_aws_sdk=False,
                             on_delete=cr.AwsSdkCall(service="SSM", action="deleteParameter", parameters={"Name": recipients_param}, ignore_error_codes_matching="ParameterNotFound"),
                             policy=cr.AwsCustomResourcePolicy.from_statements([iam.PolicyStatement(actions=["ssm:PutParameter", "ssm:DeleteParameter"],
                                                                                                   resources=[self.param_arn(recipients_param)])]))

        for key, name in dash.items():
            CfnOutput(self, f"{key.capitalize()}Dashboard", value=f"https://{self.region}.console.aws.amazon.com/cloudwatch/home?region={self.region}#dashboards/dashboard/{name}")
        CfnOutput(self, "ConfigParameter", value=f"/{p}/config")
        CfnOutput(self, "HandlerFunction", value=self.fn.function_name)
        CfnOutput(self, "HubBusArn", value=self.bus.event_bus_arn, description="Pass as -c hub_bus_arn=... when deploying a spoke in another account or Region")
        CfnOutput(self, "HubAccountId", value=self.account)

    def param_arn(self, name: str) -> str:
        return f"arn:{self.partition}:ssm:{self.region}:{self.account}:parameter{name}"

    def _allow_spokes(self) -> None:
        """Let spoke accounts send events to the hub bus. Same-account spokes need nothing; others are named by account id or by AWS Organization."""
        st = self.s
        if st.org_id:
            events.CfnEventBusPolicy(self, "OrgSpokes", event_bus_name=self.bus.event_bus_name, statement_id="spokes-in-organization",
                                     statement={"Effect": "Allow", "Principal": "*", "Action": "events:PutEvents", "Resource": self.bus.event_bus_arn,
                                                "Condition": {"StringEquals": {"aws:PrincipalOrgID": st.org_id}}})
        for acct in sorted(set(st.spoke_accounts) - {self.account}):
            events.CfnEventBusPolicy(self, f"Spoke{acct}", event_bus_name=self.bus.event_bus_name, statement_id=f"spoke-{acct}",
                                     statement={"Effect": "Allow", "Principal": {"AWS": acct}, "Action": "events:PutEvents", "Resource": self.bus.event_bus_arn})
