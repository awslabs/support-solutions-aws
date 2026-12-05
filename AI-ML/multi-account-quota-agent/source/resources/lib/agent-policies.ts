// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Aws, aws_dynamodb as dynamodb, aws_iam as iam, CfnCondition, Fn, Token } from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";

export const SPOKE_ROLE_NAME = "MultiAccountQuotaAgentSpokeRole";

/** Statements shared by every role that works with the Multi-Account Quota Agent tables, accounts and models. */

export function grantAuditAppend(role: iam.IRole, auditTable: dynamodb.ITable): void {
  const resources = [auditTable.tableArn, `${auditTable.tableArn}/index/*`];
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "AuditAppendOnly",
      actions: ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"],
      resources,
    })
  );
  // An explicit deny wins over any allow added later or attached elsewhere: audit records are never changed.
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "AuditNeverModified",
      effect: iam.Effect.DENY,
      actions: ["dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"],
      resources,
    })
  );
}

export function grantStateTable(role: iam.IRole, stateTable: dynamodb.ITable): void {
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "StateTable",
      // No Scan and no BatchWriteItem: the account registry is listed with a Query on its partition (pk REGISTRY, sk
      // prefixes ACCOUNT#, ORG# and ORGOU#) and read back with BatchGetItem, workload items are read with Query, GetItem and
      // BatchGetItem and written one item at a time, so a full table read is never needed.
      actions: [
        "dynamodb:GetItem",
        "dynamodb:BatchGetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
      ],
      resources: [stateTable.tableArn],
    })
  );
}

/** Read-only calls the quota tools make in the account the role lives in. */
export function grantQuotaReadAccess(role: iam.IRole): void {
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "ServiceQuotasRead",
      actions: [
        "servicequotas:GetServiceQuota",
        "servicequotas:GetAWSDefaultServiceQuota",
        "servicequotas:ListServiceQuotas",
        "servicequotas:ListServices",
        "servicequotas:ListRequestedServiceQuotaChangeHistory",
        "servicequotas:ListRequestedServiceQuotaChangeHistoryByQuota",
        "servicequotas:GetRequestedServiceQuotaChange",
      ],
      resources: ["*"],
    })
  );
  // CloudWatch read APIs do not support resource-level permissions.
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "CloudWatchReadMetricsResourceWildcardRequiredByAwsApi",
      actions: ["cloudwatch:GetMetricStatistics", "cloudwatch:GetMetricData", "cloudwatch:ListMetrics"],
      resources: ["*"],
    })
  );
}

/** The model a Bedrock invoke grant is for: the chat model (`Chat`) or the model of the fleet scan and event analyses (`Scan`). */
export interface BedrockModelSlot {
  slot: "Chat" | "Scan";
  /** The model id or inference profile id, as the raw parameter token (or the Fn::If token of the effective scan model). */
  id: string;
}

/**
 * Invoke permission for ONE configured model, derived from its id with no parsing of the id.
 *
 * Two statements, both on bedrock:InvokeModel and bedrock:InvokeModelWithResponseStream (the Converse and ConverseStream
 * APIs are authorized by these two actions; there are no separate bedrock:Converse actions):
 * - `BedrockInvoke<Slot>Model` names the foundation model of the stack Region and the inference profile of the account
 *   under the id; the one that does not exist for the given id is harmless.
 * - `BedrockInvoke<Slot>ModelRouted` lets the call reach the foundation models an inference profile routes to, in any
 *   Region (and the Region-less foundation-model ARN a global profile needs), only through that one profile id in the
 *   stack Region: the bedrock:InferenceProfileArn condition is present on those evaluations only, so a direct call to a
 *   foundation model never matches it. The account field is a wildcard because the profile ARN is printed with an
 *   account id on some documentation pages and with an empty account field on another; one `*` matches both forms.
 *
 * The statements live in a managed policy attached to the role, so the 10,240 character limit of the inline policies of
 * the role is not consumed.
 */
