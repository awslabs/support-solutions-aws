# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Optional hosted MCP server on Amazon Bedrock AgentCore Runtime (IAM / SigV4 authentication, direct code deployment)."""
from __future__ import annotations

import os

from aws_cdk import CfnOutput, Stack, aws_bedrockagentcore as agentcore, aws_iam as iam, aws_s3_assets as s3assets, aws_ssm as ssm
from constructs import Construct

from ..settings import Settings

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")


class HostedMcpStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, settings: Settings, core, **kw):
        super().__init__(scope, cid, **kw)
        s, acct, region, part = settings, self.account, self.region, self.partition
        bundle = os.path.join(ROOT, "build", "mcp-bundle")
        if not os.path.isfile(os.path.join(bundle, "main.py")) and not self.node.try_get_context("destroying"):
            raise RuntimeError("Run `python scripts/build_mcp_bundle.py` before deploying the hosted MCP stack")
        os.makedirs(bundle, exist_ok=True)

        role = iam.Role(self, "McpRole", role_name=f"{s.prefix}-mcp-role", assumed_by=iam.ServicePrincipal("bedrock-agentcore.amazonaws.com", conditions={"StringEquals": {"aws:SourceAccount": acct}}))
        # application permissions: read-only, plus re-sending a stored report and the optional ask_tal model call
        role.add_to_policy(iam.PolicyStatement(actions=["dynamodb:GetItem", "dynamodb:Query"], resources=[core.table.table_arn, f"{core.table.table_arn}/index/GSI1"]))
        role.add_to_policy(iam.PolicyStatement(actions=["s3:GetObject"], resources=[core.bucket.arn_for_objects("incidents/*")]))
        role.add_to_policy(iam.PolicyStatement(actions=["ssm:GetParameter"], resources=[f"arn:{part}:ssm:{region}:{acct}:parameter/{s.prefix}/*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:GetMetricData", "cloudwatch:DescribeAlarms"], resources=["*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["servicequotas:ListServiceQuotas"], resources=["*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["sts:AssumeRole"], resources=[f"arn:{part}:iam::*:role/{s.prefix}-reader-*"]))   # diagnose workloads in other accounts and Regions
        role.add_to_policy(iam.PolicyStatement(actions=["ses:SendEmail"], resources=[f"arn:{part}:ses:{region}:{acct}:identity/*"],
                                               conditions={"StringEquals": {"ses:FromAddress": s.sender}}))
        llm = s.llm_model_id
        foundation = llm.split(".", 1)[1] if llm.startswith(("global.", "us.", "eu.", "apac.")) else llm
        role.add_to_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[f"arn:{part}:bedrock:*::foundation-model/{foundation}",
                                                                                           f"arn:{part}:bedrock:{region}:{acct}:inference-profile/{llm}"]))
        # operational permissions the runtime needs
        role.add_to_policy(iam.PolicyStatement(actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
                                               resources=[f"arn:{part}:logs:{region}:{acct}:log-group:/aws/bedrock-agentcore/runtimes/*", f"arn:{part}:logs:{region}:{acct}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*"]))
        role.add_to_policy(iam.PolicyStatement(actions=["logs:DescribeLogGroups"], resources=[f"arn:{part}:logs:{region}:{acct}:log-group:*"]))

        code = s3assets.Asset(self, "McpCode", path=bundle)
        code.grant_read(role)
        runtime = agentcore.CfnRuntime(
            self, "McpRuntime", agent_runtime_name=f"{s.prefix.replace('-', '_')}_mcp", description="Troubleshooting Advisor for LLM Inference MCP server (read-only tools)",
            role_arn=role.role_arn, network_configuration=agentcore.CfnRuntime.NetworkConfigurationProperty(network_mode="PUBLIC"),
            protocol_configuration="MCP",
            agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(code_configuration=agentcore.CfnRuntime.CodeConfigurationProperty(
                code=agentcore.CfnRuntime.CodeProperty(s3=agentcore.CfnRuntime.S3LocationProperty(bucket=code.s3_bucket_name, prefix=code.s3_object_key)),
                runtime="PYTHON_3_12", entry_point=["main.py"])),
            environment_variables={"TAL_PREFIX": s.prefix, "AWS_REGION": region, "FASTMCP_LOG_LEVEL": "WARNING"})
        runtime.node.add_dependency(role)
        ssm.StringParameter(self, "RuntimeArnParam", parameter_name=f"/{s.prefix}/mcp/runtime_arn", string_value=runtime.attr_agent_runtime_arn)
        CfnOutput(self, "RuntimeArn", value=runtime.attr_agent_runtime_arn)
        CfnOutput(self, "RuntimeId", value=runtime.attr_agent_runtime_id)
