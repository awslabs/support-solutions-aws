// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import { synthHub } from "./hub-template";
import { RenderedStatement, statementsByKey } from "./render-statement";

// The complete IAM grant of the application roles, statement by statement: Sid, Effect, every action, every resource and every
// condition. A test that only looks for the presence of a field lets a wider action or a wildcard resource through, so these tables
// are compared WHOLE: adding, removing or changing any statement of the roles fails here and the change has to be made on purpose
// (and in docs/PERMISSIONS.md). Resources are rendered by render-statement.ts: `{AuditTable.Arn}` is the ARN of a resource of the
// stack, `{AWS::Region}` a pseudo parameter, `{ModelId}` a parameter.

const PARTITION = "arn:{AWS::Partition}";
const IN_REGION = `${PARTITION}:%s:{AWS::Region}:{AWS::AccountId}`;
const arn = (service: string, rest: string) => `${IN_REGION.replace("%s", service)}:${rest}`;
const VIA_SSM = { StringEquals: { "kms:ViaService": "ssm.{AWS::Region}.amazonaws.com" } };
const SCAN_MODEL = "if(ProactiveModelUnset, {ModelId}, {ProactiveModelId})";
const INVOKE = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"];
const SPOKE_ASSUME =
  'if(UseSpokeAccountAllowList, split(",", arn:*:iam::join(":role/MultiAccountQuotaAgentSpokeRole,arn:*:iam::", split(",", {AllowedSpokeAccountIds})):role/MultiAccountQuotaAgentSpokeRole), ["arn:{AWS::Partition}:iam::*:role/MultiAccountQuotaAgentSpokeRole"])';

/** The key of a statement that has no Sid; the table then keys it by its sorted actions, as statementsByKey does. */
const NO_SID = "-";
const statement = (
  key: string,
  effect: "Allow" | "Deny",
  action: string[],
  resource: string[],
  condition?: unknown
): [string, RenderedStatement] => {
  const actions = [...action].sort();
  const sid = key === NO_SID ? undefined : key;
  return [
    sid ?? `actions:${actions.join(",")}`,
    {
      ...(sid ? { Sid: sid } : {}),
      Effect: effect,
      Action: actions,
      Resource: [...resource].sort(),
      ...(condition === undefined ? {} : { Condition: condition }),
    },
  ];
};
const table = (...entries: Array<[string, RenderedStatement]>) => Object.fromEntries(entries);