export function grantBedrockInvoke(scope: Construct, role: iam.IRole, model: BedrockModelSlot): iam.ManagedPolicy {
  const actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"];
  const partition = Aws.PARTITION;
  const policy = new iam.ManagedPolicy(scope, `BedrockInvoke${model.slot}`, {
    description: `Invoke permission for the ${model.slot === "Chat" ? "chat" : "scan"} model of Multi-Account Quota Agent`,
    roles: [role],
    statements: [
      new iam.PolicyStatement({
        sid: `BedrockInvoke${model.slot}Model`,
        actions,
        resources: [
          `arn:${partition}:bedrock:${Aws.REGION}::foundation-model/${model.id}`,
          `arn:${partition}:bedrock:${Aws.REGION}:${Aws.ACCOUNT_ID}:inference-profile/${model.id}`,
        ],
      }),
      new iam.PolicyStatement({
        sid: `BedrockInvoke${model.slot}ModelRouted`,
        actions,
        resources: [`arn:${partition}:bedrock:*::foundation-model/*`, `arn:${partition}:bedrock:::foundation-model/*`],
        conditions: { ArnLike: { "bedrock:InferenceProfileArn": `arn:${partition}:bedrock:${Aws.REGION}:*:inference-profile/${model.id}` } },
      }),
    ],
  });
  NagSuppressions.addResourceSuppressions(policy, [
    {
      id: "AwsSolutions-IAM5",
      reason:
        "Bedrock foundation-model ARNs of the destination Regions of an inference profile cannot be listed; the bedrock:InferenceProfileArn condition pins them to the configured profile",
    },
  ]);
  return policy;
}

export interface SpokeAccessProps {
  spokeRoleName: string;
  /** Comma-separated account ids from the AllowedSpokeAccountIds parameter. */
  allowedAccountIds: string;
  /**
   * UseSpokeAccountAllowList: the list is non-empty and no organization is listed. With organizations listed, organization ids
   * cannot be written into IAM resource ARNs, so the roles may assume the spoke role name in any account and the registry
   * enforces the account list (ALLOWED_SPOKE_ACCOUNT_IDS).
   */
  hasAllowedAccountIds: CfnCondition;
  ssmPrefix: string;
}

/**
 * Lets the role assume the spoke role in other accounts and read the external ids registered for them.
 *
 * With an allow list the resource list is rebuilt from the comma-separated parameter inside the template: the ids are
 * split, joined back with the ARN text between them, and split into one ARN per account. CloudFormation needs a literal
 * Fn::Join delimiter, so the partition is written as a wildcard in these ARNs; account ids already pin the partition.
 */
export function grantSpokeAccess(role: iam.IRole, props: SpokeAccessProps): void {
  const roleSuffix = `:role/${props.spokeRoleName}`;
  const wildcard = [`arn:${Aws.PARTITION}:iam::*${roleSuffix}`];
  const accountIds = Fn.split(",", props.allowedAccountIds);
  const allowListed = Fn.split(",", `arn:*:iam::${Fn.join(`${roleSuffix},arn:*:iam::`, accountIds)}${roleSuffix}`);
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "AssumeSpokeRoles",
      actions: ["sts:AssumeRole", "sts:TagSession"],
      resources: Token.asList(Fn.conditionIf(props.hasAllowedAccountIds.logicalId, allowListed, wildcard)),
    })
  );

  const parameterArn = (path: string) => `arn:${Aws.PARTITION}:ssm:${Aws.REGION}:${Aws.ACCOUNT_ID}:parameter${path}`;
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "ReadStackParameters",
      // Only GetParameter is called (one parameter per account, by name); the inventory test of the Python tests keeps this list equal
      // to the calls the code makes.
      actions: ["ssm:GetParameter"],
      resources: [parameterArn(`${props.ssmPrefix}/*`)],
    })
  );
  // SecureString parameters are encrypted with the AWS managed key for SSM or a key of this account; the condition
  // limits their use to calls made through SSM.
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "DecryptStackParametersThroughSsm",
      actions: ["kms:Decrypt"],
      resources: [`arn:${Aws.PARTITION}:kms:${Aws.REGION}:${Aws.ACCOUNT_ID}:key/*`],
      conditions: { StringEquals: { "kms:ViaService": `ssm.${Aws.REGION}.amazonaws.com` } },
    })
  );
}

/** Registering an account stores its external id; removing it deletes the parameter. */
export function grantAccountRegistration(role: iam.IRole, ssmPrefix: string): void {
  const accountParameters = `arn:${Aws.PARTITION}:ssm:${Aws.REGION}:${Aws.ACCOUNT_ID}:parameter${ssmPrefix}/accounts/*`;
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "ManageAccountParameters",
      // PutParameter without tags and DeleteParameter are the only writes the registry makes.
      actions: ["ssm:PutParameter", "ssm:DeleteParameter"],
      resources: [accountParameters],
    })
  );
  role.addToPrincipalPolicy(
    new iam.PolicyStatement({
      sid: "EncryptAccountParametersThroughSsm",
      actions: ["kms:Encrypt", "kms:GenerateDataKey"],
      resources: [`arn:${Aws.PARTITION}:kms:${Aws.REGION}:${Aws.ACCOUNT_ID}:key/*`],
      conditions: { StringEquals: { "kms:ViaService": `ssm.${Aws.REGION}.amazonaws.com` } },
    })
  );
}
