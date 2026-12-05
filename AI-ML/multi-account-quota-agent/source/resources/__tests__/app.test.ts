// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Aspects } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks } from "cdk-nag";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { DEFAULT_STACK_NAME, addMultiAccountQuotaAgentStacks, resolveStackName } from "../lib/multi-account-quota-agent.stack";
import { defaultParameters, evaluate } from "./cfn-eval";

const EXTERNAL_ID = "0123456789abcdef0123456789abcdef";

describe("addMultiAccountQuotaAgentStacks", () => {
  let savedBundleDir: string | undefined;
  let savedFrontendDir: string | undefined;

  beforeAll(() => {
    savedBundleDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    savedFrontendDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR;
    const bundle = fs.mkdtempSync(path.join(os.tmpdir(), "qs-app-bundle-"));
    fs.writeFileSync(path.join(bundle, "lambda_handler.py"), "def handler(event, context):\n    return {}\n");
    const frontend = fs.mkdtempSync(path.join(os.tmpdir(), "qs-app-frontend-"));
    fs.writeFileSync(path.join(frontend, "index.html"), "<html></html>");
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = bundle;
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR = frontend;
  });

  afterAll(() => {
    if (savedBundleDir === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = savedBundleDir;
    if (savedFrontendDir === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR = savedFrontendDir;
  });

  const appWith = (context: Record<string, unknown>) => new App({ context });

  describe("stack name", () => {
    test("defaults to multi-account-quota-agent", () => {
      expect(DEFAULT_STACK_NAME).toBe("multi-account-quota-agent");
      expect(resolveStackName(appWith({}))).toBe("multi-account-quota-agent");
    });

    test("comes from the stackName context", () => {
      expect(resolveStackName(appWith({ stackName: "multi-account-quota-agent-demo" }))).toBe("multi-account-quota-agent-demo");
    });

    test.each(["Quota", "1quota", "q", "multi_account_quota_agent", "multi account quota agent", `a${"b".repeat(31)}`, ""])("rejects %j", (name) => {
      expect(() => resolveStackName(appWith({ stackName: name }))).toThrow(/must be 2-31 characters/);
    });

    test.each(["my-aws-quota", "amazonquota", "cognito-qs"])("rejects %j because Cognito refuses it in a domain prefix", (name) => {
      expect(() => resolveStackName(appWith({ stackName: name }))).toThrow(/must not contain/);
    });

    test("deploys one stack with that name", () => {
      const app = appWith({ stackName: "qs-two" });
      addMultiAccountQuotaAgentStacks(app);
      const stacks = app.synth().stacks;
      expect(stacks.map((stack) => stack.stackName)).toEqual(["qs-two"]);
    });
  });

  describe("tags", () => {
    test("tags every taggable resource with Project=MultiAccountQuotaAgent and auto-delete=never", () => {
      const app = appWith({});
      addMultiAccountQuotaAgentStacks(app);
      const template = Template.fromJSON(app.synth().getStackByName("multi-account-quota-agent").template);
      template.hasResourceProperties("AWS::DynamoDB::Table", {
        Tags: Match.arrayWith([
          { Key: "auto-delete", Value: "never" },
          { Key: "Project", Value: "MultiAccountQuotaAgent" },
        ]),
      });
      template.hasResourceProperties("AWS::Lambda::Function", { Tags: Match.arrayWith([{ Key: "Project", Value: "MultiAccountQuotaAgent" }]) });
    });

    // The auto-delete provider of the CDK declares its role and function without a tag manager.
    test("every Lambda function and IAM role, including the custom resource provider ones, carries both tags", () => {
      const app = appWith({});
      addMultiAccountQuotaAgentStacks(app);
      const template = Template.fromJSON(app.synth().getStackByName("multi-account-quota-agent").template);
      const resources = [...Object.entries(template.findResources("AWS::Lambda::Function")), ...Object.entries(template.findResources("AWS::IAM::Role"))];
      expect(resources.length).toBeGreaterThanOrEqual(9);
      for (const [id, resource] of resources) {
        const tags = Object.fromEntries((resource.Properties.Tags as Array<{ Key: string; Value: string }> | undefined ?? []).map((tag) => [tag.Key, tag.Value]));
        expect({ id, tags }).toEqual({ id, tags: expect.objectContaining({ Project: "MultiAccountQuotaAgent", "auto-delete": "never" }) });
      }
      expect(Object.keys(template.findResources("AWS::Lambda::Function")).some((id) => id.startsWith("CustomS3AutoDeleteObjects"))).toBe(true);
    });

    // The budget L1 takes its tags as a property; the dashboard resource type has no tag property at all.
    test("the budget carries both tags; the dashboard cannot, and docs/OPERATIONS.md says so", () => {
      const app = appWith({});
      addMultiAccountQuotaAgentStacks(app);
      const template = Template.fromJSON(app.synth().getStackByName("multi-account-quota-agent").template);
      template.hasResourceProperties("AWS::Budgets::Budget", {
        ResourceTags: [
          { Key: "Project", Value: "MultiAccountQuotaAgent" },
          { Key: "auto-delete", Value: "never" },
        ],
      });
      const [dashboard] = Object.values(template.findResources("AWS::CloudWatch::Dashboard"));
      expect(Object.keys(dashboard.Properties).sort()).toEqual(["DashboardBody", "DashboardName"]);
      const operations = fs.readFileSync(path.join(__dirname, "../../../docs/OPERATIONS.md"), "utf-8");
      expect(operations).toMatch(/CloudWatch dashboard[^\n]*(no tags|cannot carry|does not support tags)/i);
    });
  });

  describe("spoke demo", () => {
    test("is not deployed unless deploySpokeDemo is true", () => {
      const app = appWith({});
      addMultiAccountQuotaAgentStacks(app);
      expect(app.synth().stacks).toHaveLength(1);
    });

    test("requires the external id the account will be registered with", () => {
      expect(() => addMultiAccountQuotaAgentStacks(appWith({ deploySpokeDemo: "true" }))).toThrow(/spokeExternalId/);
    });

    test.each([
      ["too short", "short"],
      ["with a space", "has space in it 123456"],
      ["longer than 1224 characters", "x".repeat(1225)],
    ])("refuses an external id the spoke template would reject (%s)", (_label, value) => {
      expect(() => addMultiAccountQuotaAgentStacks(appWith({ deploySpokeDemo: "true", spokeExternalId: value }))).toThrow(/16 to 1224/);
    });

    test("deploys the spoke template as <stack>-spoke-demo, trusting the hub roles with the given external id", () => {
      const app = appWith({ stackName: "qs-proof", deploySpokeDemo: "true", spokeExternalId: EXTERNAL_ID });
      addMultiAccountQuotaAgentStacks(app);
      const assembly = app.synth();
      expect(assembly.stacks.map((stack) => stack.stackName).sort()).toEqual(["qs-proof", "qs-proof-spoke-demo"]);

      const demo = assembly.getStackByName("qs-proof-spoke-demo");
      expect(demo.dependencies.map((dependency) => dependency.id)).toContain("qs-proof");
      const template = Template.fromJSON(demo.template);
      const role = Object.values(template.findResources("AWS::IAM::Role"))[0];
      // Each trust statement is switched by TrustMode: ["TrustByPrincipalArn", fleet shape, default shape]. The default shape is
      // today's statement; the next test pins what the whole role resolves to when every parameter has its default value.
      const [assumeSwitch, taggingSwitch] = role.Properties.AssumeRolePolicyDocument.Statement;
      expect(assumeSwitch["Fn::If"][0]).toBe("TrustByPrincipalArn");
      expect(taggingSwitch["Fn::If"][0]).toBe("TrustByPrincipalArn");
      const trust = assumeSwitch["Fn::If"][2];
      const tagging = taggingSwitch["Fn::If"][2];
      expect(role.Properties.RoleName).toBe("MultiAccountQuotaAgentSpokeRole");
      expect(trust.Action).toBe("sts:AssumeRole");
      // sts:ExternalId is only evaluated for AssumeRole: behind that condition, session tags would be denied.
      expect(tagging.Action).toBe("sts:TagSession");
      expect(tagging.Condition.StringEquals["sts:ExternalId"]).toBeUndefined();
      expect(tagging.Condition["ForAllValues:StringEquals"]["aws:TagKeys"]).toEqual(["qs-actor", "qs-correlation"]);
      expect(tagging.Principal).toEqual(trust.Principal);
      // The id is the default of the NoEcho parameter, so a later stack update can replace it.
      expect(trust.Condition.StringEquals["sts:ExternalId"]).toEqual({ Ref: "ExternalId" });
      expect(demo.template.Parameters.ExternalId).toMatchObject({ Default: EXTERNAL_ID, NoEcho: true, MinLength: 16 });
      const [condition, withScanner] = trust.Principal.AWS["Fn::If"];
      expect(demo.template.Conditions[condition]).toBeDefined();
      expect(withScanner.map((principal: Record<string, string>) => principal["Fn::ImportValue"])).toEqual([
        expect.stringContaining("AgentRole"),
        expect.stringContaining("ScannerRole"),
      ]);
    });

    test("the demo template is deployable: no cross-stack import in a condition", () => {
      const app = appWith({ deploySpokeDemo: "true", spokeExternalId: EXTERNAL_ID });
      addMultiAccountQuotaAgentStacks(app);
      const template = app.synth().getStackByName("multi-account-quota-agent-spoke-demo").template;
      expect(JSON.stringify(template.Conditions)).not.toContain("Fn::ImportValue");
      expect(template.Metadata["cfn-lint"]).toEqual({ config: { ignore_checks: ["W4001", "W8003"] } });
    });

    test("both stacks pass the cdk-nag AWS Solutions checks that bin/app.ts applies", () => {
      const app = appWith({ stackName: "qs-nag", deploySpokeDemo: "true", spokeExternalId: EXTERNAL_ID });
      Aspects.of(app).add(new AwsSolutionsChecks());
      addMultiAccountQuotaAgentStacks(app);
      const assembly = app.synth();
      const errors = ["qs-nag", "qs-nag-spoke-demo"].flatMap((name) =>
        assembly
          .getStackByName(name)
          .messages.filter((message) => message.level === "error")
          .map((message) => `${name}: ${message.id} ${String(message.entry.data).slice(0, 120)}`)
      );
      expect(errors).toEqual([]);
    });

    // The new spoke parameters (TrustMode, EnableLogsInsights, EnableCloudTrailLookup) default to today's behaviour, so
    // the demo stack and every existing deployment keep the trust and policy documents they have. The fixture is the role of the base
    // commit resolved with the default parameter values (the cross-stack imports of the demo are shown as markers).
    test("the synthesized spoke-demo role policy is unchanged: trust and permission documents equal the fixture after resolving the defaults", () => {
      const app = appWith({ deploySpokeDemo: "true", spokeExternalId: EXTERNAL_ID });
      addMultiAccountQuotaAgentStacks(app);
      const template = app.synth().getStackByName("multi-account-quota-agent-spoke-demo").template;
      const [role] = Object.values(template.Resources as Record<string, { Type: string; Properties: Record<string, unknown> }>).filter((resource) => resource.Type === "AWS::IAM::Role");
      const resolved = evaluate(
        { trust: role.Properties.AssumeRolePolicyDocument, policies: role.Properties.Policies },
        defaultParameters(template),
        template.Conditions ?? {},
        { unknownRef: (name) => (name === "AWS::Partition" ? "aws" : name === "AWS::AccountId" ? "123456789012" : `<${name}>`) }
      );
      // The property that matters: with the parameters at their defaults, the resolved policies equal today's. The three
      // switches that make the template configurable must default to today's behaviour.
      expect(template.Parameters.TrustMode).toMatchObject({ Default: "RoleArn", AllowedValues: ["RoleArn", "PrincipalArnCondition"] });
      expect(template.Parameters.EnableLogsInsights.Default).toBe("true");
      expect(template.Parameters.EnableCloudTrailLookup.Default).toBe("true");
      const text = JSON.stringify(resolved, null, 1)
        .replace(/<import [^>]*AgentRole[^>]*>/g, "<hub agent role>")
        .replace(/<import [^>]*ScannerRole[^>]*>/g, "<hub scanner role>");
      const fixture = fs.readFileSync(path.join(__dirname, "fixtures/spoke-demo-role-policy.json"), "utf-8").trimEnd();
      expect(text).toBe(fixture);
    });

    test("the demo role keeps the template's read-only default: increase requests stay off", () => {
      const app = appWith({ deploySpokeDemo: "true", spokeExternalId: EXTERNAL_ID });
      addMultiAccountQuotaAgentStacks(app);
      const template = app.synth().getStackByName("multi-account-quota-agent-spoke-demo").template;
      expect(template.Parameters.AllowIncreaseRequests.Default).toBe("false");
      expect(template.Conditions.IncreaseAllowed).toEqual({ "Fn::Equals": [{ Ref: "AllowIncreaseRequests" }, "true"] });
    });
  });
});