const AUDIT = ["{AuditTable.Arn}", "{AuditTable.Arn}/index/*"];
const SHARED = [
  statement("ServiceQuotasRead", "Allow", [
    "servicequotas:GetServiceQuota", "servicequotas:GetAWSDefaultServiceQuota", "servicequotas:ListServiceQuotas", "servicequotas:ListServices",
    "servicequotas:ListRequestedServiceQuotaChangeHistory", "servicequotas:ListRequestedServiceQuotaChangeHistoryByQuota",
    "servicequotas:GetRequestedServiceQuotaChange",
  ], ["*"]),
  statement("CloudWatchReadMetricsResourceWildcardRequiredByAwsApi", "Allow", ["cloudwatch:GetMetricStatistics", "cloudwatch:GetMetricData", "cloudwatch:ListMetrics"], ["*"]),
  statement("AuditAppendOnly", "Allow", ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"], AUDIT),
  statement("AuditNeverModified", "Deny", ["dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"], AUDIT),
  statement("StateTable", "Allow", ["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"], ["{StateTable.Arn}"]),
  statement("AssumeSpokeRoles", "Allow", ["sts:AssumeRole", "sts:TagSession"], [SPOKE_ASSUME]),
  // Only the calls the code makes: GetParameter. No GetParameters, no GetParametersByPath.
  statement("ReadStackParameters", "Allow", ["ssm:GetParameter"], [arn("ssm", "parameter/multi-account-quota-agent/{AWS::StackName}/*")]),
  statement("DecryptStackParametersThroughSsm", "Allow", ["kms:Decrypt"], [arn("kms", "key/*")], VIA_SSM),
  statement(NO_SID, "Allow", ["sns:Publish"], ["{AlertingAlertTopic}"]),
  statement(NO_SID, "Allow", ["kms:Decrypt", "kms:GenerateDataKey*"], ["{AlertingAlertsKey.Arn}"]),
  statement("BedrockInvokeScanModel", "Allow", INVOKE, [
    `${PARTITION}:bedrock:{AWS::Region}::foundation-model/${SCAN_MODEL}`,
    arn("bedrock", `inference-profile/${SCAN_MODEL}`),
  ]),
  statement(
    "BedrockInvokeScanModelRouted",
    "Allow",
    INVOKE,
    [`${PARTITION}:bedrock:*::foundation-model/*`, `${PARTITION}:bedrock:::foundation-model/*`],
    { ArnLike: { "bedrock:InferenceProfileArn": `${PARTITION}:bedrock:{AWS::Region}:*:inference-profile/${SCAN_MODEL}` } }
  ),
  statement("AssumeOrgReaderRole", "Allow", ["sts:AssumeRole", "sts:TagSession"], [`${PARTITION}:iam::*:role/MultiAccountQuotaAgentOrgReaderRole`]),
  statement(
    "OrganizationsReadInHubAccount",
    "Allow",
    [
      "organizations:DescribeOrganization", "organizations:ListRoots", "organizations:ListOrganizationalUnitsForParent",
      "organizations:DescribeOrganizationalUnit", "organizations:ListAccounts", "organizations:ListAccountsForParent",
    ],
    ["*"]
  ),
];

/** The agent role: the shared statements, the account registration (the only role that writes parameters), the two function starts and the chat model. */
const AGENT_ROLE = table(
  ...SHARED,
  statement("ManageAccountParameters", "Allow", ["ssm:PutParameter", "ssm:DeleteParameter"], [arn("ssm", "parameter/multi-account-quota-agent/{AWS::StackName}/accounts/*")]),
  statement("EncryptAccountParametersThroughSsm", "Allow", ["kms:Encrypt", "kms:GenerateDataKey"], [arn("kms", "key/*")], VIA_SSM),
  statement("StartFleetScan", "Allow", ["lambda:InvokeFunction"], ["{FleetScanner.Arn}"]),
  statement("StartOrganizationSync", "Allow", ["lambda:InvokeFunction"], ["{OrgSyncOrgSyncFunction.Arn}"]),
  statement("Ec2InstanceTypeLookupResourceWildcardRequiredByAwsApi", "Allow", ["ec2:DescribeInstanceTypes"], ["*"]),
  statement("CloudTrailLookup", "Allow", ["cloudtrail:LookupEvents"], ["*"]),
  statement("TrustedAdvisorRead", "Allow", ["support:DescribeTrustedAdvisorChecks", "support:DescribeTrustedAdvisorCheckResult"], ["*"]),
  statement("ThrottleEventQueries", "Allow", ["logs:DescribeLogGroups", "logs:StartQuery", "logs:GetQueryResults", "logs:StopQuery"], [arn("logs", "log-group:*")]),
  statement("BedrockGuardrail", "Allow", ["bedrock:ApplyGuardrail", "bedrock:GetGuardrail"], [arn("bedrock", "guardrail/{AgentGuardrail.GuardrailId}")]),
  statement(NO_SID, "Allow", ["xray:PutTraceSegments", "xray:PutTelemetryRecords"], ["*"]),
  statement("BedrockInvokeChatModel", "Allow", INVOKE, [
    `${PARTITION}:bedrock:{AWS::Region}::foundation-model/{ModelId}`,
    arn("bedrock", "inference-profile/{ModelId}"),
  ]),
  statement(
    "BedrockInvokeChatModelRouted",
    "Allow",
    INVOKE,
    [`${PARTITION}:bedrock:*::foundation-model/*`, `${PARTITION}:bedrock:::foundation-model/*`],
    { ArnLike: { "bedrock:InferenceProfileArn": `${PARTITION}:bedrock:{AWS::Region}:*:inference-profile/{ModelId}` } }
  ),
  statement(
    "RequestServiceQuotaIncreaseInStackRegion",
    "Allow",
    ["servicequotas:RequestServiceQuotaIncrease"],
    [arn("servicequotas", "*/*")],
    { StringEquals: { "aws:RequestedRegion": "{AWS::Region}" } }
  )
);

/**
 * The scanner role, which the organization sync function runs as: the shared statements, the guardrail check, its dead-letter queue.
 * It holds no parameter write, no kms:Encrypt, no function start, no chat model and no quota increase.
 */
const SCANNER_ROLE = table(
  ...SHARED,
  statement("BedrockGuardrail", "Allow", ["bedrock:ApplyGuardrail"], [arn("bedrock", "guardrail/{AgentGuardrail.GuardrailId}")]),
  statement(NO_SID, "Allow", ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"], ["{FleetScannerScannerDlq.Arn}"]),
  statement(NO_SID, "Allow", ["sqs:SendMessage"], ["{FleetScannerScannerDlq.Arn}"])
);

const EXPORTER_ROLE = table(
  statement("AppendToArchive", "Allow", ["s3:PutObject"], ["{AuditArchiveArchiveBucket.Arn}/audit/*"]),
  statement("UseArchiveKey", "Allow", ["kms:GenerateDataKey", "kms:Decrypt"], ["{AuditArchiveArchiveKey.Arn}"]),
  statement(NO_SID, "Allow", ["sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:GetQueueUrl"], ["{AuditArchiveExporterDlq.Arn}"]),
  statement(NO_SID, "Allow", ["sqs:SendMessage"], ["{AuditArchiveExporterDlq.Arn}"]),
  statement(NO_SID, "Allow", ["dynamodb:ListStreams"], ["*"]),
  statement(NO_SID, "Allow", ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator"], ["{AuditTable.StreamArn}"])
);

describe("IAM statements of the application roles, pinned whole", () => {
  let json: ReturnType<Template["toJSON"]>;

  beforeAll(() => {
    json = synthHub().toJSON();
  });

  const rendered = (rolePrefix: string) => statementsByKey(json as never, rolePrefix);

  test("the agent role holds exactly these statements", () => {
    expect(rendered("AgentRole")).toEqual(AGENT_ROLE);
  });

  test("the scanner role (which the organization sync runs as) holds exactly these statements", () => {
    expect(rendered("ScannerRole")).toEqual(SCANNER_ROLE);
  });

  test("the audit exporter role holds exactly these statements", () => {
    expect(rendered("AuditArchiveExporterRole")).toEqual(EXPORTER_ROLE);
  });

  test("the key use for parameters is the same two statements on the agent and the decrypt alone on the scanner", () => {
    const agent = rendered("AgentRole");
    const scanner = rendered("ScannerRole");
    expect(agent.DecryptStackParametersThroughSsm).toEqual(scanner.DecryptStackParametersThroughSsm);
    expect(agent.DecryptStackParametersThroughSsm.Action).toEqual(["kms:Decrypt"]);
    expect(agent.EncryptAccountParametersThroughSsm.Action).toEqual(["kms:Encrypt", "kms:GenerateDataKey"]);
    expect(scanner.EncryptAccountParametersThroughSsm).toBeUndefined();
    expect(Object.values(scanner).flatMap((entry) => entry.Action)).not.toContain("kms:Encrypt");
  });

  test("the guardrail statements name the one guardrail of the stack, never a wildcard", () => {
    for (const role of ["AgentRole", "ScannerRole"]) {
      const guardrail = rendered(role).BedrockGuardrail;
      expect(guardrail.Resource).toEqual([arn("bedrock", "guardrail/{AgentGuardrail.GuardrailId}")]);
      expect(guardrail.Resource).not.toContain("*");
    }
  });

  test("no Allow of either application role grants an action on every resource unless it is one of the listed read-only API calls", () => {
    const wildcardAllows = (rolePrefix: string) =>
      Object.values(rendered(rolePrefix))
        .filter((entry) => entry.Effect === "Allow" && entry.Resource.includes("*"))
        .map((entry) => entry.Sid ?? entry.Action.join(","))
        .sort();
    expect(wildcardAllows("ScannerRole")).toEqual(["CloudWatchReadMetricsResourceWildcardRequiredByAwsApi", "OrganizationsReadInHubAccount", "ServiceQuotasRead"]);
    expect(wildcardAllows("AgentRole")).toEqual([
      "CloudTrailLookup",
      "CloudWatchReadMetricsResourceWildcardRequiredByAwsApi",
      "Ec2InstanceTypeLookupResourceWildcardRequiredByAwsApi",
      "OrganizationsReadInHubAccount",
      "ServiceQuotasRead",
      "TrustedAdvisorRead",
      "xray:PutTelemetryRecords,xray:PutTraceSegments",
    ]);
  });
});
