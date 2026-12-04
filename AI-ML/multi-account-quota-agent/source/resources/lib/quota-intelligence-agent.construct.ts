// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  Annotations,
  Aws,
  aws_apigateway as apigateway,
  aws_bedrock as bedrock,
  aws_cloudwatch as cloudwatch,
  aws_cognito as cognito,
  aws_dynamodb as dynamodb,
  aws_iam as iam,
  aws_kms as kms,
  aws_lambda as lambda,
  aws_s3 as s3,
  aws_wafv2 as wafv2,
  CfnCondition,
  CfnParameter,
  Duration,
  Fn,
  RemovalPolicy,
  Token,
} from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import { createHash } from "crypto";
import { Construct } from "constructs";
import { Alerting } from "./alerting.construct";
import {
  SPOKE_ROLE_NAME,
  SpokeAccessProps,
  grantAccountRegistration,
  grantAuditAppend,
  grantBedrockInvoke,
  grantQuotaReadAccess,
  grantSpokeAccess,
  grantStateTable,
} from "./agent-policies";
import { AuditArchive } from "./audit-archive.construct";
import { FleetScanner } from "./fleet-scanner.construct";
import { managedLogGroup } from "./log-groups";
import { organizationEnvironment } from "./org-access";
import { wireOrganizations } from "./org-sync.construct";
import { agentCode } from "./python-bundling";
import { DEFAULT_MODEL_ID, DEFAULT_MODEL_INPUT_USD_PER_MILLION, DEFAULT_MODEL_OUTPUT_USD_PER_MILLION, ServiceQuotaAgentParameters } from "./service-quota-agent-parameters";
import { readDefaultScanServices } from "./service-catalog";

export const APPROVER_GROUP = "quota-approvers";
export const VIEWER_GROUP = "quota-viewers";
const API_STAGE = "prod";
const AGENT_METRICS_NAMESPACE = "QuotaMonitor/Agent";
const CORS_HEADERS = ["Content-Type", "Authorization", "X-Amz-Date", "X-Amz-Security-Token", "X-Correlation-Id"];
/** API Gateway cuts an integration at 29 seconds, so latency alarms fire a little earlier, at 25 seconds. */
const GATEWAY_ALARM_MS = 25_000;

/** The effective list price of the chat model, as CloudFormation tokens: "0" means unpriced. */
interface ChatModelPrice {
  input: string;
  output: string;
}

export interface QuotaIntelligenceAgentProps {
  parameters: ServiceQuotaAgentParameters;
  userPool: cognito.IUserPool;
  /** The single browser origin allowed to call the API (the CloudFront URL of the console). */
  allowedOrigin: string;
  accessLogsBucket: s3.IBucket;
  /** Defaults to the bundled agent sources; tests pass a stub. */
  code?: lambda.Code;
  /** Defaults to the services marked as default in the service catalog. */
  scanServices?: string[];
}

/**
 * The Multi-Account Quota Agent backend: agent API, audit trail, state, fleet scanner, alerts and cost controls.
 *
 * Everything that runs code shares one bundle (the agent, the audit exporter and the fleet scanner differ only by
 * handler) and every function writes to a log group that is encrypted and expires.
 */
export class QuotaIntelligenceAgent extends Construct {
  public readonly agentFunction: lambda.Function;
  public readonly agentRole: iam.Role;
  public readonly api: apigateway.RestApi;
  public readonly auditTable: dynamodb.Table;
  public readonly stateTable: dynamodb.Table;
  public readonly archive: AuditArchive;
  public readonly scanner: FleetScanner;
  public readonly alerting: Alerting;
  public readonly guardrailVersion: bedrock.CfnGuardrailVersion;
  /** The chat model id as deployed (the ModelId parameter), for the EffectiveModelId output. */
  public readonly effectiveModelId: string;
  /** The model id of the fleet scan summary and event analyses: ProactiveModelId, or ModelId while that is empty. Never empty. */
  public readonly effectiveProactiveModelId: string;
  /** Name of the OrgSync function (it exists in every deployment; its schedule is on only while AllowedOrganizationIds is set). */
  public orgSyncFunctionName = "";
  public readonly ssmPrefix = `/service-quota-agent/${Aws.STACK_NAME}`;

