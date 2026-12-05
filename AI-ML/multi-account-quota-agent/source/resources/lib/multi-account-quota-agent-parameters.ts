// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { CfnParameter, CfnParameterProps, Stack } from "aws-cdk-lib";

/** Plug-ins switched on by default; the JSON shape is documented in docs/PLUGINS.md. */
export const DEFAULT_PLUGINS = JSON.stringify([{ id: "bedrock_usage" }, { id: "trusted_advisor" }, { id: "sns_notifier" }]);

/**
 * The literal default of the ModelId parameter. The template compares ModelId with it (condition ModelIsDefault) to decide
 * whether the built-in list price of the default model applies; a jest test pins this constant to the parameter default.
 */
export const DEFAULT_MODEL_ID = "global.anthropic.claude-sonnet-4-6";
/**
 * The built-in list price of the default model, in US dollars per million input and output tokens (the entry of the default model
 * id in scripts/pricing.json, which carries the source and the date; a jest test keeps the two equal). The template applies
 * them only to the default model id while the price parameter is 0.
 */
export const DEFAULT_MODEL_INPUT_USD_PER_MILLION = "3";
export const DEFAULT_MODEL_OUTPUT_USD_PER_MILLION = "15";

const VALID_LOG_RETENTION_DAYS = [1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653];

/** Every deploy-time knob of the stack, created once so the constructs can share them. */
export interface MultiAccountQuotaAgentParameters {
  allowQuotaIncrease: CfnParameter;
  alertEmail: CfnParameter;
  mfaMode: CfnParameter;
  retainAuditData: CfnParameter;
  auditRetentionDays: CfnParameter;
  auditLockMode: CfnParameter;
  inputUsdPerMillion: CfnParameter;
  outputUsdPerMillion: CfnParameter;
  bedrockHourlyUsdThreshold: CfnParameter;
  monthlyBudgetUsd: CfnParameter;
  agentReservedConcurrency: CfnParameter;
  logRetentionDays: CfnParameter;
  plugins: CfnParameter;
  fleetScanEnabled: CfnParameter;
  fleetScanSchedule: CfnParameter;
  fleetScanModelMaxPerDay: CfnParameter;
  scanRegions: CfnParameter;
  allowedSpokeAccountIds: CfnParameter;
  allowedOrganizationIds: CfnParameter;
  orgSyncSchedule: CfnParameter;
  spokeTemplateUrl: CfnParameter;
  modelId: CfnParameter;
  proactiveModelId: CfnParameter;
  userDailyMaxRequests: CfnParameter;
  userDailyMaxTokens: CfnParameter;
}

