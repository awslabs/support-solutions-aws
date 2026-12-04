// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Stack, aws_cognito as cognito, aws_lambda as lambda, aws_s3 as s3 } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { QuotaIntelligenceAgent } from "../lib/quota-intelligence-agent.construct";
import { createParameters } from "../lib/service-quota-agent-parameters";
import { PROJECT_TAGS } from "../lib/tags";
import { evaluate } from "./cfn-eval";

const ORIGIN = "https://d111111abcdef8.cloudfront.net";
const SCAN_SERVICES = ["ec2", "lambda", "bedrock"];

type Statement = { Sid?: string; Effect: string; Action: string | string[]; Resource: unknown; Condition?: unknown };

describe("QuotaIntelligenceAgent construct", () => {
  let template: Template;

  beforeAll(() => {
    const bundleDir = fs.mkdtempSync(path.join(os.tmpdir(), "service-quota-agent-construct-test-"));
    fs.writeFileSync(path.join(bundleDir, "lambda_handler.py"), "def handler(event, context):\n    return {}\n");
    const stack = new Stack(new App(), "test-stack");
    const userPool = new cognito.UserPool(stack, "Pool");
    const logsBucket = new s3.Bucket(stack, "Logs");
    new QuotaIntelligenceAgent(stack, "Agent", {
      parameters: createParameters(stack),
      userPool,
      allowedOrigin: ORIGIN,
      accessLogsBucket: logsBucket,
      code: lambda.Code.fromAsset(bundleDir),
      scanServices: SCAN_SERVICES,
    });
    template = Template.fromStack(stack);
  });

  const resourcesOfType = (type: string) => Object.entries(template.findResources(type));
  const functionByHandler = (handler: string) => {
    const match = resourcesOfType("AWS::Lambda::Function").find(([, resource]) => resource.Properties.Handler === handler);
    if (!match) throw new Error(`no function with handler ${handler}`);
    return match;
  };
  /** Statements of every inline policy attached to the role whose logical id starts with the prefix. */
  const statementsOfRole = (rolePrefix: string): Statement[] =>
    resourcesOfType("AWS::IAM::Policy")
      .filter(([, policy]) => (policy.Properties.Roles as Array<{ Ref: string }>).some((role) => role.Ref.includes(rolePrefix)))
      .flatMap(([, policy]) => policy.Properties.PolicyDocument.Statement as Statement[]);
  /** Statements of every managed policy attached to the role whose logical id starts with the prefix (the Bedrock and organization grants). */
  const managedStatementsOfRole = (rolePrefix: string): Statement[] =>
    resourcesOfType("AWS::IAM::ManagedPolicy")
      .filter(([, policy]) => ((policy.Properties.Roles ?? []) as Array<{ Ref: string }>).some((role) => role.Ref.includes(rolePrefix)))
      .flatMap(([, policy]) => policy.Properties.PolicyDocument.Statement as Statement[]);
  const actionsOf = (statement: Statement) => ([] as string[]).concat(statement.Action);
  const allowedActions = (rolePrefix: string) =>
    statementsOfRole(rolePrefix)
      .filter((statement) => statement.Effect === "Allow")
      .flatMap(actionsOf);

  describe("shared code bundle", () => {
    test("the agent, the audit exporter and the fleet scanner run the same asset with different handlers", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      const [, exporter] = functionByHandler("src.audit.exporter.handler");
      const [, scanner] = functionByHandler("src.fleet.scanner.handler");
      expect(exporter.Properties.Code).toEqual(agent.Properties.Code);
      expect(scanner.Properties.Code).toEqual(agent.Properties.Code);
    });

    test("every function runs on Python 3.12", () => {
      const runtimes = resourcesOfType("AWS::Lambda::Function")
        .filter(([, resource]) => resource.Properties.Handler)
        .map(([, resource]) => resource.Properties.Runtime);
      expect(runtimes.length).toBeGreaterThanOrEqual(3);
      expect(new Set(runtimes)).toEqual(new Set(["python3.12"]));
    });
  });

  describe("agent function", () => {
    test("no WarnThreshold parameter; the code classifies at a fixed 80 and 90 and the stack must not set other values", () => {
      expect(template.toJSON().Parameters.WarnThreshold).toBeUndefined();
      for (const [, fn] of resourcesOfType("AWS::Lambda::Function")) {
        const names = Object.keys(fn.Properties.Environment?.Variables ?? {});
        expect(names).not.toContain("WARN_THRESHOLD");
        expect(names).not.toContain("CRITICAL_THRESHOLD");
      }
    });

    test("reserved concurrency comes from the AgentReservedConcurrency parameter and tracing is on", () => {
      template.hasResourceProperties("AWS::Lambda::Function", {
        Handler: "lambda_handler.handler",
        ReservedConcurrentExecutions: { "Fn::If": [Match.stringLikeRegexp("ReserveConcurrency"), { Ref: "AgentReservedConcurrency" }, { Ref: "AWS::NoValue" }] },
        TracingConfig: { Mode: "Active" },
        Timeout: 300,
      });
      expect(template.toJSON().Parameters.AgentReservedConcurrency.Default).toBe(10);
    });

    test("the agent has no dead-letter queue, because API Gateway invokes it synchronously and Lambda never uses one then", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      expect(agent.Properties.DeadLetterConfig).toBeUndefined();
      const queues = resourcesOfType("AWS::SQS::Queue").map(([id]) => id);
      expect(queues.some((id) => id.includes("AgentDLQ"))).toBe(false);
      // The asynchronously invoked functions keep theirs.
      expect(functionByHandler("src.fleet.scanner.handler")[1].Properties.DeadLetterConfig.TargetArn).toBeDefined();
      expect(functionByHandler("src.audit.exporter.handler")[1].Properties.DeadLetterConfig.TargetArn).toBeDefined();
      expect(queues).toHaveLength(2);
      expect(allowedActions("AgentRole")).not.toContain("sqs:SendMessage");
    });

    test("AgentReservedConcurrency=0 skips every reservation so accounts with a Lambda limit below 111 can deploy", () => {
      const json = template.toJSON();
      expect(json.Parameters.AgentReservedConcurrency.MinValue).toBe(0);
      const condition = Object.entries(json.Conditions as Record<string, unknown>).find(([id]) => id.includes("ReserveConcurrency"))!;
      expect(JSON.stringify(condition[1])).toContain('"Fn::Not"');
      expect(JSON.stringify(condition[1])).toContain("AgentReservedConcurrency");
      const [, scanner] = functionByHandler("src.fleet.scanner.handler");
      expect(scanner.Properties.ReservedConcurrentExecutions["Fn::If"][0]).toBe(condition[0]);
      expect(scanner.Properties.ReservedConcurrentExecutions["Fn::If"][2]).toEqual({ Ref: "AWS::NoValue" });
    });

    test("the concurrency prerequisite is stated as Lambda applies it: 100 stay unreserved, so the limit is 101 plus the agent value (111 by default)", () => {
      const parameter = template.toJSON().Parameters.AgentReservedConcurrency;
      const agentDefault = Number(parameter.Default);
      const scannerReservation = 1;
      const unreserved = 100;
      const needed = unreserved + agentDefault + scannerReservation;
      expect(needed).toBe(111);
      expect(parameter.Description).toContain(`at least ${unreserved + scannerReservation} plus this value (${needed} with the default ${agentDefault})`);
      expect(parameter.Description).toContain("keeps 100 executions of the account limit unreserved");
      expect(parameter.Description).toContain(`below ${needed}`);
      expect(parameter.Description).not.toMatch(/\b21\b/);
      // the reservations the text counts: the agent value and 1 for the scanner
      const [, scanner] = functionByHandler("src.fleet.scanner.handler");
      expect(scanner.Properties.ReservedConcurrentExecutions["Fn::If"][1]).toBe(scannerReservation);
    });

    test("receives every environment variable the agent reads", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      const names = Object.keys(agent.Properties.Environment.Variables);
      expect(names).toEqual(
        expect.arrayContaining([
          "AUDIT_TABLE", "STATE_TABLE", "AUDIT_TTL_DAYS", "SESSION_TTL_SECONDS", "SESSION_MAX_MESSAGES", "USER_DAILY_MAX_REQUESTS",
          "USER_DAILY_MAX_TOKENS", "PROACTIVE_COOLDOWN_SECONDS", "PROACTIVE_DAILY_MAX", "PROACTIVE_MODEL_ID", "ENABLE_PROMPT_CACHE",
          "AUDIT_STORE_PROMPT_PREFIX", "AUDIT_FAIL_CLOSED", "ALLOW_QUOTA_INCREASE", "INCREASE_APPROVER_GROUP", "CORS_ALLOWED_ORIGINS",
          "LOG_LEVEL", "HUB_ACCOUNT_ID", "SPOKE_ROLE_NAME", "SSM_PREFIX", "SPOKE_TEMPLATE_URL", "DEFAULT_REGION", "SCAN_SERVICES",
          "QS_PLUGINS", "ALERT_TOPIC_ARN", "FLEET_SCAN_MODEL_MAX_PER_DAY", "BEDROCK_GUARDRAIL_ID", "BEDROCK_GUARDRAIL_VERSION",
          "MODEL_ID", "SCAN_REGIONS", "FLEET_SCANNER_FUNCTION", "HUB_AGENT_ROLE_ARN",
          // organizations, workloads, the model prices and the prompt
          "MODEL_INPUT_USD_PER_MILLION", "MODEL_OUTPUT_USD_PER_MILLION", "ALLOWED_ORGANIZATION_IDS", "ALLOWED_SPOKE_ACCOUNT_IDS",
          "ORG_SYNC_FUNCTION", "ORG_READER_ROLE_NAME", "ORG_MAX_MEMBERS", "ORG_VERIFY_BATCH", "PROMPT_ACCOUNT_LIST_MAX",
          "FLEET_SCAN_SCHEDULE", "REGISTRY_LIST_CACHE_SECONDS",
        ])
      );
      expect(names).not.toContain("MODEL_ID_PARAMETER");
    });

    test("fixed settings are the documented ones", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      expect(agent.Properties.Environment.Variables).toMatchObject({
        SPOKE_ROLE_NAME: "ServiceQuotaAgentSpokeRole",
        SESSION_TTL_SECONDS: "86400",
        SESSION_MAX_MESSAGES: "20",
        AUDIT_STORE_PROMPT_PREFIX: "0",
        AUDIT_FAIL_CLOSED: "false",
        ENABLE_PROMPT_CACHE: "true",
        INCREASE_APPROVER_GROUP: "quota-approvers",
        PROACTIVE_COOLDOWN_SECONDS: "86400",
        PROACTIVE_DAILY_MAX: "50",
        SCAN_SERVICES: SCAN_SERVICES.join(","),
        QS_PLUGINS: { Ref: "Plugins" },
        USER_DAILY_MAX_REQUESTS: { Ref: "UserDailyMaxRequests" },
        USER_DAILY_MAX_TOKENS: { Ref: "UserDailyMaxTokens" },
        FLEET_SCAN_MODEL_MAX_PER_DAY: { Ref: "FleetScanModelMaxPerDay" },
        ALLOW_QUOTA_INCREASE: { Ref: "AllowQuotaIncrease" },
        HUB_ACCOUNT_ID: { Ref: "AWS::AccountId" },
      });
    });

    test("allows exactly the console origin for CORS, never a wildcard", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      expect(agent.Properties.Environment.Variables.CORS_ALLOWED_ORIGINS).toBe(ORIGIN);
    });

    test("uses the published guardrail version, not the draft", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      const version = agent.Properties.Environment.Variables.BEDROCK_GUARDRAIL_VERSION;
      expect(version["Fn::GetAtt"][0]).toMatch(/GuardrailVersion/);
      expect(version["Fn::GetAtt"][1]).toBe("Version");
      expect(JSON.stringify(agent.Properties.Environment.Variables)).not.toContain("DRAFT");
    });

    test("the default plug-ins are bedrock_usage, trusted_advisor and sns_notifier", () => {
      const plugins = JSON.parse(template.toJSON().Parameters.Plugins.Default) as Array<{ id: string }>;
      expect(plugins.map((plugin) => plugin.id)).toEqual(["bedrock_usage", "trusted_advisor", "sns_notifier"]);
    });
  });

  describe("tables", () => {
    test("the state table has pk/sk, a ttl attribute, on-demand billing, encryption and point-in-time recovery", () => {
      const [, state] = resourcesOfType("AWS::DynamoDB::Table").find(([id]) => id.includes("StateTable"))!;
      expect(state.Properties.KeySchema).toEqual([
        { AttributeName: "pk", KeyType: "HASH" },
        { AttributeName: "sk", KeyType: "RANGE" },
      ]);
      expect(state.Properties).toMatchObject({
        BillingMode: "PAY_PER_REQUEST",
        SSESpecification: { SSEEnabled: true },
        TimeToLiveSpecification: { AttributeName: "ttl", Enabled: true },
        // The registry and the workload definitions are authored data.
        PointInTimeRecoverySpecification: { PointInTimeRecoveryEnabled: true },
      });
      expect(state.DeletionPolicy).toBe("Delete");
    });

    test("the audit table streams new and old images, has both indexes, point-in-time recovery and is retained", () => {
      const [, audit] = resourcesOfType("AWS::DynamoDB::Table").find(([id]) => id.includes("AuditTable"))!;
      expect(audit.Properties.StreamSpecification).toEqual({ StreamViewType: "NEW_AND_OLD_IMAGES" });
      expect(audit.Properties.PointInTimeRecoverySpecification).toEqual({ PointInTimeRecoveryEnabled: true });
      expect(audit.DeletionPolicy).toBe("Retain");
      const indexes = audit.Properties.GlobalSecondaryIndexes as Array<Record<string, unknown>>;
      expect(indexes).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            IndexName: "actor-time",
            KeySchema: [{ AttributeName: "gsi1pk", KeyType: "HASH" }, { AttributeName: "gsi1sk", KeyType: "RANGE" }],
            Projection: { ProjectionType: "ALL" },
          }),
          expect.objectContaining({
            IndexName: "corr",
            KeySchema: [{ AttributeName: "gsi2pk", KeyType: "HASH" }, { AttributeName: "gsi2sk", KeyType: "RANGE" }],
            Projection: { ProjectionType: "ALL" },
          }),
        ])
      );
    });

    test("deletion protection of the audit table follows the RetainAuditData parameter", () => {
      const [, audit] = resourcesOfType("AWS::DynamoDB::Table").find(([id]) => id.includes("AuditTable"))!;
      const condition = audit.Properties.DeletionProtectionEnabled["Fn::If"];
      expect(condition[1]).toBe(true);
      expect(condition[2]).toBe(false);
      expect(template.toJSON().Conditions[condition[0]]).toEqual({ "Fn::Equals": [{ Ref: "RetainAuditData" }, "Yes"] });
      expect(template.toJSON().Parameters.RetainAuditData.Default).toBe("Yes");
    });
  });

  describe("audit tamper evidence", () => {
    test("the agent role can append and read audit records but is explicitly denied any change", () => {
      const statements = statementsOfRole("AgentRole");
      const append = statements.find((statement) => statement.Sid === "AuditAppendOnly")!;
      expect(actionsOf(append).sort()).toEqual(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"]);
      const deny = statements.find((statement) => statement.Sid === "AuditNeverModified")!;
      expect(deny.Effect).toBe("Deny");
      expect(actionsOf(deny).sort()).toEqual(["dynamodb:BatchWriteItem", "dynamodb:DeleteItem", "dynamodb:UpdateItem"]);
      expect(JSON.stringify(deny.Resource)).toContain("/index/*");
      expect(deny.Resource).toEqual(append.Resource);
    });

    test("the fleet scanner role has the same append-only audit access", () => {
      const statements = statementsOfRole("ScannerRole");
      expect(statements.find((statement) => statement.Sid === "AuditAppendOnly")).toBeDefined();
      expect(statements.find((statement) => statement.Sid === "AuditNeverModified")?.Effect).toBe("Deny");
    });

    test("the archive bucket has Object Lock with the mode and retention taken from the parameters", () => {
      template.hasResourceProperties("AWS::S3::Bucket", {
        ObjectLockEnabled: true,
        ObjectLockConfiguration: {
          ObjectLockEnabled: "Enabled",
          Rule: { DefaultRetention: { Mode: { Ref: "AuditLockMode" }, Days: { Ref: "AuditRetentionDays" } } },
        },
        VersioningConfiguration: { Status: "Enabled" },
        PublicAccessBlockConfiguration: { BlockPublicAcls: true, BlockPublicPolicy: true, IgnorePublicAcls: true, RestrictPublicBuckets: true },
        BucketEncryption: {
          ServerSideEncryptionConfiguration: [
            Match.objectLike({ BucketKeyEnabled: true, ServerSideEncryptionByDefault: Match.objectLike({ SSEAlgorithm: "aws:kms" }) }),
          ],
        },
      });
      const parameters = template.toJSON().Parameters;
      expect(parameters.AuditLockMode).toMatchObject({ Default: "GOVERNANCE", AllowedValues: ["GOVERNANCE", "COMPLIANCE"] });
      expect(parameters.AuditRetentionDays.Default).toBe(400);
    });

    test("the archive bucket is retained, encrypted with its own key and refuses plain HTTP", () => {
      const [, bucket] = resourcesOfType("AWS::S3::Bucket").find(([, resource]) => resource.Properties.ObjectLockEnabled)!;
      expect(bucket.DeletionPolicy).toBe("Retain");
      template.hasResourceProperties("AWS::S3::BucketPolicy", {
        PolicyDocument: {
          Statement: Match.arrayWith([
            Match.objectLike({ Effect: "Deny", Condition: { Bool: { "aws:SecureTransport": "false" } } }),
          ]),
        },
      });
      const [, key] = resourcesOfType("AWS::KMS::Key").find(([id]) => id.includes("ArchiveKey"))!;
      expect(key.Properties.EnableKeyRotation).toBe(true);
      expect(key.DeletionPolicy).toBe("Retain");
    });

    test("the exporter reads the audit stream in batches of 100, bisects on error, retries until the stream expires and parks the rest in a DLQ", () => {
      template.hasResourceProperties("AWS::Lambda::EventSourceMapping", {
        BatchSize: 100,
        BisectBatchOnFunctionError: true,
        StartingPosition: "TRIM_HORIZON",
        MaximumRetryAttempts: -1,
        DestinationConfig: { OnFailure: { Destination: Match.anyValue() } },
        EventSourceArn: { "Fn::GetAtt": [Match.stringLikeRegexp("AuditTable"), "StreamArn"] },
      });
    });

    test("the exporter role can read the stream and upload under audit/, with no retention or tagging calls", () => {
      const actions = allowedActions("AuditArchiveExporterRole");
      expect(actions).toEqual(expect.arrayContaining(["dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:DescribeStream", "s3:PutObject"]));
      expect(actions).not.toContain("dynamodb:PutItem");
      expect(actions).not.toContain("dynamodb:UpdateItem");
      const put = statementsOfRole("AuditArchiveExporterRole").find((statement) => statement.Sid === "AppendToArchive")!;
      expect(actionsOf(put)).toEqual(["s3:PutObject"]);
      expect(JSON.stringify(put.Resource)).toContain("/audit/*");
      expect(actions.filter((action) => action.startsWith("s3:"))).toEqual(["s3:PutObject"]);
    });

    test("alarms watch exporter errors, stream lag and the exporter DLQ", () => {
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { MetricName: "Errors", Namespace: "AWS/Lambda", Threshold: 1, AlarmDescription: Match.stringLikeRegexp("audit exporter failed") });
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { MetricName: "IteratorAge", Namespace: "AWS/Lambda", Threshold: 900000 });
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { AlarmDescription: Match.stringLikeRegexp("exporter DLQ"), MetricName: "ApproximateNumberOfMessagesVisible" });
    });

    test("alarms watch failed audit writes and suspected tampering in the agent namespace", () => {
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { MetricName: "AuditWriteFailed", Namespace: "QuotaMonitor/Agent", Threshold: 1 });
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { MetricName: "AuditTamperSuspected", Namespace: "QuotaMonitor/Agent", Threshold: 1 });
    });
  });

  describe("spoke access", () => {
    test("the agent role assumes only the spoke role name, narrowed by AllowedSpokeAccountIds when given and no organization is listed", () => {
      const assume = statementsOfRole("AgentRole").find((statement) => statement.Sid === "AssumeSpokeRoles")!;
      expect(actionsOf(assume).sort()).toEqual(["sts:AssumeRole", "sts:TagSession"]);
      const branches = (assume.Resource as { "Fn::If": [string, unknown, unknown] })["Fn::If"];
      // UseSpokeAccountAllowList: with organizations listed the registry enforces the list, not IAM.
      expect(template.toJSON().Conditions[branches[0]]).toEqual({
        "Fn::And": [
          { "Fn::Not": [{ "Fn::Equals": [{ Ref: "AllowedSpokeAccountIds" }, ""] }] },
          { "Fn::Equals": [{ Ref: "AllowedOrganizationIds" }, ""] },
        ],
      });
      expect(branches[0]).toMatch(/UseSpokeAccountAllowList/);
      expect(JSON.stringify(branches[1])).toContain(":role/ServiceQuotaAgentSpokeRole");
      expect(JSON.stringify(branches[1])).toContain("AllowedSpokeAccountIds");
      expect(JSON.stringify(branches[2])).toContain("iam::*:role/ServiceQuotaAgentSpokeRole");
    });

    test("the Fn::Join delimiters of the allow list are literal strings, as CloudFormation requires", () => {
      const assume = statementsOfRole("AgentRole").find((statement) => statement.Sid === "AssumeSpokeRoles")!;
      const joins: unknown[][] = [];
      const collect = (node: unknown): void => {
        if (Array.isArray(node)) node.forEach(collect);
        else if (node && typeof node === "object") {
          Object.entries(node).forEach(([key, value]) => {
            if (key === "Fn::Join") joins.push(value as unknown[]);
            collect(value);
          });
        }
      };
      collect(assume.Resource);
      expect(joins.length).toBeGreaterThan(0);
      joins.forEach((join) => expect(typeof join[0]).toBe("string"));
    });

    test("the allowed account ids must be 12-digit ids separated by commas, at most 25", () => {
      const pattern = new RegExp(template.toJSON().Parameters.AllowedSpokeAccountIds.AllowedPattern);
      const ids = (count: number) => Array.from({ length: count }, (_, index) => String(100000000000 + index)).join(",");
      expect(pattern.test("")).toBe(true);
      expect(pattern.test("123456789012")).toBe(true);
      expect(pattern.test("123456789012,210987654321")).toBe(true);
      expect(pattern.test("12345")).toBe(false);
      expect(pattern.test("123456789012,")).toBe(false);
      expect(pattern.test(ids(25))).toBe(true);
      expect(pattern.test(ids(26))).toBe(false);
    });

    test("the organization parameters are empty or off by default and validate their shape", () => {
      const parameters = template.toJSON().Parameters;
      expect(parameters.AllowedOrganizationIds.Default).toBe("");
      expect(parameters.OrgSyncSchedule.Default).toBe("rate(1 day)");
      const orgs = new RegExp(parameters.AllowedOrganizationIds.AllowedPattern);
      const list = (count: number) => Array.from({ length: count }, (_, index) => `o-abcde1234${index}`).join(",");
      expect(orgs.test("")).toBe(true);
      expect(orgs.test("o-abcde12345")).toBe(true);
      expect(orgs.test(list(10))).toBe(true);
      expect(orgs.test(list(11))).toBe(false);
      expect(orgs.test("O-abcde12345")).toBe(false);
      expect(orgs.test("o-short")).toBe(false);
      expect(orgs.test("123456789012")).toBe(false);
      const schedule = new RegExp(parameters.OrgSyncSchedule.AllowedPattern);
      expect(schedule.test("rate(1 day)")).toBe(true);
      expect(schedule.test("cron(0 5 * * ? *)")).toBe(true);
      expect(schedule.test("daily")).toBe(false);
    });

    test("the registry settings reach the agent and the scanner through the shared environment", () => {
      const names = ["FLEET_SCAN_SCHEDULE", "REGISTRY_LIST_CACHE_SECONDS", "ALLOWED_ORGANIZATION_IDS", "ALLOWED_SPOKE_ACCOUNT_IDS"];
      for (const handler of ["lambda_handler.handler", "src.fleet.scanner.handler"]) {
        const variables = functionByHandler(handler)[1].Properties.Environment.Variables;
        names.forEach((name) => expect(variables).toHaveProperty(name));
        expect(variables.FLEET_SCAN_SCHEDULE).toEqual({ Ref: "FleetScanSchedule" });
        expect(variables.REGISTRY_LIST_CACHE_SECONDS).toBe("60");
        expect(variables.ALLOWED_ORGANIZATION_IDS).toEqual({ Ref: "AllowedOrganizationIds" });
      }
    });

    test("the spoke list is enforced by the registry only while organizations are listed", () => {
      const json = template.toJSON();
      const variables = functionByHandler("lambda_handler.handler")[1].Properties.Environment.Variables;
      const [condition, whenListed, otherwise] = variables.ALLOWED_SPOKE_ACCOUNT_IDS["Fn::If"];
      expect(json.Conditions[condition]).toEqual({ "Fn::Not": [{ "Fn::Equals": [{ Ref: "AllowedOrganizationIds" }, ""] }] });
      expect(whenListed).toEqual({ Ref: "AllowedSpokeAccountIds" });
      expect(otherwise).toBe("");
    });

    test("account parameters are read under the stack prefix and written only under accounts/", () => {
      const statements = statementsOfRole("AgentRole");
      const read = statements.find((statement) => statement.Sid === "ReadStackParameters")!;
      const write = statements.find((statement) => statement.Sid === "ManageAccountParameters")!;
      expect(JSON.stringify(read.Resource)).toContain("parameter/service-quota-agent/");
      expect(JSON.stringify(write.Resource)).toContain("/accounts/*");
      expect(actionsOf(write)).toEqual(expect.arrayContaining(["ssm:PutParameter", "ssm:DeleteParameter"]));
      expect(actionsOf(read)).not.toContain("ssm:PutParameter");
    });

    test("the key use for secure parameters is limited to calls made through SSM", () => {
      const decrypt = statementsOfRole("AgentRole").find((statement) => statement.Sid === "DecryptStackParametersThroughSsm")!;
      expect(actionsOf(decrypt)).toEqual(["kms:Decrypt"]);
      expect(decrypt.Condition).toEqual({ StringEquals: { "kms:ViaService": expect.anything() } });
      const encrypt = statementsOfRole("AgentRole").find((statement) => statement.Sid === "EncryptAccountParametersThroughSsm")!;
      expect([...actionsOf(encrypt)].sort()).toEqual(["kms:Encrypt", "kms:GenerateDataKey"]);
      expect(encrypt.Condition).toEqual(decrypt.Condition);
      // the scanner decrypts parameters but never encrypts: it cannot register an account
      expect(statementsOfRole("ScannerRole").flatMap(actionsOf)).not.toContain("kms:Encrypt");
    });

    test("the scanner can assume spoke roles too but cannot register accounts", () => {
      const statements = statementsOfRole("ScannerRole");
      expect(statements.find((statement) => statement.Sid === "AssumeSpokeRoles")).toBeDefined();
      expect(statements.find((statement) => statement.Sid === "ManageAccountParameters")).toBeUndefined();
    });

    test("the agent environment names both roles that spokes must trust", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      const variables = agent.Properties.Environment.Variables;
      expect(variables.HUB_AGENT_ROLE_ARN["Fn::GetAtt"][0]).toMatch(/AgentRole/);
      expect(variables.HUB_SCANNER_ROLE_ARN["Fn::GetAtt"][0]).toMatch(/ScannerRole/);
      expect(variables.HUB_AGENT_ROLE_ARN).not.toEqual(variables.HUB_SCANNER_ROLE_ARN);
    });
  });

  describe("quota increase permission", () => {
    test("is attached only when AllowQuotaIncrease is true and is limited to the quotas of the account in the stack region", () => {
      const [, policy] = resourcesOfType("AWS::IAM::Policy").find(([id]) => id.includes("QuotaIncreasePolicy"))!;
      expect(template.toJSON().Conditions[(policy as unknown as { Condition: string }).Condition]).toEqual({
        "Fn::Equals": [{ Ref: "AllowQuotaIncrease" }, "true"],
      });
      expect(policy.Properties.PolicyDocument.Statement[0]).toMatchObject({
        Action: "servicequotas:RequestServiceQuotaIncrease",
        Condition: { StringEquals: { "aws:RequestedRegion": { Ref: "AWS::Region" } } },
      });
      const resource = JSON.stringify(policy.Properties.PolicyDocument.Statement[0].Resource);
      expect(resource).toContain("servicequotas");
      expect(resource).toContain(":*/*");
      expect(resource).toContain('{"Ref":"AWS::Region"}');
      expect(resource).toContain('{"Ref":"AWS::AccountId"}');
      expect(policy.Properties.PolicyDocument.Statement[0].Resource).not.toBe("*");
    });

    test("is not granted to the fleet scanner", () => {
      expect(allowedActions("ScannerRole")).not.toContain("servicequotas:RequestServiceQuotaIncrease");
    });
  });

  describe("fleet scanner", () => {
    test("runs the scanner handler with its own role, reserved concurrency 1, a DLQ and the shared environment", () => {
      const [, scanner] = functionByHandler("src.fleet.scanner.handler");
      expect(scanner.Properties).toMatchObject({ Timeout: 900, MemorySize: 1024 });
      expect(scanner.Properties.ReservedConcurrentExecutions["Fn::If"][1]).toBe(1);
      expect(scanner.Properties.DeadLetterConfig.TargetArn).toBeDefined();
      expect(Object.keys(scanner.Properties.Environment.Variables)).toEqual(
        expect.arrayContaining(["SCAN_SERVICES", "ALERT_TOPIC_ARN", "FLEET_SCAN_MODEL_MAX_PER_DAY", "PROACTIVE_MODEL_ID", "SSM_PREFIX", "STATE_TABLE", "AUDIT_TABLE", "QS_PLUGINS", "SCAN_REGIONS", "DEFAULT_REGION", "HUB_ACCOUNT_ID", "BEDROCK_GUARDRAIL_VERSION", "MODEL_ID", "SPOKE_ROLE_NAME", "ALLOWED_ORGANIZATION_IDS", "ALLOWED_SPOKE_ACCOUNT_IDS"])
      );
      const agentRoleRef = functionByHandler("lambda_handler.handler")[1].Properties.Role;
      expect(scanner.Properties.Role).not.toEqual(agentRoleRef);
    });

    test("its role covers assuming spoke roles, reading accounts, state, alerts and the model, and nothing destructive", () => {
      const sids = statementsOfRole("ScannerRole").map((statement) => statement.Sid);
      expect(sids).toEqual(expect.arrayContaining(["AssumeSpokeRoles", "ReadStackParameters", "StateTable", "AuditAppendOnly", "ServiceQuotasRead"]));
      // The scan model is a managed policy; the old inline BedrockInvoke and the SSM model setting are gone.
      expect(sids).not.toContain("BedrockInvoke");
      expect(sids).not.toContain("ReadModelSetting");
      // The scanner holds the scan model only (never the chat model), plus the conditional organization reads.
      expect(managedStatementsOfRole("ScannerRole").map((statement) => statement.Sid).sort()).toEqual(
        ["AssumeOrgReaderRole", "BedrockInvokeScanModel", "BedrockInvokeScanModelRouted", "OrganizationsReadInHubAccount"]
      );
      const actions = allowedActions("ScannerRole");
      expect(actions).toEqual(expect.arrayContaining(["sns:Publish"]));
      expect(actions).not.toContain("servicequotas:RequestServiceQuotaIncrease");
    });

    test("is triggered by the schedule parameters and can be switched off", () => {
      template.hasResourceProperties("AWS::Events::Rule", {
        ScheduleExpression: { Ref: "FleetScanSchedule" },
        State: { "Fn::If": [Match.anyValue(), "ENABLED", "DISABLED"] },
      });
      const parameters = template.toJSON().Parameters;
      expect(parameters.FleetScanSchedule.Default).toBe("rate(3 hours)");
      expect(parameters.FleetScanEnabled).toMatchObject({ Default: "true", AllowedValues: ["true", "false"] });
    });

    test("alarms on scan failures", () => {
      template.hasResourceProperties("AWS::CloudWatch::Alarm", { AlarmDescription: Match.stringLikeRegexp("fleet scan failed") });
    });
  });

  describe("code and stack alignment", () => {
    const stateTableStatement = (rolePrefix: string) => statementsOfRole(rolePrefix).find((statement) => statement.Sid === "StateTable")!;

    test("neither application role can Scan the state table: the registry is listed with a Query on one partition", () => {
      ["AgentRole", "ScannerRole"].forEach((role) => {
        const actions = actionsOf(stateTableStatement(role));
        expect(actions).not.toContain("dynamodb:Scan");
        expect(actions.sort()).toEqual(
          ["dynamodb:BatchGetItem", "dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"].sort()
        );
      });
    });

    test("POST /fleet/scan reaches the scanner: the agent gets its name and may invoke that one function", () => {
      const [, agent] = functionByHandler("lambda_handler.handler");
      const [scannerId] = functionByHandler("src.fleet.scanner.handler");
      expect(agent.Properties.Environment.Variables.FLEET_SCANNER_FUNCTION).toEqual({ Ref: scannerId });
      const invoke = statementsOfRole("AgentRole").find((statement) => statement.Sid === "StartFleetScan")!;
      expect(actionsOf(invoke)).toEqual(["lambda:InvokeFunction"]);
      expect(invoke.Resource).toEqual({ "Fn::GetAtt": [scannerId, "Arn"] });
      expect(allowedActions("ScannerRole")).not.toContain("lambda:InvokeFunction");
    });

    test("the dashboard graphs metrics the code really emits", () => {
      const [, dashboard] = resourcesOfType("AWS::CloudWatch::Dashboard")[0];
      const body = JSON.stringify(dashboard.Properties.DashboardBody);
      expect(body).toContain("ChatTurn");
      expect(body).toContain("AuditWriteFailed");
      expect(body).toContain("SEARCH('{QuotaMonitor/Agent,Status}");
      expect(body).toContain("PipelineExecution");
      expect(body).not.toContain("APIInvocation");
    });

    test("model access uses real IAM actions only: Converse is authorized by InvokeModel", () => {
      ["AgentRole", "ScannerRole"].forEach((role) => {
        const actions = [...allowedActions(role), ...managedStatementsOfRole(role).flatMap(actionsOf)].filter((action) => action.startsWith("bedrock:"));
        expect(actions).toEqual(expect.arrayContaining(["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream", "bedrock:ApplyGuardrail"]));
        expect(actions.filter((action) => /bedrock:Converse/.test(action))).toEqual([]);
      });
    });

    test("no role may write metrics directly: the code emits them as EMF log lines", () => {
      ["AgentRole", "ScannerRole", "ExporterRole"].forEach((role) => expect(allowedActions(role)).not.toContain("cloudwatch:PutMetricData"));
    });

    test("the agent can look up instance types for the what-if tool", () => {
      expect(allowedActions("AgentRole")).toContain("ec2:DescribeInstanceTypes");
    });

    test("the exporter gets the archive bucket name and may only PutObject into it", () => {
      const [, exporter] = functionByHandler("src.audit.exporter.handler");
      expect(exporter.Properties.Environment.Variables.AUDIT_ARCHIVE_BUCKET.Ref).toMatch(/AuditArchive.*Bucket/);
      expect(allowedActions("ExporterRole").filter((action) => action.startsWith("s3:"))).toEqual(["s3:PutObject"]);
    });

    test("per-user daily caps default to 300 requests and 1,500,000 tokens", () => {
      const parameters = template.toJSON().Parameters;
      expect(parameters.UserDailyMaxRequests.Default).toBe(300);
      expect(parameters.UserDailyMaxTokens.Default).toBe(1500000);
    });

    test("ScanRegions is optional and validated as a comma-separated list of regions", () => {
      const { ScanRegions } = template.toJSON().Parameters;
      expect(ScanRegions.Default).toBe("");
      const pattern = new RegExp(ScanRegions.AllowedPattern);
      ["", "us-east-1", "us-east-1,eu-west-1,ap-southeast-2", "us-gov-west-1"].forEach((value) => expect(value).toMatch(pattern));
      ["US-EAST-1", "us-east-1,", "us-east", "us-east-1 eu-west-1"].forEach((value) => expect(value).not.toMatch(pattern));
    });
  });

  describe("legacy poller", () => {
    test("no self poller, no event bus and only the fleet scan and organization sync schedules remain", () => {
      expect(resourcesOfType("AWS::Events::EventBus")).toHaveLength(0);
      expect(resourcesOfType("AWS::Events::Rule")).toHaveLength(2);
      const inlineCode = resourcesOfType("AWS::Lambda::Function").filter(([, resource]) => resource.Properties.Code?.ZipFile);
      expect(inlineCode).toHaveLength(0);
      expect(JSON.stringify(template.toJSON())).not.toMatch(/SelfPoller|ProactiveAnalysisRule/);
    });
  });

  describe("alerts and cost controls", () => {
    test("alarms notify an encrypted SNS topic with an optional e-mail subscription", () => {
      template.resourceCountIs("AWS::SNS::Topic", 1);
      template.hasResourceProperties("AWS::SNS::Topic", { KmsMasterKeyId: Match.anyValue() });
      const [, subscription] = resourcesOfType("AWS::SNS::Subscription")[0];
      expect(subscription.Properties).toMatchObject({ Protocol: "email", Endpoint: { Ref: "AlertEmail" } });
      expect(subscription.Condition).toBeDefined();
      expect(template.toJSON().Parameters.AlertEmail.Default).toBe("");
    });

    test("the key policy lets CloudWatch alarms publish to the topic", () => {
      const keys = resourcesOfType("AWS::KMS::Key").map(([, key]) => JSON.stringify(key.Properties.KeyPolicy));
      expect(keys.some((policy) => policy.includes("cloudwatch.amazonaws.com"))).toBe(true);
    });

    test("a monthly budget notifies at 50, 80 and 100 percent when an e-mail address is given", () => {
      const [, budget] = resourcesOfType("AWS::Budgets::Budget")[0];
      expect(budget.Condition).toBeDefined();
      expect(budget.Properties.Budget).toMatchObject({ BudgetType: "COST", TimeUnit: "MONTHLY", BudgetLimit: { Amount: { Ref: "MonthlyBudgetUsd" }, Unit: "USD" } });
      const thresholds = (budget.Properties.NotificationsWithSubscribers as Array<{ Notification: { Threshold: number } }>).map((entry) => entry.Notification.Threshold);
      expect(thresholds).toEqual([50, 80, 100]);
      expect(template.toJSON().Parameters.MonthlyBudgetUsd.Default).toBe(150);
    });

    test("the budget carries the Project and auto-delete tags (its L1 takes them as a property)", () => {
      const [, budget] = resourcesOfType("AWS::Budgets::Budget")[0];
      expect(budget.Properties.ResourceTags).toEqual(Object.entries(PROJECT_TAGS).map(([Key, Value]) => ({ Key, Value })));
      expect(budget.Properties.ResourceTags).toEqual([
        { Key: "Project", Value: "ServiceQuotaAgent" },
        { Key: "auto-delete", Value: "never" },
      ]);
    });

    test("agent errors, throttles and duration are alarmed, the agent DLQ alarm is gone and every alarm uses the topic", () => {
      ["Agent Lambda function errors", "Agent Lambda throttles", "p99 duration"].forEach((text) =>
        template.hasResourceProperties("AWS::CloudWatch::Alarm", { AlarmDescription: Match.stringLikeRegexp(text) })
      );
      expect(JSON.stringify(template.toJSON())).not.toMatch(/DLQDepthAlarm|agent DLQ/);
      expect(resourcesOfType("AWS::CloudWatch::Alarm")).toHaveLength(16);
      for (const [, alarm] of resourcesOfType("AWS::CloudWatch::Alarm")) {
        expect(alarm.Properties.AlarmActions).toHaveLength(1);
        expect(alarm.Properties.OKActions).toHaveLength(1);
        expect(alarm.Properties.InsufficientDataActions).toHaveLength(1);
      }
    });

    test("AgentDurationAlarm fires on p99 above 25 seconds in 2 of 3 periods, below the 29 second gateway window", () => {
      const [, alarm] = resourcesOfType("AWS::CloudWatch::Alarm").find(([id]) => id.includes("AgentDurationAlarm"))!;
      expect(alarm.Properties).toMatchObject({
        Namespace: "AWS/Lambda",
        MetricName: "Duration",
        ExtendedStatistic: "p99",
        Threshold: 25000,
        ComparisonOperator: "GreaterThanThreshold",
        EvaluationPeriods: 3,
        DatapointsToAlarm: 2,
        Period: 300,
        TreatMissingData: "notBreaching",
      });
    });

    test("API Gateway 5XXError (sum above 0) and Latency (p99 above 25000 ms) alarm in 2 of 3 periods on the free stage metrics", () => {
      const alarms = resourcesOfType("AWS::CloudWatch::Alarm").filter(([, alarm]) => alarm.Properties.Namespace === "AWS/ApiGateway");
      expect(alarms).toHaveLength(2);
      const byMetric: Record<string, Record<string, unknown>> = Object.fromEntries(alarms.map(([, alarm]) => [alarm.Properties.MetricName, alarm.Properties]));
      expect(byMetric["5XXError"]).toMatchObject({ Statistic: "Sum", Threshold: 0, ComparisonOperator: "GreaterThanThreshold", EvaluationPeriods: 3, DatapointsToAlarm: 2, Period: 300, TreatMissingData: "notBreaching" });
      expect(byMetric["Latency"]).toMatchObject({ ExtendedStatistic: "p99", Threshold: 25000, ComparisonOperator: "GreaterThanThreshold", EvaluationPeriods: 3, DatapointsToAlarm: 2, Period: 300, TreatMissingData: "notBreaching" });
      for (const properties of Object.values(byMetric)) {
        // API-level and stage-level dimensions only: the per-method series (Method, Resource) are billed and no longer exist.
        expect((properties.Dimensions as Array<{ Name: string }>).map((dimension) => dimension.Name).sort()).toEqual(["ApiName", "Stage"]);
      }
    });

    test("alarm metrics: 15 single-metric alarms plus the 4 metrics of the spend alarm, which the fixed cost model prices", () => {
      const alarmMetrics = resourcesOfType("AWS::CloudWatch::Alarm").reduce(
        (sum, [, alarm]) => sum + (alarm.Properties.Metrics ? (alarm.Properties.Metrics as Array<{ MetricStat?: unknown }>).filter((m) => m.MetricStat).length : 1),
        0
      );
      expect(alarmMetrics).toBe(19);
    });

    test("alarm names are generated so two stacks in one account cannot collide", () => {
      for (const [, alarm] of resourcesOfType("AWS::CloudWatch::Alarm")) {
        expect(alarm.Properties.AlarmName).toBeUndefined();
      }
    });
  });

  describe("API", () => {
    // Lambda caps the resource-based policy of one function at 20,480 bytes. API Gateway adds one statement per method (plus a second
    // one for the console test stage unless allowTestInvoke is false), so the number of routes is bounded by that cap: at the
    // statement size estimated below (about 470 bytes with the longest Sid and function name; a typical one is 370 to 410) roughly 43
    // methods fit, and the test fails above 75 percent of the cap, that is above 32 methods (28 exist
    // today). With the test-invoke statements the 28 methods of this API took 56 statements (about 25 KB) and the deployment rolled
    // back.
    const LAMBDA_POLICY_CAP_BYTES = 20480;
    const MAX_SHARE_OF_CAP = 0.75;
    const SID_BYTES = 100; // the statement id CloudFormation gives a Lambda permission is at most 100 characters
    const FUNCTION_NAME_BYTES = 64; // the longest function name Lambda accepts

    test("the resource policy of the agent function stays below 75 percent of the 20,480-byte Lambda limit", () => {
      const agentId = functionByHandler("lambda_handler.handler")[0];
      const permissions = resourcesOfType("AWS::Lambda::Permission").filter(([, permission]) => JSON.stringify(permission.Properties.FunctionName).includes(agentId));
      const apiPermissions = permissions.filter(([, permission]) => permission.Properties.Principal === "apigateway.amazonaws.com");
      const methodCount = resourcesOfType("AWS::ApiGateway::Method").filter(([, method]) => method.Properties.Integration?.Type === "AWS_PROXY").length;
      expect(methodCount).toBeGreaterThan(20);
      // exactly one invoke permission per Lambda-backed method, and none for the console test stage
      expect(apiPermissions).toHaveLength(methodCount);
      for (const [, permission] of apiPermissions) expect(JSON.stringify(permission.Properties.SourceArn)).not.toContain("test-invoke-stage");

      // The statement Lambda stores for each permission, rendered from the template with the longest Sid and function name.
      const render = (node: unknown) =>
        evaluate(node, {}, {}, {
          unknownRef: (name) => ({ "AWS::Partition": "aws", "AWS::Region": "ap-southeast-2", "AWS::AccountId": "123456789012" })[name] ?? (/Stage/.test(name) ? "prod" : "a1b2c3d4e5"),
          getAtt: () => `arn:aws:lambda:ap-southeast-2:123456789012:function:${"f".repeat(FUNCTION_NAME_BYTES)}`,
        });
      const bytes = apiPermissions.map(([, permission]) =>
        Buffer.byteLength(
          JSON.stringify({
            Sid: "s".repeat(SID_BYTES),
            Effect: "Allow",
            Principal: { Service: permission.Properties.Principal },
            Action: permission.Properties.Action,
            Resource: render(permission.Properties.FunctionName),
            Condition: { ArnLike: { "AWS:SourceArn": render(permission.Properties.SourceArn) } },
          })
        )
      );
      const total = bytes.reduce((sum, size) => sum + size, 0);
      // a statement is about 370 to 410 bytes with a typical Sid and about 460 to 480 bytes with the longest Sid and function name
      expect(Math.min(...bytes)).toBeGreaterThan(300);
      expect(Math.max(...bytes)).toBeLessThan(500);
      expect(total).toBeLessThan(MAX_SHARE_OF_CAP * LAMBDA_POLICY_CAP_BYTES);
      // the statements the pair of permissions per method would have added overflow the cap, which is what the guard is for
      expect(2 * total).toBeGreaterThan(LAMBDA_POLICY_CAP_BYTES);
    });

    const routes = [
      ["POST", "/query"], ["POST", "/pipeline"], ["GET", "/pipeline/status"], ["GET", "/pipeline/runs"],
      ["DELETE", "/session/{session_id}"], ["GET", "/audit/events"], ["GET", "/accounts"], ["PUT", "/accounts/{account_id}"],
      ["DELETE", "/accounts/{account_id}"], ["POST", "/accounts/{account_id}/verify"], ["GET", "/plugins"], ["POST", "/fleet/scan"], ["GET", "/catalog"],
      // model, organizations and workloads
      ["GET", "/model"], ["GET", "/accounts/summary"], ["POST", "/accounts/resolve"],
      ["GET", "/organizations"], ["GET", "/organizations/{org_id}"], ["PUT", "/organizations/{org_id}"], ["DELETE", "/organizations/{org_id}"],
      ["GET", "/organizations/{org_id}/ous"], ["POST", "/organizations/{org_id}/sync"], ["POST", "/organizations/{org_id}/verify"],
      ["GET", "/workloads"], ["POST", "/workloads"], ["PUT", "/workloads/{workload_id}"], ["DELETE", "/workloads/{workload_id}"],
      ["GET", "/workloads/{workload_id}/dashboard"],
    ];

    /** Full path of an API Gateway resource, walking the ParentId chain in the template. */
    const pathOf = (logicalId: string): string => {
      const resources = template.toJSON().Resources;
      const segments: string[] = [];
      let current = resources[logicalId];
      while (current && current.Type === "AWS::ApiGateway::Resource") {
        segments.unshift(current.Properties.PathPart);
        const parent = current.Properties.ParentId;
        current = parent.Ref ? resources[parent.Ref] : undefined;
      }
      return `/${segments.join("/")}`;
    };
    const methods = () =>
      resourcesOfType("AWS::ApiGateway::Method").map(([, method]) => ({
        method: method.Properties.HttpMethod as string,
        path: method.Properties.ResourceId.Ref ? pathOf(method.Properties.ResourceId.Ref) : "/",
        auth: method.Properties.AuthorizationType as string,
      }));

    test.each(routes)("%s %s exists and requires a Cognito token", (httpMethod, route) => {
      expect(methods()).toContainEqual({ method: httpMethod, path: route, auth: "COGNITO_USER_POOLS" });
    });

    test("only /health is public", () => {
      const open = methods().filter((entry) => entry.auth === "NONE" && entry.method !== "OPTIONS");
      expect(open).toEqual([{ method: "GET", path: "/health", auth: "NONE" }]);
    });

    test("preflight answers for the new routes and allows DELETE and PUT from the console origin only", () => {
      const preflight = methods().filter((entry) => entry.method === "OPTIONS");
      ["/session/{session_id}", "/accounts/{account_id}", "/audit/events", "/fleet/scan", "/model", "/organizations/{org_id}/sync", "/workloads/{workload_id}/dashboard"].forEach((route) =>
        expect(preflight.map((entry) => entry.path)).toContain(route)
      );
      const [, options] = resourcesOfType("AWS::ApiGateway::Method").find(([, method]) => method.Properties.HttpMethod === "OPTIONS")!;
      const headers = options.Properties.Integration.IntegrationResponses[0].ResponseParameters;
      expect(headers["method.response.header.Access-Control-Allow-Origin"]).toBe(`'${ORIGIN}'`);
      expect(headers["method.response.header.Access-Control-Allow-Methods"]).toContain("DELETE");
      expect(headers["method.response.header.Access-Control-Allow-Methods"]).toContain("PUT");
      expect(headers["method.response.header.Access-Control-Allow-Headers"]).toContain("X-Correlation-Id");
      expect(headers["method.response.header.Access-Control-Expose-Headers"]).toBe("'X-Correlation-Id'");
    });

    test.each(["UNAUTHORIZED", "ACCESS_DENIED", "EXPIRED_TOKEN", "THROTTLED", "DEFAULT_4XX", "DEFAULT_5XX"])(
      "gateway response %s carries CORS headers, the correlation id and a JSON body",
      (type) => {
        template.hasResourceProperties("AWS::ApiGateway::GatewayResponse", {
          ResponseType: type,
          ResponseParameters: Match.objectLike({
            "gatewayresponse.header.Access-Control-Allow-Origin": `'${ORIGIN}'`,
            "gatewayresponse.header.Access-Control-Allow-Headers": Match.stringLikeRegexp("Authorization"),
            "gatewayresponse.header.Access-Control-Expose-Headers": "'X-Correlation-Id'",
            "gatewayresponse.header.X-Correlation-Id": "method.request.header.X-Correlation-Id",
          }),
          ResponseTemplates: { "application/json": Match.stringLikeRegexp('"correlation_id":"\\$context.requestId"') },
        });
      }
    );

    test("access logs are JSON with identity, correlation and latency fields", () => {
      const [, stage] = resourcesOfType("AWS::ApiGateway::Stage")[0];
      const format = JSON.parse(stage.Properties.AccessLogSetting.Format);
      expect(Object.keys(format)).toEqual(
        expect.arrayContaining(["requestId", "correlationId", "ip", "sub", "email", "method", "resourcePath", "status", "responseLatency", "integrationStatus", "errorMessage"])
      );
      expect(format.sub).toBe("$context.authorizer.claims.sub");
      expect(format.email).toBe("$context.authorizer.claims.email");
      expect(format.integrationRequestId).toBe("$context.integration.requestId");
    });

    test("the execution log group exists before the stage under the name API Gateway uses", () => {
      template.hasResourceProperties("AWS::Logs::LogGroup", {
        LogGroupName: { "Fn::Join": ["", ["API-Gateway-Execution-Logs_", { Ref: Match.stringLikeRegexp("AgentApi") }, "/prod"]] },
      });
      const [, stage] = resourcesOfType("AWS::ApiGateway::Stage")[0];
      expect(JSON.stringify(stage.DependsOn)).toContain("ApiExecutionLogs");
    });

    test("the stage keeps tracing and the regional web ACL", () => {
      template.hasResourceProperties("AWS::ApiGateway::Stage", { StageName: "prod", TracingEnabled: true });
      template.resourceCountIs("AWS::WAFv2::WebACLAssociation", 1);
    });

    test("the common rule set only counts SizeRestrictions_BODY (bodies above 8 KB are legitimate) and keeps every other rule as it is", () => {
      const [, acl] = resourcesOfType("AWS::WAFv2::WebACL")[0];
      const rules = acl.Properties.Rules as Array<{ Name: string; OverrideAction?: unknown; Statement: { ManagedRuleGroupStatement?: Record<string, unknown> } }>;
      const common = rules.find((rule) => rule.Name === "AWS-AWSManagedRulesCommonRuleSet");
      expect(common?.Statement.ManagedRuleGroupStatement).toEqual({
        VendorName: "AWS",
        Name: "AWSManagedRulesCommonRuleSet",
        RuleActionOverrides: [{ Name: "SizeRestrictions_BODY", ActionToUse: { Count: {} } }],
      });
      // The group as a whole still acts: no group-level override to Count, so every other rule blocks as AWS defines it.
      expect(common?.OverrideAction).toEqual({ None: {} });
      // No other managed group and no rate rule is weakened.
      for (const rule of rules.filter((candidate) => candidate !== common)) {
        expect(JSON.stringify(rule.Statement)).not.toContain("RuleActionOverrides");
      }
      const rate = rules.find((rule) => rule.Name === "RateLimit") as unknown as { Action: unknown; Statement: unknown; VisibilityConfig: unknown };
      expect(rate.Action).toEqual({ Block: {} });
      // The limit and the key are the protection: 2,000 requests in five minutes per source address, nothing else.
      expect(rate.Statement).toEqual({ RateBasedStatement: { Limit: 2000, AggregateKeyType: "IP" } });
      expect(rate.VisibilityConfig).toEqual({ CloudWatchMetricsEnabled: true, SampledRequestsEnabled: true, MetricName: "RateLimit" });
      // names and priorities: the managed groups are evaluated first, the rate rule last
      expect(rules.map((rule) => [rule.Name, (rule as unknown as { Priority: number }).Priority])).toEqual([
        ["AWS-AWSManagedRulesCommonRuleSet", 1],
        ["AWS-AWSManagedRulesKnownBadInputsRuleSet", 2],
        ["RateLimit", 3],
      ]);
      expect(rules).toHaveLength(3);
    });

    // The number of methods is derived from the fixed cost model, which another test compares with the synthesized template.
    const pricing = JSON.parse(fs.readFileSync(path.join(__dirname, "../../../scripts/pricing.json"), "utf-8"));
    const methodCount: number = pricing.fixed.template_counts.api_gateway_methods;

    test(`detailed per-method metrics are off, so the ${methodCount} methods create no billed custom metric series`, () => {
      const [, stage] = resourcesOfType("AWS::ApiGateway::Stage")[0];
      expect(stage.Properties.MethodSettings).toEqual([expect.objectContaining({ HttpMethod: "*", ResourcePath: "/*", MetricsEnabled: false })]);
      expect(JSON.stringify(stage.Properties.MethodSettings)).not.toContain('"MetricsEnabled":true');
      expect(methods()).toHaveLength(methodCount);
    });

    test("no alarm or dashboard widget reads a per-method API Gateway series", () => {
      for (const [id, alarm] of resourcesOfType("AWS::CloudWatch::Alarm")) {
        if (alarm.Properties.Namespace === "AWS/ApiGateway") {
          const names = (alarm.Properties.Dimensions as Array<{ Name: string }>).map((dimension) => dimension.Name);
          expect({ id, names: names.sort() }).toEqual({ id, names: ["ApiName", "Stage"] });
        }
      }
      const [, dashboard] = resourcesOfType("AWS::CloudWatch::Dashboard")[0];
      const body = JSON.stringify(dashboard.Properties.DashboardBody);
      expect(body).toContain("AWS/ApiGateway");
      expect(body).toContain("5XXError");
      expect(body).toContain("Latency");
      expect(body).not.toMatch(/\\"(Method|Resource)\\"/);
      expect(body).not.toContain("AgentDLQ");
    });
  });

  describe("guardrail", () => {
    test("blocks prompt attacks on input at the highest strength and applies to output with none", () => {
      template.hasResourceProperties("AWS::Bedrock::Guardrail", {
        ContentPolicyConfig: { FiltersConfig: Match.arrayWith([{ Type: "PROMPT_ATTACK", InputStrength: "HIGH", OutputStrength: "NONE" }]) },
      });
    });

    test("publishes an immutable version that the Lambda environment references", () => {
      template.resourceCountIs("AWS::Bedrock::GuardrailVersion", 1);
      template.hasResourceProperties("AWS::Bedrock::GuardrailVersion", { GuardrailIdentifier: { "Fn::GetAtt": [Match.stringLikeRegexp("AgentGuardrail"), "GuardrailId"] } });
    });
  });

  describe("log groups", () => {
    test("every log group is encrypted with a key and expires after LogRetentionDays", () => {
      const groups = resourcesOfType("AWS::Logs::LogGroup");
      expect(groups.length).toBeGreaterThanOrEqual(5);
      for (const [id, group] of groups) {
        expect({ id, kms: group.Properties.KmsKeyId !== undefined }).toEqual({ id, kms: true });
        expect({ id, retention: group.Properties.RetentionInDays }).toEqual({ id, retention: { Ref: "LogRetentionDays" } });
      }
      expect(template.toJSON().Parameters.LogRetentionDays.Default).toBe("30");
    });

    test("the agent, exporter, scanner, access and execution logs are all covered", () => {
      const names = resourcesOfType("AWS::Logs::LogGroup").map(([id]) => id);
      ["AgentLogGroup", "ExporterLogs", "ScannerLogs", "OrgSyncLogs", "ApiAccessLogs", "ApiExecutionLogs"].forEach((fragment) =>
        expect(names.some((name) => name.includes(fragment))).toBe(true)
      );
    });
  });

  describe("agent policies", () => {
    test("Bedrock access is a managed policy per model slot, derived from the model ids (model-infrastructure.test.ts has the detail)", () => {
      expect(statementsOfRole("AgentRole").find((statement) => statement.Sid === "BedrockInvoke")).toBeUndefined();
      expect(managedStatementsOfRole("AgentRole").map((statement) => statement.Sid).sort()).toEqual(
        ["AssumeOrgReaderRole", "BedrockInvokeChatModel", "BedrockInvokeChatModelRouted", "BedrockInvokeScanModel", "BedrockInvokeScanModelRouted", "OrganizationsReadInHubAccount"]
      );
    });

    test("the state table is reachable by the agent role but not by the audit exporter", () => {
      expect(statementsOfRole("AgentRole").find((statement) => statement.Sid === "StateTable")).toBeDefined();
      expect(statementsOfRole("AuditArchiveExporterRole").find((statement) => statement.Sid === "StateTable")).toBeUndefined();
    });
  });
});