  constructor(scope: Construct, id: string, props: QuotaIntelligenceAgentProps) {
    super(scope, id);
    const params = props.parameters;
    const code = props.code ?? agentCode();

    const logsKey = this.createLogsKey();
    this.alerting = new Alerting(this, "Alerting", { alertEmail: params.alertEmail, monthlyBudgetUsd: params.monthlyBudgetUsd });
    // Organization onboarding is on while AllowedOrganizationIds names at least one organization.
    const hasAllowedOrganizations = new CfnCondition(this, "HasAllowedOrganizations", {
      expression: Fn.conditionNot(Fn.conditionEquals(params.allowedOrganizationIds.valueAsString, "")),
    });
    // IAM enforces AllowedSpokeAccountIds only while no organization is listed: organization ids cannot be written into IAM
    // resource ARNs, so with organizations the hub roles may assume the spoke role name anywhere and the registry enforces
    // both lists.
    const useSpokeAccountAllowList = new CfnCondition(this, "UseSpokeAccountAllowList", {
      expression: Fn.conditionAnd(
        Fn.conditionNot(Fn.conditionEquals(params.allowedSpokeAccountIds.valueAsString, "")),
        Fn.conditionEquals(params.allowedOrganizationIds.valueAsString, "")
      ),
    });
    const spokeAccess: SpokeAccessProps = {
      spokeRoleName: SPOKE_ROLE_NAME,
      allowedAccountIds: params.allowedSpokeAccountIds.valueAsString,
      hasAllowedAccountIds: useSpokeAccountAllowList,
      ssmPrefix: this.ssmPrefix,
    };

    // Model settings. No condition parses a model id. The built-in list price (3 and 15 USD per million
    // tokens, the entry of scripts/pricing.json for the default model) applies only to the literal default id with the price
    // parameter left at 0, so changing ModelId can never leave another model priced as the default.
    const proactiveModelUnset = new CfnCondition(this, "ProactiveModelUnset", {
      expression: Fn.conditionEquals(params.proactiveModelId.valueAsString, ""),
    });
    const modelIsDefault = new CfnCondition(this, "ModelIsDefault", {
      expression: Fn.conditionEquals(params.modelId.valueAsString, DEFAULT_MODEL_ID),
    });
    // The Number parameter reaches the template as text, and a customer may type 0, 0.0 or 0.00. Any other spelling of zero (0.000,
    // 00) is a set price of zero: the default model then has no built-in price. A Number parameter takes no AllowedPattern (it applies to
    // String parameters), so the parameter description tells the customer to enter exactly 0, and a test documents the behaviour.
    const priceUnset = (id: string, parameter: CfnParameter) =>
      new CfnCondition(this, id, {
        expression: Fn.conditionOr(
          Fn.conditionEquals(parameter.valueAsString, "0"),
          Fn.conditionEquals(parameter.valueAsString, "0.0"),
          Fn.conditionEquals(parameter.valueAsString, "0.00")
        ),
      });
    const inputPriceUnset = priceUnset("InputPriceUnset", params.inputUsdPerMillion);
    const outputPriceUnset = priceUnset("OutputPriceUnset", params.outputUsdPerMillion);
    const useDefaultInputPrice = new CfnCondition(this, "UseDefaultInputPrice", {
      expression: Fn.conditionAnd(modelIsDefault, inputPriceUnset),
    });
    const useDefaultOutputPrice = new CfnCondition(this, "UseDefaultOutputPrice", {
      expression: Fn.conditionAnd(modelIsDefault, outputPriceUnset),
    });
    this.effectiveModelId = params.modelId.valueAsString;
    this.effectiveProactiveModelId = Token.asString(
      Fn.conditionIf(proactiveModelUnset.logicalId, params.modelId.valueAsString, params.proactiveModelId.valueAsString)
    );
    const effectivePrice = (unset: CfnCondition, parameter: CfnParameter, builtIn: string) =>
      Token.asString(Fn.conditionIf(unset.logicalId, builtIn, parameter.valueAsString));
    // The same two tokens feed the environment of the agent and the spend alarm, so the console and the alarm cannot disagree.
    const chatInputPrice = effectivePrice(useDefaultInputPrice, params.inputUsdPerMillion, DEFAULT_MODEL_INPUT_USD_PER_MILLION);
    const chatOutputPrice = effectivePrice(useDefaultOutputPrice, params.outputUsdPerMillion, DEFAULT_MODEL_OUTPUT_USD_PER_MILLION);

    //=============================================================================================
    // Tables
    //=============================================================================================
    this.stateTable = new dynamodb.Table(this, "StateTable", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "sk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: "ttl",
      // The registry and the workload definitions are authored data, so the table is recoverable.
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    this.auditTable = this.createAuditTable(params);

    //=============================================================================================
    // Guardrail (the models are stack parameters read from the environment; there is no SSM model parameter)
    //=============================================================================================
    const guardrail = this.createGuardrail();
    this.guardrailVersion = new bedrock.CfnGuardrailVersion(this, `GuardrailVersion${guardrailFingerprint(guardrail)}`, {
      guardrailIdentifier: guardrail.attrGuardrailId,
      description: "Published by the stack; Lambda references this immutable version, never DRAFT",
    });
    const guardrailArn = `arn:${Aws.PARTITION}:bedrock:${Aws.REGION}:${Aws.ACCOUNT_ID}:guardrail/${guardrail.attrGuardrailId}`;

    //=============================================================================================
    // Shared Lambda environment and the three functions that use the bundle
    //=============================================================================================
    const sharedEnvironment: Record<string, string> = {
      HUB_ACCOUNT_ID: Aws.ACCOUNT_ID,
      SPOKE_ROLE_NAME,
      SSM_PREFIX: this.ssmPrefix,
      SPOKE_TEMPLATE_URL: params.spokeTemplateUrl.valueAsString,
      DEFAULT_REGION: Aws.REGION,
      SCAN_REGIONS: params.scanRegions.valueAsString,
      SCAN_SERVICES: (props.scanServices ?? readDefaultScanServices()).join(","),
      QS_PLUGINS: params.plugins.valueAsString,
      ALERT_TOPIC_ARN: this.alerting.topic.topicArn,
      AUDIT_TABLE: this.auditTable.tableName,
      STATE_TABLE: this.stateTable.tableName,
      AUDIT_TTL_DAYS: params.auditRetentionDays.valueAsString,
      AUDIT_STORE_PROMPT_PREFIX: "0",
      AUDIT_FAIL_CLOSED: "false",
      PROACTIVE_COOLDOWN_SECONDS: "86400",
      PROACTIVE_DAILY_MAX: "50",
      MODEL_ID: params.modelId.valueAsString,
      PROACTIVE_MODEL_ID: this.effectiveProactiveModelId,
      FLEET_SCAN_MODEL_MAX_PER_DAY: params.fleetScanModelMaxPerDay.valueAsString,
      ENABLE_PROMPT_CACHE: "true",
      BEDROCK_GUARDRAIL_ID: guardrail.attrGuardrailId,
      BEDROCK_GUARDRAIL_VERSION: this.guardrailVersion.attrVersion,
      OTEL_PYTHON_CONTEXT: "contextvars_context",
      OTEL_SDK_DISABLED: "true",
      LOG_LEVEL: "INFO",
      // Shared by the agent, the scanner and OrgSync, so the registry enforces the
      // organization lists wherever it is read. The spoke list is enforced by the registry only while organizations are listed
      // (otherwise IAM enforces it).
      FLEET_SCAN_SCHEDULE: params.fleetScanSchedule.valueAsString,
      REGISTRY_LIST_CACHE_SECONDS: "60",
      ALLOWED_ORGANIZATION_IDS: params.allowedOrganizationIds.valueAsString,
      ALLOWED_SPOKE_ACCOUNT_IDS: Token.asString(Fn.conditionIf(hasAllowedOrganizations.logicalId, params.allowedSpokeAccountIds.valueAsString, "")),
    };

    this.archive = new AuditArchive(this, "AuditArchive", {
      auditTable: this.auditTable,
      code,
      logsKey,
      logRetentionDays: params.logRetentionDays,
      retentionDays: params.auditRetentionDays,
      lockMode: params.auditLockMode,
      alerting: this.alerting,
      accessLogsBucket: props.accessLogsBucket,
    });

    // Lambda keeps 100 executions of the account limit unreserved: the stack (agent value plus 1 for the scanner) needs a limit of at
    // least 101 plus AgentReservedConcurrency, 111 with the default, so a fresh account with the default limit of 10 can reserve
    // nothing. AgentReservedConcurrency=0 skips every reservation of the stack.
    const reserveConcurrency = new CfnCondition(this, "ReserveConcurrency", {
      expression: Fn.conditionNot(Fn.conditionEquals(params.agentReservedConcurrency.valueAsString, "0")),
    });

    this.scanner = new FleetScanner(this, "FleetScanner", {
      code,
      environment: sharedEnvironment,
      auditTable: this.auditTable,
      stateTable: this.stateTable,
      alerting: this.alerting,
      logsKey,
      logRetentionDays: params.logRetentionDays,
      enabled: params.fleetScanEnabled,
      schedule: params.fleetScanSchedule,
      reserveConcurrency,
      spokeAccess,
      guardrailArn,
      scanModelId: this.effectiveProactiveModelId,
    });

    this.agentRole = this.createAgentRole({
      chatModelId: params.modelId.valueAsString,
      scanModelId: this.effectiveProactiveModelId,
      scannerFunctionArn: this.scanner.function.functionArn,
      guardrailArn,
      spokeAccess,
      allowQuotaIncrease: params.allowQuotaIncrease.valueAsString,
    });

    // Organization onboarding: the OrgSync function and its schedule, the organization IAM of the agent and
    // scanner roles (only while AllowedOrganizationIds is set) and the two OrgSync alarms.
    const organizations = wireOrganizations(this, {
      parameters: params,
      hasAllowedOrganizations,
      code,
      environment: sharedEnvironment,
      scannerRole: this.scanner.role,
      agentRole: this.agentRole,
      alerting: this.alerting,
      logsKey,
    });

    this.orgSyncFunctionName = organizations.syncFunctionName;

    // No dead-letter queue: API Gateway invokes this function synchronously (proxy integration), and Lambda only uses a
    // dead-letter queue for asynchronous invocations, so a queue here could never receive a message. The failures that
    // matter are the Errors, Throttles and Duration alarms below and the API 5XX and latency alarms. The scanner and the
    // audit exporter are invoked asynchronously and keep their own queues and alarms.
    this.agentFunction = new lambda.Function(this, "AgentFunction", {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: "lambda_handler.handler",
      code,
      role: this.agentRole,
      timeout: Duration.minutes(5),
      memorySize: 1024,
      tracing: lambda.Tracing.ACTIVE,
      environment: {
        ...sharedEnvironment,
        ALLOW_QUOTA_INCREASE: params.allowQuotaIncrease.valueAsString,
        INCREASE_APPROVER_GROUP: APPROVER_GROUP,
        CORS_ALLOWED_ORIGINS: props.allowedOrigin,
        SESSION_TTL_SECONDS: "86400",
        SESSION_MAX_MESSAGES: "20",
        USER_DAILY_MAX_REQUESTS: params.userDailyMaxRequests.valueAsString,
        USER_DAILY_MAX_TOKENS: params.userDailyMaxTokens.valueAsString,
        HUB_AGENT_ROLE_ARN: this.agentRole.roleArn,
        HUB_SCANNER_ROLE_ARN: this.scanner.role.roleArn,
        FLEET_SCANNER_FUNCTION: this.scanner.function.functionName,
        // The effective list price of the chat model: 0 stays 0 and means unpriced.
        MODEL_INPUT_USD_PER_MILLION: chatInputPrice,
        MODEL_OUTPUT_USD_PER_MILLION: chatOutputPrice,
        PROMPT_ACCOUNT_LIST_MAX: "20",
        ...organizationEnvironment(),
        ORG_SYNC_FUNCTION: organizations.syncFunctionName,
      },
      logGroup: managedLogGroup(this, "AgentLogGroup", {
        key: logsKey,
        retentionDays: params.logRetentionDays,
        logGroupName: `/aws/lambda/quota-intelligence-agent-${Aws.STACK_NAME}`,
      }),
      description: "Quota Intelligence Agent: chat, pipeline, accounts, audit and fleet APIs",
    });

    (this.agentFunction.node.defaultChild as lambda.CfnFunction).addPropertyOverride(
      "ReservedConcurrentExecutions",
      Fn.conditionIf(reserveConcurrency.logicalId, params.agentReservedConcurrency.valueAsNumber, Aws.NO_VALUE)
    );

    this.api = this.createApi(logsKey, params, props);

    this.createWebAcl();
    this.createAlarms(params, { input: chatInputPrice, output: chatOutputPrice });
    this.createDashboard();
    this.addSuppressions();
  }

  private createLogsKey(): kms.Key {
    const logsKey = new kms.Key(this, "LogsKey", {
      description: "Encrypts the CloudWatch log groups of Multi-Account Quota Agent",
      enableKeyRotation: true,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    logsKey.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "AllowCloudWatchLogs",
        principals: [new iam.ServicePrincipal(`logs.${Aws.REGION}.amazonaws.com`)],
        actions: ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"],
        resources: ["*"],
        conditions: {
          ArnLike: { "kms:EncryptionContext:aws:logs:arn": `arn:${Aws.PARTITION}:logs:${Aws.REGION}:${Aws.ACCOUNT_ID}:*` },
        },
      })
    );
    return logsKey;
  }