export function createParameters(stack: Stack): MultiAccountQuotaAgentParameters {
  const text = (id: string, description: string, options: CfnParameterProps = {}) =>
    new CfnParameter(stack, id, { type: "String", description, ...options });
  const number = (id: string, description: string, def: number, minValue: number) =>
    new CfnParameter(stack, id, { type: "Number", description, default: def, minValue });

  return {
    allowQuotaIncrease: text("AllowQuotaIncrease", "Allow members of the approver group to submit quota increase requests through the agent", {
      default: "false",
      allowedValues: ["true", "false"],
    }),
    alertEmail: text("AlertEmail", "Optional e-mail address for alarm and budget notifications (leave empty to skip)", {
      default: "",
      allowedPattern: "^$|^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$",
    }),
    mfaMode: text("MfaMode", "Multi-factor authentication for Cognito users", {
      default: "OPTIONAL",
      allowedValues: ["OFF", "OPTIONAL", "REQUIRED"],
    }),
    retainAuditData: text(
      "RetainAuditData",
      "Yes keeps deletion protection on the audit table. The audit table and the audit archive bucket are never deleted with the stack either way",
      { default: "Yes", allowedValues: ["Yes", "No"] }
    ),
    auditRetentionDays: number("AuditRetentionDays", "Days audit records stay in the table and under Object Lock in the archive bucket", 400, 1),
    auditLockMode: text("AuditLockMode", "S3 Object Lock mode of the audit archive. COMPLIANCE cannot be shortened or removed by anyone, including the root user", {
      default: "GOVERNANCE",
      allowedValues: ["GOVERNANCE", "COMPLIANCE"],
    }),
    inputUsdPerMillion: number("InputUsdPerMillion", "List price in US dollars per million input tokens of the model in ModelId. The spend alarm and the cost estimate under each answer use it. Enter 0 to use the built-in list price when ModelId is the default model; for any other model 0 means no cost estimate and leaves the model out of the spend alarm. Enter exactly 0: a longer spelling of zero such as 0.000 is not recognized as 0, so the default model would then have no price. When you change ModelId, enter the new model's price from the Amazon Bedrock pricing page.", 0, 0),
    outputUsdPerMillion: number("OutputUsdPerMillion", "List price in US dollars per million output tokens of the model in ModelId. The spend alarm and the cost estimate under each answer use it. Enter 0 to use the built-in list price when ModelId is the default model; for any other model 0 means no cost estimate and leaves the model out of the spend alarm. Enter exactly 0: a longer spelling of zero such as 0.000 is not recognized as 0, so the default model would then have no price. When you change ModelId, enter the new model's price from the Amazon Bedrock pricing page.", 0, 0),
    bedrockHourlyUsdThreshold: number("BedrockHourlyUsdThreshold", "Alarm when Bedrock spend of the configured models exceeds this amount in one hour", 10, 0),
    monthlyBudgetUsd: number("MonthlyBudgetUsd", "Monthly account cost budget; notifies at 50, 80 and 100 percent when AlertEmail is set", 150, 1),
    agentReservedConcurrency: number("AgentReservedConcurrency", "Reserved concurrency of the agent function; caps parallel model spend. The fleet scanner reserves 1 more and Lambda keeps 100 executions of the account limit unreserved, so the account needs a Lambda concurrency limit of at least 101 plus this value (111 with the default 10). 0 skips the reservation of the agent and the scanner (needed when the account limit is below 111)", 10, 0),
    logRetentionDays: new CfnParameter(stack, "LogRetentionDays", {
      type: "Number",
      description: "Retention of every CloudWatch log group of the stack, in days",
      default: "30",
      allowedValues: VALID_LOG_RETENTION_DAYS.map(String),
    }),
    plugins: text("Plugins", "JSON list of enabled plug-ins (QS_PLUGINS). See docs/PLUGINS.md", { default: DEFAULT_PLUGINS }),
    fleetScanEnabled: text("FleetScanEnabled", "Run the scheduled fleet scan across the hub and all registered accounts", {
      default: "true",
      allowedValues: ["true", "false"],
    }),
    fleetScanSchedule: text("FleetScanSchedule", "EventBridge schedule expression of the fleet scan; every 3 hours by default, which also refreshes the cached quota lists that stay fresh for 4 hours", {
      default: "rate(3 hours)",
      allowedPattern: "^(rate|cron)\\(.+\\)$",
    }),
    fleetScanModelMaxPerDay: number("FleetScanModelMaxPerDay", "Maximum model calls per day made by the fleet scan", 4, 0),
    // Every repeat in the pattern has an upper bound. A parameter value holds at most 4,096 bytes, which is 585 names of the shortest shape, so the list bound of 584 more names refuses nothing that CloudFormation would accept.
    scanRegions: text(
      "ScanRegions",
      "Optional comma-separated regions the fleet scan and the pipeline cover by default (SCAN_REGIONS). Empty scans the region of this stack only",
      { default: "", allowedPattern: "^$|^[a-z]{2}(-[a-z]+){1,16}-[0-9](,[a-z]{2}(-[a-z]+){1,16}-[0-9]){0,584}$" }
    ),
    allowedSpokeAccountIds: text(
      "AllowedSpokeAccountIds",
      "Optional comma-separated 12-digit account ids, at most 25, the hub may assume the spoke role in. Empty allows the spoke role name in any account. With AllowedOrganizationIds set the list is enforced by Multi-Account Quota Agent, not by IAM.",
      { default: "", allowedPattern: "^$|^[0-9]{12}(,[0-9]{12}){0,24}$" }
    ),
    allowedOrganizationIds: text(
      "AllowedOrganizationIds",
      "Optional comma-separated AWS Organizations ids (o-xxxxxxxxxx), at most 10, that may be registered by organization id. Organization onboarding is disabled when this is empty. Organization ids cannot be written into IAM resource ARNs, so when this is set the hub roles may assume the spoke role name in any account and the agent itself enforces the lists; removing an id from this list stops the use of that organization's imported accounts at once. This does not replace the trust of the spoke role. With this set, AllowedSpokeAccountIds is enforced by Multi-Account Quota Agent, not by IAM.",
      { default: "", allowedPattern: "^$|^o-[a-z0-9]{10,32}(,o-[a-z0-9]{10,32}){0,9}$" }
    ),
    orgSyncSchedule: text(
      "OrgSyncSchedule",
      "EventBridge schedule of the organization sync that imports new accounts and marks accounts that left. Only active while AllowedOrganizationIds is set. Use Sync in the console after rolling out the onboarding stack.",
      { default: "rate(1 day)", allowedPattern: "^(rate|cron)\\(.+\\)$" }
    ),
    spokeTemplateUrl: text("SpokeTemplateUrl", "Optional HTTPS URL of the published spoke template, shown to users who register accounts", {
      default: "",
      allowedPattern: "^$|^https://.+$",
    }),
    modelId: text("ModelId", "Amazon Bedrock model id or inference profile id for chat. Free text: look up the id of the model you want (see docs/MODELS.md; in the console use the Amazon Bedrock model catalog, or run aws bedrock list-inference-profiles and aws bedrock list-foundation-models) and paste it here. Your account needs model access to it in the stack Region and it must support tool use over the Converse API. The default is the global Claude Sonnet 4.6 inference profile; the model card of Claude Sonnet 4.6 lists this global profile id, so check the card for the Regions your account can call it from. A global profile may process requests in any supported commercial Region. Use a geography prefix such as us. eu. au. or jp. to keep processing inside one geography. When you change it, also set InputUsdPerMillion and OutputUsdPerMillion, or leave them at 0 to show no cost estimate for a model other than the default.", {
      default: "global.anthropic.claude-sonnet-4-6",
      allowedPattern: "^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$",
      maxLength: 128,
      constraintDescription: "Use a Bedrock model id (provider.model) or an inference profile id (prefix.provider.model), at most 128 characters; see docs/MODELS.md.",
    }),
    proactiveModelId: text("ProactiveModelId", "Optional. Model for the fleet scan summary and for event analyses, in the same formats as ModelId. Leave empty to use ModelId. A cheaper model saves little: the scan makes at most FleetScanModelMaxPerDay calls a day. The model needs tool use if you add your own event rule (see docs/OPERATIONS.md). The spend alarm does not count this model unless it is the same as ModelId.", {
      default: "",
      allowedPattern: "^$|^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$",
      maxLength: 128,
      constraintDescription: "Use a Bedrock model id (provider.model) or an inference profile id (prefix.provider.model), at most 128 characters; see docs/MODELS.md.",
    }),
    userDailyMaxRequests: number("UserDailyMaxRequests", "Chat and pipeline requests one user may make per day", 300, 1),
    userDailyMaxTokens: number("UserDailyMaxTokens", "Model tokens one user may consume per day", 1500000, 1),
  };
}
