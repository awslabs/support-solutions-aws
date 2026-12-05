// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import { ORG_READER_ROLE_NAME, ORGANIZATIONS_READ_ACTIONS } from "../lib/org-access";
import { evaluate, Parameters } from "./cfn-eval";
import { synthHub } from "./hub-template";

// Organization infrastructure: the OrgSync function and its schedule, the organization IAM, the allow-list conditions,
// the two organization alarms and the outputs.

type Statement = { Sid?: string; Effect: string; Action: string | string[]; Resource: unknown; Condition?: unknown };

const AGENT = "lambda_handler.handler";
const SCANNER = "src.fleet.scanner.handler";
const ORG_SYNC = "src.accounts.org_sync.handler";
const ORG_ID = "o-abcde12345";
const ID_A = "111122223333";
const ID_B = "444455556666";

describe("organization infrastructure", () => {
  let template: Template;
  let json: ReturnType<Template["toJSON"]>;

  beforeAll(() => {
    template = synthHub();
    json = template.toJSON();
  });

  const resourcesOfType = (type: string) => Object.entries(template.findResources(type));
  const functionByHandler = (handler: string) => {
    const match = resourcesOfType("AWS::Lambda::Function").find(([, resource]) => resource.Properties.Handler === handler);
    if (!match) throw new Error(`no function with handler ${handler}`);
    return match;
  };
  const environmentOf = (handler: string) => functionByHandler(handler)[1].Properties.Environment.Variables as Record<string, unknown>;
  const statementsOf = (type: "AWS::IAM::Policy" | "AWS::IAM::ManagedPolicy", rolePrefix: string): Statement[] =>
    resourcesOfType(type)
      .filter(([, policy]) => ((policy.Properties.Roles ?? []) as Array<{ Ref: string }>).some((role) => role.Ref.includes(rolePrefix)))
      .flatMap(([, policy]) => policy.Properties.PolicyDocument.Statement as Statement[]);
  const actionsOf = (statement: Statement) => ([] as string[]).concat(statement.Action);
  const defaults = (): Parameters =>
    Object.fromEntries(Object.entries(json.Parameters as Record<string, { Default?: unknown }>).map(([name, parameter]) => [name, String(parameter.Default ?? "")]));
  const render = (node: unknown, overrides: Parameters = {}) =>
    evaluate(node, { ...defaults(), ...overrides }, json.Conditions, {
      unknownRef: (name) => ({ "AWS::Partition": "aws", "AWS::Region": "us-east-1", "AWS::AccountId": "123456789012" })[name] ?? `<${name}>`,
    });
  const conditionIdOf = (suffix: string): string => {
    const match = Object.keys(json.Conditions as Record<string, unknown>).find((id) => id.includes(suffix));
    if (!match) throw new Error(`no condition ${suffix}`);
    return match;
  };

  describe("the allow lists", () => {
    test("the agent, the scanner and OrgSync all carry both lists, so the registry enforces them wherever it is read", () => {
      [AGENT, SCANNER, ORG_SYNC].forEach((handler) => {
        const variables = environmentOf(handler);
        expect(variables.ALLOWED_ORGANIZATION_IDS).toEqual({ Ref: "AllowedOrganizationIds" });
        expect(render(variables.ALLOWED_SPOKE_ACCOUNT_IDS, { AllowedSpokeAccountIds: ID_A, AllowedOrganizationIds: ORG_ID })).toBe(ID_A);
        // Without organizations IAM enforces the spoke list, so the registry copy is empty.
        expect(render(variables.ALLOWED_SPOKE_ACCOUNT_IDS, { AllowedSpokeAccountIds: ID_A, AllowedOrganizationIds: "" })).toBe("");
        expect(variables.REGISTRY_LIST_CACHE_SECONDS).toBe("60");
        expect(variables.FLEET_SCAN_SCHEDULE).toEqual({ Ref: "FleetScanSchedule" });
      });
    });

    test("AllowedSpokeAccountIds accepts 25 ids and rejects 26", () => {
      const pattern = new RegExp((json.Parameters as Record<string, { AllowedPattern: string }>).AllowedSpokeAccountIds.AllowedPattern);
      const ids = (count: number) => Array.from({ length: count }, (_, index) => String(100000000000 + index)).join(",");
      expect(pattern.test(ids(25))).toBe(true);
      expect(pattern.test(ids(26))).toBe(false);
    });

    test("HasAllowedOrganizations and UseSpokeAccountAllowList: IAM enforces the spoke list only while no organization is listed", () => {
      const has = (json.Conditions as Record<string, unknown>)[conditionIdOf("HasAllowedOrganizations")];
      const use = (json.Conditions as Record<string, unknown>)[conditionIdOf("UseSpokeAccountAllowList")];
      const truth = (node: unknown, spoke: string, orgs: string) => evaluate(node, { ...defaults(), AllowedSpokeAccountIds: spoke, AllowedOrganizationIds: orgs }, json.Conditions);
      expect(truth(has, "", "")).toBe(false);
      expect(truth(has, ID_A, "")).toBe(false);
      expect(truth(has, "", ORG_ID)).toBe(true);
      expect(truth(use, "", "")).toBe(false);
      expect(truth(use, ID_A, "")).toBe(true);
      expect(truth(use, "", ORG_ID)).toBe(false);
      expect(truth(use, ID_A, ORG_ID)).toBe(false);
      expect(json.Conditions).not.toHaveProperty(conditionIdOf("HasAllowedOrganizations").replace("HasAllowedOrganizations", "HasAllowedSpokeAccounts"));
    });

    test("the assume-role resource follows the condition: an explicit list, or the role-name wildcard whenever organizations are listed", () => {
      const assume = statementsOf("AWS::IAM::Policy", "AgentRole").find((statement) => statement.Sid === "AssumeSpokeRoles")!;
      const rendered = (spoke: string, orgs: string) => render(assume.Resource, { AllowedSpokeAccountIds: spoke, AllowedOrganizationIds: orgs });
      const both = `${ID_A},${ID_B}`;
      expect(rendered(both, "")).toEqual([`arn:*:iam::${ID_A}:role/MultiAccountQuotaAgentSpokeRole`, `arn:*:iam::${ID_B}:role/MultiAccountQuotaAgentSpokeRole`]);
      expect(rendered("", "")).toEqual(["arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole"]);
      expect(rendered(both, ORG_ID)).toEqual(["arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole"]);
      expect(rendered("", ORG_ID)).toEqual(["arn:aws:iam::*:role/MultiAccountQuotaAgentSpokeRole"]);
    });
  });

  describe("OrgSync function", () => {

    test("runs the org_sync handler as the scanner role with 15 minutes, 1,024 MB and no reserved concurrency", () => {
      const [, orgSync] = functionByHandler(ORG_SYNC);
      const [, scanner] = functionByHandler(SCANNER);
      expect(orgSync.Properties).toMatchObject({
        Runtime: "python3.12",
        Timeout: 900,
        MemorySize: 1024,
        Description: "Imports the accounts of registered AWS organizations and verifies their roles",
      });
      expect(orgSync.Properties.Role).toEqual(scanner.Properties.Role);
      expect(orgSync.Properties.ReservedConcurrentExecutions).toBeUndefined();
      expect(orgSync.Properties.Code).toEqual(functionByHandler(AGENT)[1].Properties.Code);
    });

    test("has its own encrypted log group that follows LogRetentionDays", () => {
      const [id] = functionByHandler(ORG_SYNC);
      const [, orgSync] = functionByHandler(ORG_SYNC);
      const group = resourcesOfType("AWS::Logs::LogGroup").find(([logicalId]) => logicalId.includes("OrgSyncLogs"))!;
      expect(group[1].Properties.KmsKeyId).toBeDefined();
      expect(group[1].Properties.RetentionInDays).toEqual({ Ref: "LogRetentionDays" });
      expect(orgSync.Properties.LoggingConfig.LogGroup).toEqual({ Ref: group[0] });
      expect(id).toMatch(/OrgSync/);
    });

    test("asynchronous invocations are not retried and a sync that waited five minutes is dropped", () => {
      const [id] = functionByHandler(ORG_SYNC);
      const configs = resourcesOfType("AWS::Lambda::EventInvokeConfig").filter(([, config]) => JSON.stringify(config.Properties.FunctionName) === JSON.stringify({ Ref: id }));
      expect(configs).toHaveLength(1);
      expect(configs[0][1].Properties).toMatchObject({ MaximumRetryAttempts: 0, MaximumEventAgeInSeconds: 300, Qualifier: "$LATEST" });
    });

    test("its environment is the shared one plus the organization variables, and the agent names the function", () => {
      const variables = environmentOf(ORG_SYNC);
      expect(variables).toMatchObject({ ORG_READER_ROLE_NAME: ORG_READER_ROLE_NAME, ORG_MAX_MEMBERS: "2000", ORG_VERIFY_BATCH: "200" });
      ["MODEL_ID", "PROACTIVE_MODEL_ID", "STATE_TABLE", "AUDIT_TABLE", "SSM_PREFIX", "HUB_ACCOUNT_ID", "SPOKE_ROLE_NAME", "ALLOWED_ORGANIZATION_IDS", "ALLOWED_SPOKE_ACCOUNT_IDS", "REGISTRY_LIST_CACHE_SECONDS", "FLEET_SCAN_SCHEDULE"].forEach((name) =>
        expect(variables).toHaveProperty(name)
      );
      expect(variables).not.toHaveProperty("ORG_SYNC_FUNCTION");
      const [id] = functionByHandler(ORG_SYNC);
      expect(environmentOf(AGENT).ORG_SYNC_FUNCTION).toEqual({ Ref: id });
      expect(environmentOf(SCANNER)).not.toHaveProperty("ORG_SYNC_FUNCTION");
      expect(environmentOf(AGENT)).toMatchObject({ ORG_READER_ROLE_NAME, ORG_MAX_MEMBERS: "2000", ORG_VERIFY_BATCH: "200", PROMPT_ACCOUNT_LIST_MAX: "20" });
      expect(environmentOf(SCANNER)).not.toHaveProperty("ORG_READER_ROLE_NAME");
    });

    test("the reader role name in the environment is the one the hub IAM allows", () => {
      expect(ORG_READER_ROLE_NAME).toBe("MultiAccountQuotaAgentOrgReaderRole");
      expect(environmentOf(AGENT).ORG_READER_ROLE_NAME).toBe("MultiAccountQuotaAgentOrgReaderRole");
      const assume = statementsOf("AWS::IAM::ManagedPolicy", "AgentRole").find((statement) => statement.Sid === "AssumeOrgReaderRole")!;
      expect(render(assume.Resource)).toBe("arn:aws:iam::*:role/MultiAccountQuotaAgentOrgReaderRole");
    });
  });

  describe("schedule", () => {
    const rule = () => {
      const match = resourcesOfType("AWS::Events::Rule").find(([id]) => id.includes("OrgSyncSchedule"));
      if (!match) throw new Error("no OrgSync rule");
      return match[1];
    };

    test("runs on OrgSyncSchedule with the sync_all payload and is enabled only while organizations are listed", () => {
      expect(rule().Properties.ScheduleExpression).toEqual({ Ref: "OrgSyncSchedule" });
      const state = rule().Properties.State["Fn::If"];
      expect(state[0]).toBe(conditionIdOf("HasAllowedOrganizations"));
      expect(state.slice(1)).toEqual(["ENABLED", "DISABLED"]);
      expect(render(rule().Properties.State, { AllowedOrganizationIds: "" })).toBe("DISABLED");
      expect(render(rule().Properties.State, { AllowedOrganizationIds: ORG_ID })).toBe("ENABLED");
      const [target] = rule().Properties.Targets;
      expect(JSON.parse(target.Input)).toEqual({ source: "multi-account-quota-agent.schedule", action: "sync_all" });
      const [id] = functionByHandler(ORG_SYNC);
      expect(target.Arn).toEqual({ "Fn::GetAtt": [id, "Arn"] });
      expect(json.Parameters).toHaveProperty("OrgSyncSchedule");
    });

    test("the fleet scan rule is unchanged: it keeps its own parameter and has no custom payload", () => {
      const scan = resourcesOfType("AWS::Events::Rule").find(([id]) => id.includes("ScanSchedule"))!;
      expect(scan[1].Properties.ScheduleExpression).toEqual({ Ref: "FleetScanSchedule" });
      expect(scan[1].Properties.Targets[0].Input).toBeUndefined();
    });

    test("the lambda permission lets EventBridge invoke OrgSync", () => {
      const [id] = functionByHandler(ORG_SYNC);
      const permissions = resourcesOfType("AWS::Lambda::Permission").filter(([, permission]) => JSON.stringify(permission.Properties.FunctionName).includes(id));
      expect(permissions).toHaveLength(1);
      expect(permissions[0][1].Properties).toMatchObject({ Action: "lambda:InvokeFunction", Principal: "events.amazonaws.com" });
    });
  });

  describe("alarms", () => {
    const alarm = (fragment: string) => {
      const match = resourcesOfType("AWS::CloudWatch::Alarm").find(([id]) => id.includes(fragment));
      if (!match) throw new Error(`no alarm ${fragment}`);
      return match[1];
    };

    test("OrgSyncErrorAlarm: function Errors, Sum, at least 1 in one hour, only while organizations are listed", () => {
      const [id] = functionByHandler(ORG_SYNC);
      const found = alarm("OrgSyncErrorAlarm");
      expect(found.Condition).toBe(conditionIdOf("HasAllowedOrganizations"));
      expect(found.Properties).toMatchObject({
        Namespace: "AWS/Lambda",
        MetricName: "Errors",
        Statistic: "Sum",
        Period: 3600,
        Threshold: 1,
        EvaluationPeriods: 1,
        ComparisonOperator: "GreaterThanOrEqualToThreshold",
        TreatMissingData: "notBreaching",
        Dimensions: [{ Name: "FunctionName", Value: { Ref: id } }],
      });
    });

    test("OrgSyncFailedAlarm: OrgSyncFailed in QuotaMonitor/Agent, Sum, at least 1 in six hours, not breaching, conditional", () => {
      const found = alarm("OrgSyncFailedAlarm");
      expect(found.Condition).toBe(conditionIdOf("HasAllowedOrganizations"));
      expect(found.Properties).toMatchObject({
        Namespace: "QuotaMonitor/Agent",
        MetricName: "OrgSyncFailed",
        Statistic: "Sum",
        Period: 21600,
        Threshold: 1,
        EvaluationPeriods: 1,
        ComparisonOperator: "GreaterThanOrEqualToThreshold",
        TreatMissingData: "notBreaching",
      });
      // One series for the whole account: the code must emit OrgSyncFailed without a dimension (see the report).
      expect(found.Properties.Dimensions).toBeUndefined();
    });

    test("both are watched by the alert topic like every other alarm, and are the only conditional ones", () => {
      ["OrgSyncErrorAlarm", "OrgSyncFailedAlarm"].forEach((fragment) => {
        const found = alarm(fragment);
        expect(found.Properties.AlarmActions).toHaveLength(1);
        expect(found.Properties.OKActions).toHaveLength(1);
        expect(found.Properties.InsufficientDataActions).toHaveLength(1);
      });
      const conditional = resourcesOfType("AWS::CloudWatch::Alarm").filter(([, found]) => (found as unknown as { Condition?: string }).Condition).map(([id]) => id);
      expect(conditional.sort()).toEqual(expect.arrayContaining([expect.stringContaining("OrgSyncErrorAlarm"), expect.stringContaining("OrgSyncFailedAlarm")]));
      expect(conditional).toHaveLength(2);
    });
  });

  describe("organization IAM", () => {
    const policies = () => resourcesOfType("AWS::IAM::ManagedPolicy").filter(([, policy]) => JSON.stringify(policy.Properties.PolicyDocument).includes("OrganizationsReadInHubAccount"));

    test("one managed policy, conditional on HasAllowedOrganizations, attached to the agent and scanner roles", () => {
      expect(policies()).toHaveLength(1);
      const [, policy] = policies()[0];
      expect((policy as unknown as { Condition: string }).Condition).toBe(conditionIdOf("HasAllowedOrganizations"));
      const roles = (policy.Properties.Roles as Array<{ Ref: string }>).map((role) => role.Ref);
      expect(roles).toHaveLength(2);
      expect(roles.some((role) => role.includes("AgentRole"))).toBe(true);
      expect(roles.some((role) => role.includes("ScannerRole"))).toBe(true);
    });

    test("AssumeOrgReaderRole assumes the one fixed reader role name in any account; OrganizationsReadInHubAccount is read only", () => {
      const statements = policies()[0][1].Properties.PolicyDocument.Statement as Statement[];
      expect(statements.map((statement) => statement.Sid)).toEqual(["AssumeOrgReaderRole", "OrganizationsReadInHubAccount"]);
      const [assume, read] = statements;
      expect(actionsOf(assume)).toEqual(["sts:AssumeRole", "sts:TagSession"]);
      expect(render(assume.Resource)).toBe("arn:aws:iam::*:role/MultiAccountQuotaAgentOrgReaderRole");
      expect(actionsOf(read).sort()).toEqual([...ORGANIZATIONS_READ_ACTIONS].sort());
      // Exactly the six operations accounts/org_discovery.py calls; ListChildren, ListParents and DescribeAccount are not granted.
      expect(actionsOf(read).sort()).toEqual(
        [
          "organizations:DescribeOrganization",
          "organizations:DescribeOrganizationalUnit",
          "organizations:ListAccounts",
          "organizations:ListAccountsForParent",
          "organizations:ListOrganizationalUnitsForParent",
          "organizations:ListRoots",
        ]
      );
      actionsOf(read).forEach((action) => expect(action).toMatch(/^organizations:(Describe|List)/));
      expect(read.Resource).toBe("*");
      statements.forEach((statement) => expect(statement.Effect).toBe("Allow"));
    });

    test("the agent alone may start a sync, on the OrgSync function only (the pattern of StartFleetScan)", () => {
      const [id] = functionByHandler(ORG_SYNC);
      const start = statementsOf("AWS::IAM::Policy", "AgentRole").find((statement) => statement.Sid === "StartOrganizationSync")!;
      expect(actionsOf(start)).toEqual(["lambda:InvokeFunction"]);
      expect(start.Resource).toEqual({ "Fn::GetAtt": [id, "Arn"] });
      expect(statementsOf("AWS::IAM::Policy", "ScannerRole").find((statement) => statement.Sid === "StartOrganizationSync")).toBeUndefined();
      expect(statementsOf("AWS::IAM::Policy", "AgentRole").find((statement) => statement.Sid === "StartFleetScan")).toBeDefined();
    });

    test("the state-table statement keeps exactly its six actions on both roles: no Scan, no BatchWriteItem", () => {
      ["AgentRole", "ScannerRole"].forEach((role) => {
        const state = statementsOf("AWS::IAM::Policy", role).find((statement) => statement.Sid === "StateTable")!;
        expect(actionsOf(state).sort()).toEqual(["dynamodb:BatchGetItem", "dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"]);
      });
    });

    test("without organizations nothing grants Organizations access: every such statement lives in the conditional policy", () => {
      const unconditional = [...resourcesOfType("AWS::IAM::Policy"), ...resourcesOfType("AWS::IAM::ManagedPolicy")].filter(
        ([, policy]) => !(policy as unknown as { Condition?: string }).Condition
      );
      unconditional.forEach(([id, policy]) => expect({ id, organizations: JSON.stringify(policy.Properties.PolicyDocument).includes("organizations:") }).toEqual({ id, organizations: false }));
      expect(unconditional.map(([, policy]) => JSON.stringify(policy.Properties.PolicyDocument)).join("")).not.toContain("MultiAccountQuotaAgentOrgReaderRole");
    });
  });

  describe("outputs", () => {
    const outputs = () => json.Outputs as Record<string, { Value: unknown; Description: string }>;

    test("OrgSyncFunctionName names the function", () => {
      const [id] = functionByHandler(ORG_SYNC);
      expect(outputs().OrgSyncFunctionName.Value).toEqual({ Ref: id });
    });

    test("OrgOnboardingTemplate names the onboarding template file", () => {
      expect(outputs().OrgOnboardingTemplate.Value).toBe("spoke/multi-account-quota-agent-org-onboarding.template.yaml");
    });

    test("ExternalIdParameterPrefix is the SSM prefix under which the organization external ids are kept", () => {
      expect(render(outputs().ExternalIdParameterPrefix.Value, { AWS_STACK: "x" })).toMatch(/^\/multi-account-quota-agent\/.+\/accounts\/$/);
      // The prefix is the one the agent reads (ReadStackParameters) and writes (ManageAccountParameters, accounts/*).
      const write = statementsOf("AWS::IAM::Policy", "AgentRole").find((statement) => statement.Sid === "ManageAccountParameters")!;
      expect(JSON.stringify(write.Resource)).toContain("parameter");
      expect(JSON.stringify(write.Resource)).toContain("/accounts/*");
    });
  });
});