  private createAuditTable(params: ServiceQuotaAgentParameters): dynamodb.Table {
    const table = new dynamodb.Table(this, "AuditTable", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "sk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: "ttl",
      stream: dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    table.addGlobalSecondaryIndex({
      indexName: "actor-time",
      partitionKey: { name: "gsi1pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "gsi1sk", type: dynamodb.AttributeType.STRING },
      projectionType: dynamodb.ProjectionType.ALL,
    });
    table.addGlobalSecondaryIndex({
      indexName: "corr",
      partitionKey: { name: "gsi2pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "gsi2sk", type: dynamodb.AttributeType.STRING },
      projectionType: dynamodb.ProjectionType.ALL,
    });
    const retain = new CfnCondition(this, "RetainAuditDataCondition", {
      expression: Fn.conditionEquals(params.retainAuditData.valueAsString, "Yes"),
    });
    (table.node.defaultChild as dynamodb.CfnTable).deletionProtectionEnabled = Fn.conditionIf(retain.logicalId, true, false);
    return table;
  }

  private createGuardrail(): bedrock.CfnGuardrail {
    return new bedrock.CfnGuardrail(this, "AgentGuardrail", {
      // A guardrail name has at most 50 characters and a stack name up to 31: the prefix leaves room for the longest one (44).
      name: `qs-${Aws.STACK_NAME}-guardrail`,
      description: "Blocks prompt attacks and credentials in Multi-Account Quota Agent conversations",
      blockedInputMessaging: "I can't help with that request. Please ask about AWS service quotas, usage, or limits.",
      blockedOutputsMessaging: "Response was filtered for safety. Please rephrase your question about quotas.",
      contentPolicyConfig: {
        filtersConfig: [
          { type: "PROMPT_ATTACK", inputStrength: "HIGH", outputStrength: "NONE" },
          { type: "SEXUAL", inputStrength: "HIGH", outputStrength: "HIGH" },
          { type: "HATE", inputStrength: "LOW", outputStrength: "LOW" },
          { type: "VIOLENCE", inputStrength: "LOW", outputStrength: "LOW" },
          { type: "INSULTS", inputStrength: "LOW", outputStrength: "LOW" },
          { type: "MISCONDUCT", inputStrength: "LOW", outputStrength: "LOW" },
        ],
      },
      sensitiveInformationPolicyConfig: {
        piiEntitiesConfig: [
          { type: "AWS_ACCESS_KEY", action: "BLOCK" },
          { type: "AWS_SECRET_KEY", action: "BLOCK" },
          { type: "CREDIT_DEBIT_CARD_NUMBER", action: "BLOCK" },
          { type: "PASSWORD", action: "BLOCK" },
          { type: "EMAIL", action: "ANONYMIZE" },
        ],
      },
    });
  }

  private createAgentRole(options: {
    chatModelId: string;
    scanModelId: string;
    scannerFunctionArn: string;
    guardrailArn: string;
    spokeAccess: SpokeAccessProps;
    allowQuotaIncrease: string;
  }): iam.Role {
    const role = new iam.Role(this, "AgentRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      description: "Execution role of the Quota Intelligence Agent",
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole"),
        iam.ManagedPolicy.fromAwsManagedPolicyName("AWSXRayDaemonWriteAccess"),
      ],
    });
    grantAuditAppend(role, this.auditTable);
    grantStateTable(role, this.stateTable);
    grantQuotaReadAccess(role);
    grantBedrockInvoke(this, role, { slot: "Chat", id: options.chatModelId });
    grantBedrockInvoke(this, role, { slot: "Scan", id: options.scanModelId });
    grantSpokeAccess(role, options.spokeAccess);
    grantAccountRegistration(role, this.ssmPrefix);
    this.alerting.topic.grantPublish(role);

    // POST /fleet/scan starts the scheduled scanner on demand; that one function is the only one the agent may invoke.
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({ sid: "StartFleetScan", actions: ["lambda:InvokeFunction"], resources: [options.scannerFunctionArn] })
    );
    // The what-if tool resolves instance types to vCPUs in the hub account (spoke accounts grant the same in their role).
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({ sid: "Ec2InstanceTypeLookupResourceWildcardRequiredByAwsApi", actions: ["ec2:DescribeInstanceTypes"], resources: ["*"] })
    );
    role.addToPrincipalPolicy(new iam.PolicyStatement({ sid: "CloudTrailLookup", actions: ["cloudtrail:LookupEvents"], resources: ["*"] }));
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "TrustedAdvisorRead",
        actions: ["support:DescribeTrustedAdvisorChecks", "support:DescribeTrustedAdvisorCheckResult"],
        resources: ["*"],
      })
    );
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({
        sid: "ThrottleEventQueries",
        actions: ["logs:DescribeLogGroups", "logs:StartQuery", "logs:GetQueryResults", "logs:StopQuery"],
        resources: [`arn:${Aws.PARTITION}:logs:${Aws.REGION}:${Aws.ACCOUNT_ID}:log-group:*`],
      })
    );
    role.addToPrincipalPolicy(
      new iam.PolicyStatement({ sid: "BedrockGuardrail", actions: ["bedrock:ApplyGuardrail", "bedrock:GetGuardrail"], resources: [options.guardrailArn] })
    );
    // No cloudwatch:PutMetricData: the code emits its metrics as Embedded Metric Format lines in the function log.

    // Present only when the stack is deployed with AllowQuotaIncrease=true. RequestServiceQuotaIncrease supports resource-level
    // permissions on the quota resource type (servicequotas:<Region>:<account>:<service code>/<quota code>), so the statement covers
    // the quotas of this account in this Region and keeps the Region condition. The service code and quota code stay wildcards
    // because the tool requests an increase for any quota that an approver chooses.
    const allowIncrease = new CfnCondition(this, "AllowQuotaIncreaseCondition", {
      expression: Fn.conditionEquals(options.allowQuotaIncrease, "true"),
    });
    const increasePolicy = new iam.Policy(this, "QuotaIncreasePolicy", {
      roles: [role],
      statements: [
        new iam.PolicyStatement({
          sid: "RequestServiceQuotaIncreaseInStackRegion",
          actions: ["servicequotas:RequestServiceQuotaIncrease"],
          resources: [`arn:${Aws.PARTITION}:servicequotas:${Aws.REGION}:${Aws.ACCOUNT_ID}:*/*`],
          conditions: { StringEquals: { "aws:RequestedRegion": Aws.REGION } },
        }),
      ],
    });
    (increasePolicy.node.defaultChild as iam.CfnPolicy).cfnOptions.condition = allowIncrease;
    return role;
  }

  private createApi(logsKey: kms.IKey, params: ServiceQuotaAgentParameters, props: QuotaIntelligenceAgentProps): apigateway.RestApi {
    const accessLogs = managedLogGroup(this, "ApiAccessLogs", {
      key: logsKey,
      retentionDays: params.logRetentionDays,
      logGroupName: `/aws/apigw/quota-intelligence-agent-${Aws.STACK_NAME}`,
    });

    const api = new apigateway.RestApi(this, "AgentApi", {
      restApiName: `Multi-Account Quota Agent API ${Aws.STACK_NAME}`,
      description: "REST API of Multi-Account Quota Agent",
      cloudWatchRole: true,
      deployOptions: {
        stageName: API_STAGE,
        throttlingRateLimit: 100,
        throttlingBurstLimit: 200,
        loggingLevel: apigateway.MethodLoggingLevel.INFO,
        dataTraceEnabled: false,
        // false: per-method detailed metrics are billed as custom metrics (5 series for each of the 57 methods, 0.30 USD
        // each per month, 85.50 USD once every method has been called) and no alarm or dashboard widget uses them.
        // The API-level and stage-level Count, 4XXError, 5XXError, Latency and IntegrationLatency stay free.
        metricsEnabled: false,
        tracingEnabled: true,
        accessLogDestination: new apigateway.LogGroupLogDestination(accessLogs),
        accessLogFormat: apigateway.AccessLogFormat.custom(
          JSON.stringify({
            requestId: "$context.requestId",
            // REST API access logs cannot read request headers, so the gateway request id stands in for the
            // correlation id; it is also what gateway-generated errors return. integrationRequestId joins to audit records.
            correlationId: "$context.requestId",
            integrationRequestId: "$context.integration.requestId",
            ip: "$context.identity.sourceIp",
            sub: "$context.authorizer.claims.sub",
            email: "$context.authorizer.claims.email",
            method: "$context.httpMethod",
            resourcePath: "$context.resourcePath",
            status: "$context.status",
            responseLatency: "$context.responseLatency",
            integrationStatus: "$context.integration.status",
            errorMessage: "$context.error.messageString",
          })
        ),
      },
      defaultCorsPreflightOptions: {
        allowOrigins: [props.allowedOrigin],
        allowMethods: ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allowHeaders: CORS_HEADERS,
        exposeHeaders: ["X-Correlation-Id"],
      },
    });

    // Gateway-generated errors (missing or expired token, throttling) are not produced by the Lambda, so they need
    // their own CORS headers and a JSON body or the browser reports an opaque network failure.
    const errorHeaders = {
      "Access-Control-Allow-Origin": `'${props.allowedOrigin}'`,
      "Access-Control-Allow-Headers": `'${CORS_HEADERS.join(",")}'`,
      "Access-Control-Expose-Headers": "'X-Correlation-Id'",
      "X-Correlation-Id": "method.request.header.X-Correlation-Id",
    };
    const errorBody = (error: string, message: string) =>
      `{"error":"${error}","message":"${message}","correlation_id":"$context.requestId"}`;
    const gatewayResponses: Array<[string, apigateway.ResponseType, string, string]> = [
      ["Unauthorized", apigateway.ResponseType.UNAUTHORIZED, "unauthorized", "Your session is missing, invalid or expired. Sign in again."],
      ["AccessDenied", apigateway.ResponseType.ACCESS_DENIED, "access_denied", "You are not allowed to call this API."],
      ["ExpiredToken", apigateway.ResponseType.EXPIRED_TOKEN, "expired_token", "Your session expired. Sign in again."],
      ["Throttled", apigateway.ResponseType.THROTTLED, "throttled", "Too many requests. Wait a moment and retry."],
    ];
    for (const [name, type, error, message] of gatewayResponses) {
      api.addGatewayResponse(`${name}Response`, {
        type,
        responseHeaders: errorHeaders,
        templates: { "application/json": errorBody(error, message) },
      });
    }
    api.addGatewayResponse("Default4xxResponse", {
      type: apigateway.ResponseType.DEFAULT_4XX,
      responseHeaders: errorHeaders,
      templates: { "application/json": `{"error":"request_rejected","message":$context.error.messageString,"correlation_id":"$context.requestId"}` },
    });
    api.addGatewayResponse("Default5xxResponse", {
      type: apigateway.ResponseType.DEFAULT_5XX,
      responseHeaders: errorHeaders,
      templates: { "application/json": `{"error":"service_error","message":$context.error.messageString,"correlation_id":"$context.requestId"}` },
    });

    // Created before the stage so API Gateway never creates it implicitly (which would block this resource).
    const executionLogs = managedLogGroup(this, "ApiExecutionLogs", {
      key: logsKey,
      retentionDays: params.logRetentionDays,
      logGroupName: `API-Gateway-Execution-Logs_${api.restApiId}/${API_STAGE}`,
    });
    api.deploymentStage.node.addDependency(executionLogs);

    const authorizer = new apigateway.CognitoUserPoolsAuthorizer(this, "CognitoAuth", {
      cognitoUserPools: [props.userPool],
      authorizerName: "ServiceQuotaAgentCognitoAuth",
    });
    // Every method adds one statement of 370 to 480 bytes (depending on the length of the statement id) to the resource policy of the
    // agent function, and Lambda caps that policy at 20,480 bytes: about 43 methods fit. The console "test" permission would add a
    // second statement per method: with 28 methods the pair overflowed the cap during a real deployment and the stack rolled back.
    // The console test button of these methods is therefore not wired. A unit test estimates the size from the synthesized template and
    // fails above 75 percent of the cap (32 methods); a new route beyond that needs one API-wide permission (scopePermissionToMethod
    // false) instead of one per method.
    const integration = new apigateway.LambdaIntegration(this.agentFunction, { proxy: true, timeout: Duration.seconds(29), allowTestInvoke: false });
    const secured: apigateway.MethodOptions = { authorizer, authorizationType: apigateway.AuthorizationType.COGNITO };
    const route = (parent: apigateway.IResource, pathPart: string, ...methods: string[]) => {
      const resource = parent.addResource(pathPart);
      methods.forEach((method) => resource.addMethod(method, integration, secured));
      return resource;
    };

    route(api.root, "query", "POST");
    const pipeline = route(api.root, "pipeline", "POST");
    route(pipeline, "status", "GET");
    route(pipeline, "runs", "GET");
    route(route(api.root, "session"), "{session_id}", "DELETE");
    route(route(api.root, "audit"), "events", "GET");
    const accounts = route(api.root, "accounts", "GET");
    const account = route(accounts, "{account_id}", "PUT", "DELETE");
    route(account, "verify", "POST");
    route(api.root, "plugins", "GET");
    route(route(api.root, "fleet"), "scan", "POST");
    route(api.root, "catalog", "GET");
    route(api.root, "model", "GET");
    route(accounts, "summary", "GET");
    route(accounts, "resolve", "POST");
    const organizations = route(api.root, "organizations", "GET");
    const organization = route(organizations, "{org_id}", "GET", "PUT", "DELETE");
    route(organization, "ous", "GET");
    route(organization, "sync", "POST");
    route(organization, "verify", "POST");
    const workloads = route(api.root, "workloads", "GET", "POST");
    const workload = route(workloads, "{workload_id}", "PUT", "DELETE");
    route(workload, "dashboard", "GET");

    api.root.addResource("health").addMethod(
      "GET",
      new apigateway.MockIntegration({
        integrationResponses: [{ statusCode: "200", responseTemplates: { "application/json": '{"status": "healthy"}' } }],
        requestTemplates: { "application/json": '{"statusCode": 200}' },
      }),
      { methodResponses: [{ statusCode: "200" }] }
    );
    return api;
  }

  private createWebAcl(): void {
    const rule = (name: string, priority: number, group: string, countOnly: string[] = []) => ({
      name: `AWS-${group}`,
      priority,
      overrideAction: { none: {} },
      statement: {
        managedRuleGroupStatement: {
          vendorName: "AWS",
          name: group,
          // Rules of the group whose action is changed to Count: they still record a match in the web ACL metrics and the sampled
          // requests, but they no longer block. Every other rule of the group keeps its own action.
          ...(countOnly.length > 0 ? { ruleActionOverrides: countOnly.map((name) => ({ name, actionToUse: { count: {} } })) } : {}),
        },
      },
      visibilityConfig: { cloudWatchMetricsEnabled: true, sampledRequestsEnabled: true, metricName: name },
    });
    const webAcl = new wafv2.CfnWebACL(this, "AgentWaf", {
      defaultAction: { allow: {} },
      scope: "REGIONAL",
      visibilityConfig: { cloudWatchMetricsEnabled: true, sampledRequestsEnabled: true, metricName: "ServiceQuotaAgentWaf" },
      rules: [
        // SizeRestrictions_BODY blocks any request body above 8 KB (the documented default of the managed rule group). A workload
        // (200 account selectors, 60 services) or an organization (OU lists, exclusions, rules) can legitimately be larger, and the
        // console could not explain a 403 from the web ACL. The rule counts instead of blocking; the backend bounds every request
        // body itself (128 KiB, 413 request_too_large), far below the limits of API Gateway and Lambda. The other rules of the
        // group (cross-site scripting, bad bots, local file inclusion, and so on) keep their actions.
        rule("CommonRuleSet", 1, "AWSManagedRulesCommonRuleSet", ["SizeRestrictions_BODY"]),
        rule("KnownBadInputs", 2, "AWSManagedRulesKnownBadInputsRuleSet"),
        {
          name: "RateLimit",
          priority: 3,
          action: { block: {} },
          statement: { rateBasedStatement: { limit: 2000, aggregateKeyType: "IP" } },
          visibilityConfig: { cloudWatchMetricsEnabled: true, sampledRequestsEnabled: true, metricName: "RateLimit" },
        },
      ],
    });
    const association = new wafv2.CfnWebACLAssociation(this, "AgentWafAssoc", {
      resourceArn: `arn:${Aws.PARTITION}:apigateway:${Aws.REGION}::/restapis/${this.api.restApiId}/stages/${API_STAGE}`,
      webAclArn: webAcl.attrArn,
    });
    association.node.addDependency(this.api.deploymentStage);
  }

  private createAlarms(params: ServiceQuotaAgentParameters, chatPrice: ChatModelPrice): void {
    const quiet = { treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING, evaluationPeriods: 1 };
    const fiveMinutes = Duration.minutes(5);
    // Free API-level metrics of the stage (dimensions ApiName and Stage), never the billed per-method series.
    const stage = this.api.deploymentStage;
    const alarms: cloudwatch.Alarm[] = [
      this.agentFunction.metricErrors({ period: fiveMinutes, statistic: "Sum" }).createAlarm(this, "AgentErrorAlarm", {
        alarmDescription: "Agent Lambda function errors",
        threshold: 5,
        ...quiet,
      }),
      this.agentFunction.metricThrottles({ period: fiveMinutes, statistic: "Sum" }).createAlarm(this, "AgentThrottleAlarm", {
        alarmDescription: "Agent Lambda throttles: the reserved concurrency is exhausted",
        threshold: 5,
        ...quiet,
      }),
      this.agentFunction.metricDuration({ period: fiveMinutes, statistic: "p99" }).createAlarm(this, "AgentDurationAlarm", {
        alarmDescription: "Agent Lambda p99 duration is above 25 seconds: API Gateway stops waiting at 29 seconds, so callers see gateway errors",
        threshold: GATEWAY_ALARM_MS,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 3,
        datapointsToAlarm: 2,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }),
      stage.metricServerError({ period: fiveMinutes, statistic: "Sum" }).createAlarm(this, "ApiServerErrorAlarm", {
        alarmDescription: "API Gateway returned 5XX responses in 2 of the last 3 five-minute periods",
        threshold: 0,
        // The default operator is >=, which a threshold of 0 would satisfy by every healthy datapoint (a sum of 0).
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 3,
        datapointsToAlarm: 2,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }),
      stage.metricLatency({ period: fiveMinutes, statistic: "p99" }).createAlarm(this, "ApiLatencyAlarm", {
        alarmDescription: "API Gateway p99 latency is above 25000 ms in 2 of the last 3 five-minute periods; the gateway cuts requests at 29 seconds",
        threshold: GATEWAY_ALARM_MS,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 3,
        datapointsToAlarm: 2,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }),
      new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName: "AuditWriteFailed", statistic: "Sum", period: fiveMinutes }).createAlarm(
        this,
        "AuditWriteFailedAlarm",
        { alarmDescription: "An audit record could not be written", threshold: 1, ...quiet }
      ),
      new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName: "AuditTamperSuspected", statistic: "Sum", period: fiveMinutes }).createAlarm(
        this,
        "AuditTamperSuspectedAlarm",
        { alarmDescription: "The audit table was changed by something other than expiry", threshold: 1, ...quiet }
      ),
      new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName: "ModelConfigError", statistic: "Sum", period: fiveMinutes }).createAlarm(
        this,
        "ModelConfigErrorAlarm",
        {
          alarmDescription: "Bedrock refused or rejected the configured model: see the reason in the audit trail (docs/MODELS.md, Troubleshooting)",
          threshold: 1,
          comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
          ...quiet,
        }
      ),
      this.createBedrockSpendAlarm(params, chatPrice),
    ];
    alarms.forEach((alarm) => this.alerting.watch(alarm));
  }

  /**
   * Estimated list-price Bedrock spend of the chat model (ModelId) in the last hour.
   *
   * Four AWS/Bedrock series, dimension ModelId, Sum over one hour: input, output, cache read and cache write tokens. The
   * prices are the same two tokens as MODEL_INPUT_USD_PER_MILLION and MODEL_OUTPUT_USD_PER_MILLION: the stack parameters, or
   * the built-in list price when ModelId is the default model and the parameter is 0. Cache reads cost 0.1 and cache writes
   * 1.25 times the input price (the Claude ratios). A model whose prices are 0 adds nothing, so the alarm cannot fire for it,
   * and the scan model has no term (it makes at most FleetScanModelMaxPerDay calls a day).
   */
  private createBedrockSpendAlarm(params: ServiceQuotaAgentParameters, price: ChatModelPrice): cloudwatch.Alarm {
    const period = Duration.hours(1);
    const chatModel = params.modelId.valueAsString;
    const metric = (metricName: string) =>
      new cloudwatch.Metric({ namespace: "AWS/Bedrock", metricName, dimensionsMap: { ModelId: chatModel }, statistic: "Sum", period });
    const usingMetrics: Record<string, cloudwatch.IMetric> = {
      in0: metric("InputTokenCount"),
      out0: metric("OutputTokenCount"),
      cr0: metric("CacheReadInputTokenCount"),
      cw0: metric("CacheWriteInputTokenCount"),
    };
    const expression = [
      `FILL(in0, 0) * ${price.input} / 1000000`,
      `FILL(out0, 0) * ${price.output} / 1000000`,
      `FILL(cr0, 0) * ${price.input} * 0.1 / 1000000`,
      `FILL(cw0, 0) * ${price.input} * 1.25 / 1000000`,
    ].join(" + ");
    const alarm = new cloudwatch.MathExpression({ expression, usingMetrics, period, label: "Estimated Bedrock USD per hour" }).createAlarm(
      this,
      "BedrockHourlySpendAlarm",
      {
        alarmDescription:
          "Estimated Bedrock spend in the last hour exceeds the BedrockHourlyUsdThreshold parameter. List prices from the price parameters, input, output and cache tokens (cache read at 0.1 and cache write at 1.25 times the input price, the Claude ratios). A model whose prices are 0 is not counted, except the default model, which has a built-in price. The scan model is counted only when it is the same as ModelId.",
        threshold: params.bedrockHourlyUsdThreshold.valueAsNumber,
        evaluationPeriods: 1,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }
    );
    Annotations.of(alarm).acknowledgeWarning("CloudWatch:Math:UnknownIdentifier", "The prices are stack parameters that CloudFormation renders into the expression");
    return alarm;
  }

  private createDashboard(): void {
    const dashboard = new cloudwatch.Dashboard(this, "AgentDashboard", {
      dashboardName: `ServiceQuotaAgent-${Aws.STACK_NAME}`,
      defaultInterval: Duration.hours(6),
    });
    const metric = (metricName: string) =>
      new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName, statistic: "Sum" });
    dashboard.addWidgets(
      new cloudwatch.GraphWidget({
        title: "Chat turns, pipeline runs, audit failures and model problems",
        // PipelineExecution carries a Status dimension, so it is found by search instead of by an exact dimension set.
        left: [
          metric("ChatTurn"),
          metric("AuditWriteFailed"),
          metric("ModelConfigError"),
          metric("ModelFeatureDegraded"),
          new cloudwatch.MathExpression({
            expression: `SUM(SEARCH('{${AGENT_METRICS_NAMESPACE},Status} MetricName="PipelineExecution"', 'Sum', 300))`,
            label: "PipelineExecution",
            period: Duration.minutes(5),
          }),
        ],
        width: 12,
        height: 6,
      }),
      new cloudwatch.GraphWidget({
        title: "Agent Lambda: errors and throttles",
        left: [this.agentFunction.metricErrors(), this.agentFunction.metricThrottles()],
        right: [this.agentFunction.metricInvocations()],
        width: 12,
        height: 6,
      })
    );
    dashboard.addWidgets(
      new cloudwatch.GraphWidget({
        title: "Agent Lambda: latency",
        left: ["p50", "p95", "p99"].map((statistic) => this.agentFunction.metricDuration({ statistic, label: statistic })),
        width: 12,
        height: 6,
      }),
      new cloudwatch.GraphWidget({
        title: "Fleet scanner and audit exporter: errors and dead-letter queue depth",
        left: [this.scanner.function.metricErrors({ label: "Scanner errors" }), this.archive.exporter.metricErrors({ label: "Exporter errors" })],
        right: [
          this.scanner.dlq.metricApproximateNumberOfMessagesVisible({ statistic: "Maximum", label: "Scanner DLQ" }),
          this.archive.dlq.metricApproximateNumberOfMessagesVisible({ statistic: "Maximum", label: "Exporter DLQ" }),
        ],
        width: 12,
        height: 6,
      })
    );
    // API-level (stage) metrics: free, unlike the per-method detailed metrics that the stage no longer publishes.
    const stage = this.api.deploymentStage;
    dashboard.addWidgets(
      new cloudwatch.GraphWidget({
        title: "API Gateway: requests and errors",
        left: [stage.metricCount({ statistic: "Sum" }), stage.metricClientError({ statistic: "Sum" }), stage.metricServerError({ statistic: "Sum" })],
        width: 12,
        height: 6,
      }),
      new cloudwatch.GraphWidget({
        title: "API Gateway: latency (alarm at 25 seconds)",
        left: ["p50", "p99"].map((statistic) => stage.metricLatency({ statistic, label: `Latency ${statistic}` })),
        leftAnnotations: [{ value: GATEWAY_ALARM_MS, label: "alarm" }],
        width: 12,
        height: 6,
      })
    );
  }

  private addSuppressions(): void {
    NagSuppressions.addResourceSuppressions(
      [this.agentRole, this.scanner.role],
      [
        { id: "AwsSolutions-IAM4", reason: "AWS managed policies: AWSLambdaBasicExecutionRole for Lambda logging on both roles, and AWSXRayDaemonWriteAccess for X-Ray write access on the agent role only (the scanner role has no X-Ray managed policy)" },
        {
          id: "AwsSolutions-IAM5",
          reason:
            "Both roles: most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch read APIs have none; the spoke role is assumed under its one fixed name, in any account unless the account allow list is in use (AllowedSpokeAccountIds set and no organization listed); the SSM parameters are read under the stack path of this account and Region, and kms:Decrypt on the keys of this account and Region (key/*) is limited by a kms:ViaService condition to calls made through SSM in this Region; Bedrock foundation-model ARNs of the destination Regions of an inference profile cannot be listed, and the bedrock:InferenceProfileArn condition pins them to the configured profile; AWS Organizations read actions do not support resource-level permissions and are granted only when AllowedOrganizationIds is set. Agent role only: CloudTrail lookup, Trusted Advisor read, ec2:DescribeInstanceTypes (the instance type lookup of the what-if tool) and the X-Ray write statement that the CDK adds for active tracing (xray:PutTraceSegments and xray:PutTelemetryRecords) are on *; the SSM account parameters it writes are limited to the accounts/ path of the stack, and kms:Encrypt and kms:GenerateDataKey on key/* use the same kms:ViaService condition; the log query actions (logs:DescribeLogGroups, logs:StartQuery, logs:GetQueryResults, logs:StopQuery) are granted on every log group of this account and Region (log-group:*) with no condition; the template names no log group and does not narrow the statement to the /aws/lambda/ prefix, because the tool chooses the log groups at run time and its code, not IAM, limits the search to /aws/lambda/ log groups other than the agent's own. The quota increase statement is a separate policy of the agent role (present only when AllowQuotaIncrease is true): it names the quotas of this account in this Region and leaves the service code and quota code open",
        },
      ],
      true
    );
    NagSuppressions.addResourceSuppressions(this.agentFunction, [{ id: "AwsSolutions-L1", reason: "Python 3.12 is the runtime the dependency bundle targets" }], true);
    NagSuppressions.addResourceSuppressions(
      this.api,
      [
        { id: "AwsSolutions-APIG2", reason: "Request validation is done in the Lambda (length, shape, prompt-injection patterns)" },
        { id: "AwsSolutions-APIG4", reason: "A Cognito authorizer protects every route except the public /health check" },
        { id: "AwsSolutions-COG4", reason: "A Cognito authorizer protects every route except the public /health check" },
        {
          id: "AwsSolutions-IAM4",
          reason: "AmazonAPIGatewayPushToCloudWatchLogs is the managed policy API Gateway needs for its logs",
          appliesTo: ["Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"],
        },
      ],
      true
    );
    NagSuppressions.addResourceSuppressions(
      this.archive.bucket,
      [{ id: "AwsSolutions-S2", reason: "Block public access is enabled in full" }],
      true
    );
  }
}

/** A short digest of the guardrail rules so a changed guardrail gets a new published version. */
function guardrailFingerprint(guardrail: bedrock.CfnGuardrail): string {
  const rules = JSON.stringify([guardrail.contentPolicyConfig, guardrail.sensitiveInformationPolicyConfig]);
  return createHash("sha256").update(rules).digest("hex").slice(0, 8);
}
