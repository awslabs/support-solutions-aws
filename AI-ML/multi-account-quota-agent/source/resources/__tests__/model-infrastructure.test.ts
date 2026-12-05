// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import * as fs from "fs";
import * as path from "path";
import { DEFAULT_MODEL_ID, DEFAULT_MODEL_INPUT_USD_PER_MILLION, DEFAULT_MODEL_OUTPUT_USD_PER_MILLION } from "../lib/multi-account-quota-agent-parameters";
import { evaluate, Parameters } from "./cfn-eval";
import { synthHub } from "./hub-template";

// Model infrastructure: the four model parameters, the model environment, the Bedrock IAM derived from the two ids,
// the spend alarm, ModelConfigErrorAlarm, the Effective outputs and the widget.

type Statement = { Sid?: string; Effect: string; Action: string | string[]; Resource: unknown; Condition?: unknown };
type TemplateJson = ReturnType<Template["toJSON"]>;

const SONNET = "global.anthropic.claude-sonnet-4-6";
const HAIKU = "eu.anthropic.claude-haiku-4-5-20251001-v1:0";
const OTHER = "amazon.nova-pro-v1:0";
const PRICING = JSON.parse(fs.readFileSync(path.join(__dirname, "../../../scripts/pricing.json"), "utf-8"));

describe("model infrastructure", () => {
  let template: Template;
  let json: TemplateJson;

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
  const AGENT = "lambda_handler.handler";
  const SCANNER = "src.fleet.scanner.handler";
  const ORG_SYNC = "src.accounts.org_sync.handler";
  const environmentOf = (handler: string) => functionByHandler(handler)[1].Properties.Environment.Variables as Record<string, unknown>;
  const statementsOf = (type: "AWS::IAM::Policy" | "AWS::IAM::ManagedPolicy", rolePrefix: string): Statement[] =>
    resourcesOfType(type)
      .filter(([, policy]) => ((policy.Properties.Roles ?? []) as Array<{ Ref: string }>).some((role) => role.Ref.includes(rolePrefix)))
      .flatMap(([, policy]) => policy.Properties.PolicyDocument.Statement as Statement[]);
  const defaults = (): Parameters =>
    Object.fromEntries(Object.entries(json.Parameters as Record<string, { Default?: unknown }>).map(([name, parameter]) => [name, String(parameter.Default ?? "")]));
  /** Renders a fragment for given parameter values; the pseudo parameters of a us-east-1 account stand in for the rest. */
  const render = (node: unknown, overrides: Parameters = {}) =>
    evaluate(node, { ...defaults(), ...overrides }, json.Conditions, {
      unknownRef: (name) => ({ "AWS::Partition": "aws", "AWS::Region": "us-east-1", "AWS::AccountId": "123456789012", "AWS::StackName": "multi-account-quota-agent" })[name] ?? `<${name}>`,
    });

  describe("parameters", () => {
    const parameters = () => json.Parameters as Record<string, Record<string, unknown>>;

    test("ModelId is free text with the literal default, a shape-only pattern and a 128 character cap, and no allowed values", () => {
      expect(parameters().ModelId).toMatchObject({ Type: "String", Default: "global.anthropic.claude-sonnet-4-6", MaxLength: 128 });
      expect(parameters().ModelId.AllowedValues).toBeUndefined();
      expect(parameters().ModelId.AllowedPattern).toBe("^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$");
      expect(DEFAULT_MODEL_ID).toBe(parameters().ModelId.Default);
    });

    test("ProactiveModelId defaults to empty and its pattern is the ModelId pattern or empty", () => {
      expect(parameters().ProactiveModelId).toMatchObject({ Type: "String", Default: "", MaxLength: 128 });
      expect(parameters().ProactiveModelId.AllowedValues).toBeUndefined();
      expect(parameters().ProactiveModelId.AllowedPattern).toBe("^$|" + parameters().ModelId.AllowedPattern);
    });

    test("neither pattern admits a slash or an ARN: ids only", () => {
      const model = new RegExp(parameters().ModelId.AllowedPattern as string);
      const proactive = new RegExp(parameters().ProactiveModelId.AllowedPattern as string);
      expect(parameters().ModelId.AllowedPattern as string).not.toContain("/");
      expect(parameters().ProactiveModelId.AllowedPattern as string).not.toContain("/");
      const ids = [
        "global.anthropic.claude-sonnet-4-6",
        "us.anthropic.claude-haiku-4-5-20251001-v1:0",
        "anthropic.claude-sonnet-4-6",
        "amazon.nova-pro-v1:0",
        "openai.gpt-oss-120b-1:0",
        "a".repeat(128),
      ];
      ids.forEach((id) => {
        expect(model.test(id)).toBe(true);
        expect(proactive.test(id)).toBe(true);
      });
      const refused = [
        "",
        " global.anthropic.claude-sonnet-4-6",
        "global anthropic",
        "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4-6",
        "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-6",
        "us.anthropic.claude-*",
        "-leading-dash",
        "a".repeat(129),
      ];
      refused.forEach((id) => {
        if (id !== "") expect({ id, ok: model.test(id) }).toEqual({ id, ok: false });
        if (id !== "") expect({ id, ok: proactive.test(id) }).toEqual({ id, ok: false });
      });
      // The empty string: refused for ModelId (a model is required), accepted for ProactiveModelId (empty means ModelId).
      expect(model.test("")).toBe(false);
      expect(proactive.test("")).toBe(true);
    });

    test("both price parameters are numbers that default to 0", () => {
      expect(parameters().InputUsdPerMillion).toMatchObject({ Type: "Number", Default: 0, MinValue: 0 });
      expect(parameters().OutputUsdPerMillion).toMatchObject({ Type: "Number", Default: 0, MinValue: 0 });
    });

    test("the scan model has no price parameters of its own, and MetricsModelId is not created", () => {
      const names = Object.keys(parameters());
      expect(names).not.toContain("ProactiveInputUsdPerMillion");
      expect(names).not.toContain("ProactiveOutputUsdPerMillion");
      expect(names).not.toContain("MetricsModelId");
    });

    test("the wording does not claim what the model card does not state", () => {
      const text = JSON.stringify([parameters().ModelId.Description, parameters().ProactiveModelId.Description]);
      expect(text).not.toContain("AWS documents a global profile for the Regions");
      expect(text).toContain("docs/MODELS.md");
      expect(text).toContain("may process requests in any supported commercial Region");
    });
  });

  describe("conditions and the built-in price", () => {
    const condition = (suffix: string) => {
      const match = Object.entries(json.Conditions as Record<string, unknown>).find(([id]) => id.endsWith(suffix) || id.includes(suffix));
      if (!match) throw new Error(`no condition ${suffix}`);
      return match;
    };

    test("ModelIsDefault compares ModelId with the literal that is the parameter default", () => {
      const [, expression] = condition("ModelIsDefault");
      expect(expression).toEqual({ "Fn::Equals": [{ Ref: "ModelId" }, (json.Parameters as Record<string, { Default: string }>).ModelId.Default] });
    });

    test("the price conditions accept 0, 0.0 and 0.00 and combine with ModelIsDefault", () => {
      const [, unset] = condition("InputPriceUnset");
      expect(JSON.stringify(unset)).toBe(JSON.stringify({ "Fn::Or": ["0", "0.0", "0.00"].map((zero) => ({ "Fn::Equals": [{ Ref: "InputUsdPerMillion" }, zero] })) }));
      const [, outputUnset] = condition("OutputPriceUnset");
      expect(JSON.stringify(outputUnset)).toContain('"Ref":"OutputUsdPerMillion"');
      const [inputId] = condition("UseDefaultInputPrice");
      expect((json.Conditions as Record<string, unknown>)[inputId]).toEqual({
        "Fn::And": [{ Condition: expect.stringContaining("ModelIsDefault") }, { Condition: expect.stringContaining("InputPriceUnset") }],
      });
    });

    test("the price parameters tell the customer to enter exactly 0 (a Number parameter cannot carry an AllowedPattern)", () => {
      const parameters = json.Parameters as Record<string, { Type: string; Description: string; AllowedPattern?: unknown }>;
      for (const name of ["InputUsdPerMillion", "OutputUsdPerMillion"]) {
        expect(parameters[name].Description).toContain("Enter 0 to use the built-in list price");
        expect(parameters[name].Description).toContain("Enter exactly 0");
        expect(parameters[name].Description).toContain("0.000");
        expect(parameters[name].Type).toBe("Number");
        expect(parameters[name].AllowedPattern).toBeUndefined();
      }
    });

    // Documents the behaviour for the spellings of zero, so a change shows up here. The default model with an unrecognized spelling
    // keeps that text as its price: pricing.py reads 0.000 as no price, so there is no cost estimate and the spend alarm leaves the model out.
    test.each([
      ["0", "3", "15"],
      ["0.0", "3", "15"],
      ["0.00", "3", "15"],
      ["0.000", "0.000", "0.000"],
      ["00", "00", "00"],
      ["0.0000", "0.0000", "0.0000"],
    ])("the default model with both prices entered as %s gets the prices %s and %s", (spelling, expectedInput, expectedOutput) => {
      const variables = environmentOf(AGENT);
      const overrides = { ModelId: SONNET, InputUsdPerMillion: spelling, OutputUsdPerMillion: spelling };
      expect(render(variables.MODEL_INPUT_USD_PER_MILLION, overrides)).toBe(expectedInput);
      expect(render(variables.MODEL_OUTPUT_USD_PER_MILLION, overrides)).toBe(expectedOutput);
    });

    test("no condition parses a model id: the template uses no string parsing for models", () => {
      const text = JSON.stringify(json.Conditions);
      ["Fn::Split", "Fn::Join", "Fn::Select", "Fn::Sub", "Fn::FindInMap"].forEach((intrinsic) => expect(text).not.toContain(intrinsic));
      expect(json.Mappings).toBeUndefined();
    });

    test("the two built-in price literals equal the default model entry of scripts/pricing.json", () => {
      const entry = PRICING.models[DEFAULT_MODEL_ID];
      expect(entry).toBeDefined();
      expect(Number(DEFAULT_MODEL_INPUT_USD_PER_MILLION)).toBe(entry.input_per_million);
      expect(Number(DEFAULT_MODEL_OUTPUT_USD_PER_MILLION)).toBe(entry.output_per_million);
      // ... and the template carries exactly those literals.
      const input = environmentOf(AGENT).MODEL_INPUT_USD_PER_MILLION as { "Fn::If": [string, string, unknown] };
      const output = environmentOf(AGENT).MODEL_OUTPUT_USD_PER_MILLION as { "Fn::If": [string, string, unknown] };
      expect(input["Fn::If"][1]).toBe(String(entry.input_per_million));
      expect(output["Fn::If"][1]).toBe(String(entry.output_per_million));
    });

    test.each([
      ["the default model with prices left at 0 uses the built-in prices", SONNET, "0", "0", "3", "15"],
      ["the default model with 0.0 and 0.00 also uses them", SONNET, "0.0", "0.00", "3", "15"],
      ["the default model with explicit prices keeps them", SONNET, "3.3", "16.5", "3.3", "16.5"],
      ["another model with prices at 0 stays unpriced, never priced as the default", OTHER, "0", "0", "0", "0"],
      ["another model with explicit prices keeps them", OTHER, "4", "20", "4", "20"],
      ["a regional profile of the default model is another model", "us.anthropic.claude-sonnet-4-6", "0", "0", "0", "0"],
    ])("%s", (_label, modelId, input, output, expectedInput, expectedOutput) => {
      const variables = environmentOf(AGENT);
      const overrides = { ModelId: modelId, InputUsdPerMillion: input, OutputUsdPerMillion: output };
      expect(render(variables.MODEL_INPUT_USD_PER_MILLION, overrides)).toBe(expectedInput);
      expect(render(variables.MODEL_OUTPUT_USD_PER_MILLION, overrides)).toBe(expectedOutput);
    });
  });

  describe("environment", () => {
    test("MODEL_ID is the ModelId parameter on the agent, the scanner and OrgSync, and the SSM setting is gone", () => {
      [AGENT, SCANNER, ORG_SYNC].forEach((handler) => {
        const variables = environmentOf(handler);
        expect(variables.MODEL_ID).toEqual({ Ref: "ModelId" });
        expect(variables).not.toHaveProperty("MODEL_ID_PARAMETER");
      });
    });

    test("PROACTIVE_MODEL_ID is never empty: ProactiveModelId, or ModelId while that is empty", () => {
      [AGENT, SCANNER, ORG_SYNC].forEach((handler) => {
        const value = environmentOf(handler).PROACTIVE_MODEL_ID;
        expect(render(value, { ModelId: SONNET, ProactiveModelId: "" })).toBe(SONNET);
        expect(render(value, { ModelId: SONNET, ProactiveModelId: HAIKU })).toBe(HAIKU);
        expect(render(value, { ModelId: OTHER, ProactiveModelId: "" })).toBe(OTHER);
      });
    });

    test("the prices are set on the agent only (the scan model is not priced)", () => {
      expect(environmentOf(AGENT)).toHaveProperty("MODEL_INPUT_USD_PER_MILLION");
      expect(environmentOf(AGENT)).toHaveProperty("MODEL_OUTPUT_USD_PER_MILLION");
      [SCANNER, ORG_SYNC].forEach((handler) => {
        expect(environmentOf(handler)).not.toHaveProperty("MODEL_INPUT_USD_PER_MILLION");
        expect(environmentOf(handler)).not.toHaveProperty("MODEL_OUTPUT_USD_PER_MILLION");
      });
    });

    test("the stack outputs show both effective model ids", () => {
      const outputs = json.Outputs as Record<string, { Value: unknown }>;
      expect(outputs.EffectiveModelId.Value).toEqual({ Ref: "ModelId" });
      expect(render(outputs.EffectiveProactiveModelId.Value, { ModelId: SONNET, ProactiveModelId: "" })).toBe(SONNET);
      expect(render(outputs.EffectiveProactiveModelId.Value, { ModelId: SONNET, ProactiveModelId: HAIKU })).toBe(HAIKU);
    });

    test("no SSM parameter, no model setting statement and no leftover price family map exists", () => {
      expect(resourcesOfType("AWS::SSM::Parameter")).toHaveLength(0);
      const text = JSON.stringify(json);
      expect(text).not.toContain("ModelIdParameter");
      expect(text).not.toContain("agent/model-id");
      expect(text).not.toContain("ReadModelSetting");
      expect(text).not.toContain("ScanModelIsFamily");
      expect(text).not.toContain("ScanModelIsChatModel");
      expect(fs.existsSync(path.join(__dirname, "../lib/bedrock-prices.ts"))).toBe(false);
    });
  });

  describe("Bedrock IAM", () => {
    const bedrock = (role: string) => statementsOf("AWS::IAM::ManagedPolicy", role).filter((statement) => /^BedrockInvoke/.test(statement.Sid ?? ""));

    test("Bedrock invoke statements are derived from ModelId and ProactiveModelId", () => {
      const cases: Array<[string, string, string]> = [
        [SONNET, "", SONNET],
        [SONNET, HAIKU, HAIKU],
        [OTHER, "", OTHER],
        ["us.anthropic.claude-sonnet-4-6", "eu.anthropic.claude-haiku-4-5-20251001-v1:0", "eu.anthropic.claude-haiku-4-5-20251001-v1:0"],
      ];
      for (const [chat, proactive, scan] of cases) {
        const overrides = { ModelId: chat, ProactiveModelId: proactive };
        const agent = render(bedrock("AgentRole"), overrides) as Statement[];
        expect(agent.map((statement) => statement.Sid).sort()).toEqual(["BedrockInvokeChatModel", "BedrockInvokeChatModelRouted", "BedrockInvokeScanModel", "BedrockInvokeScanModelRouted"]);
        const slot = (statements: Statement[], name: string) => statements.find((statement) => statement.Sid === name)!;

        for (const [sid, id] of [["Chat", chat], ["Scan", scan]] as const) {
          const direct = slot(agent, `BedrockInvoke${sid}Model`);
          expect(direct.Resource).toEqual([`arn:aws:bedrock:us-east-1::foundation-model/${id}`, `arn:aws:bedrock:us-east-1:123456789012:inference-profile/${id}`]);
          expect(direct.Condition).toBeUndefined();
          const routed = slot(agent, `BedrockInvoke${sid}ModelRouted`);
          expect(routed.Resource).toEqual(["arn:aws:bedrock:*::foundation-model/*", "arn:aws:bedrock:::foundation-model/*"]);
          expect(routed.Condition).toEqual({ ArnLike: { "bedrock:InferenceProfileArn": `arn:aws:bedrock:us-east-1:*:inference-profile/${id}` } });
        }

        // The scanner holds the scan model only: nothing about the chat model unless it is the same id.
        const scanner = render(bedrock("ScannerRole"), overrides) as Statement[];
        expect(scanner.map((statement) => statement.Sid).sort()).toEqual(["BedrockInvokeScanModel", "BedrockInvokeScanModelRouted"]);
        if (chat !== scan) expect(JSON.stringify(scanner)).not.toContain(chat);
      }
    });

    test("every statement allows exactly the two invoke actions (Converse is authorized by them) and never denies", () => {
      ["AgentRole", "ScannerRole"].forEach((role) =>
        bedrock(role).forEach((statement) => {
          expect(statement.Effect).toBe("Allow");
          expect(([] as string[]).concat(statement.Action).sort()).toEqual(["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]);
        })
      );
    });

    test("an unrelated model is implicitly denied: no family pattern, no wildcard model and no account-wide profile grant remains", () => {
      const text = JSON.stringify([bedrock("AgentRole"), bedrock("ScannerRole")]);
      expect(text).not.toContain("anthropic.claude-haiku-4-");
      expect(text).not.toContain("anthropic.claude-sonnet-4-");
      expect(text).not.toContain("inference-profile/*");
      // The only wildcard foundation-model resources sit behind the single-profile condition.
      const routed = [...bedrock("AgentRole"), ...bedrock("ScannerRole")].filter((statement) => JSON.stringify(statement.Resource).includes("foundation-model/*"));
      expect(routed.map((statement) => statement.Sid).sort()).toEqual(["BedrockInvokeChatModelRouted", "BedrockInvokeScanModelRouted", "BedrockInvokeScanModelRouted"]);
      routed.forEach((statement) => expect(JSON.stringify(statement.Condition)).toContain("bedrock:InferenceProfileArn"));
    });

    test("the profile condition is ArnLike with a wildcard account field (both documented ARN forms match) and pins the stack Region", () => {
      const routed = bedrock("AgentRole").find((statement) => statement.Sid === "BedrockInvokeChatModelRouted")!;
      const condition = routed.Condition as Record<string, Record<string, unknown>>;
      expect(Object.keys(condition)).toEqual(["ArnLike"]);
      const pattern = render(condition.ArnLike["bedrock:InferenceProfileArn"], { ModelId: SONNET }) as string;
      expect(pattern).toBe("arn:aws:bedrock:us-east-1:*:inference-profile/global.anthropic.claude-sonnet-4-6");
      const matches = (arn: string) => new RegExp("^" + pattern.replace(/[.]/g, "\\.").replace(/\*/g, ".*") + "$").test(arn);
      expect(matches("arn:aws:bedrock:us-east-1:123456789012:inference-profile/global.anthropic.claude-sonnet-4-6")).toBe(true);
      expect(matches("arn:aws:bedrock:us-east-1::inference-profile/global.anthropic.claude-sonnet-4-6")).toBe(true);
      expect(matches("arn:aws:bedrock:eu-west-1:123456789012:inference-profile/global.anthropic.claude-sonnet-4-6")).toBe(false);
      expect(matches("arn:aws:bedrock:us-east-1:123456789012:inference-profile/global.anthropic.claude-opus-4-6")).toBe(false);
    });

    test("the model grants are managed policies, so the inline policy of the role is not consumed, and each stays small", () => {
      resourcesOfType("AWS::IAM::ManagedPolicy").forEach(([id, policy]) => {
        const size = JSON.stringify(policy.Properties.PolicyDocument).length;
        expect({ id, ok: size < 5000 }).toEqual({ id, ok: true });
      });
      expect(resourcesOfType("AWS::IAM::ManagedPolicy").filter(([id]) => /BedrockInvoke/.test(id))).toHaveLength(3);
    });

    test("the guardrail statements are unchanged", () => {
      const agent = statementsOf("AWS::IAM::Policy", "AgentRole").find((statement) => statement.Sid === "BedrockGuardrail")!;
      expect(([] as string[]).concat(agent.Action).sort()).toEqual(["bedrock:ApplyGuardrail", "bedrock:GetGuardrail"]);
      const scanner = statementsOf("AWS::IAM::Policy", "ScannerRole").find((statement) => statement.Sid === "BedrockGuardrail")!;
      expect(([] as string[]).concat(scanner.Action)).toEqual(["bedrock:ApplyGuardrail"]);
      // both name the one guardrail of the stack (arn ... :guardrail/<id>), never a wildcard
      for (const statement of [agent, scanner]) {
        expect(statement.Effect).toBe("Allow");
        expect(statement.Resource).not.toBe("*");
        expect(JSON.stringify(statement.Resource)).toContain(":guardrail/");
        expect(JSON.stringify(statement.Resource)).toContain("GuardrailId");
        expect(statement.Condition).toBeUndefined();
      }
    });
  });

  describe("policy size guards", () => {
    const inlineSize = (role: string, expandAllowList = false): number => {
      const statements = statementsOf("AWS::IAM::Policy", role).map((statement) => {
        if (!expandAllowList || statement.Sid !== "AssumeSpokeRoles") return statement;
        const ids = Array.from({ length: 25 }, (_, index) => String(100000000000 + index));
        return { ...statement, Resource: ids.map((id) => `arn:*:iam::${id}:role/MultiAccountQuotaAgentSpokeRole`) };
      });
      return JSON.stringify(statements).length;
    };

    test.each(["AgentRole", "ScannerRole"])("the inline policy of %s stays below 7,000 characters and below 8,500 with 25 account ids expanded", (role) => {
      expect(inlineSize(role)).toBeLessThan(7000);
      expect(inlineSize(role, true)).toBeLessThan(8500);
    });
  });

  describe("spend alarm", () => {
    const spend = () => {
      const [, alarm] = resourcesOfType("AWS::CloudWatch::Alarm").find(([id]) => id.includes("BedrockHourlySpendAlarm"))!;
      const metrics = alarm.Properties.Metrics as Array<{ Id: string; Expression?: unknown; MetricStat?: { Metric: { MetricName: string; Namespace: string; Dimensions: unknown[] }; Stat: string; Period: number } }>;
      return { alarm, metrics, expression: metrics.find((metric) => metric.Expression)!.Expression };
    };
    const expressionFor = (overrides: Parameters) => render(spend().expression, overrides) as string;
    /** Evaluates the rendered math for token counts (FILL(x, 0) is the series value, or 0 without data). */
    const dollars = (expression: string, tokens: Record<string, number>) =>
      Function(`"use strict"; return (${expression.replace(/FILL\((\w+), 0\)/g, (_match, name: string) => String(tokens[name] ?? 0))});`)() as number;

    test("reads four AWS/Bedrock token counters of ModelId, Sum over one hour, and has no family map or scan model term", () => {
      const stats = spend().metrics.filter((metric) => metric.MetricStat);
      expect(stats.map((metric) => metric.Id)).toEqual(["in0", "out0", "cr0", "cw0"]);
      expect(stats.map((metric) => metric.MetricStat!.Metric.MetricName)).toEqual(["InputTokenCount", "OutputTokenCount", "CacheReadInputTokenCount", "CacheWriteInputTokenCount"]);
      stats.forEach((metric) => {
        expect(metric.MetricStat).toMatchObject({ Stat: "Sum", Period: 3600 });
        expect(metric.MetricStat!.Metric.Namespace).toBe("AWS/Bedrock");
        expect(metric.MetricStat!.Metric.Dimensions).toEqual([{ Name: "ModelId", Value: { Ref: "ModelId" } }]);
      });
      const text = JSON.stringify(spend().alarm);
      expect(text).not.toContain("ProactiveModelId");
      expect(text).not.toContain("claude-haiku");
      expect(text).not.toContain("1000000 + FILL(in1");
    });

    test("the default model with prices 0 is priced at the built-in 3 and 15", () => {
      expect(expressionFor({ ModelId: SONNET, InputUsdPerMillion: "0", OutputUsdPerMillion: "0" })).toBe(
        "FILL(in0, 0) * 3 / 1000000 + FILL(out0, 0) * 15 / 1000000 + FILL(cr0, 0) * 3 * 0.1 / 1000000 + FILL(cw0, 0) * 3 * 1.25 / 1000000"
      );
    });

    test("another model with prices 0 contributes nothing: the term is excluded and the alarm cannot fire", () => {
      const expression = expressionFor({ ModelId: OTHER, InputUsdPerMillion: "0", OutputUsdPerMillion: "0" });
      expect(expression).toBe("FILL(in0, 0) * 0 / 1000000 + FILL(out0, 0) * 0 / 1000000 + FILL(cr0, 0) * 0 * 0.1 / 1000000 + FILL(cw0, 0) * 0 * 1.25 / 1000000");
      expect(dollars(expression, { in0: 9e9, out0: 9e9, cr0: 9e9, cw0: 9e9 })).toBe(0);
    });

    test("another model with explicit prices is priced with them (4 metrics each)", () => {
      const expression = expressionFor({ ModelId: OTHER, InputUsdPerMillion: "4", OutputUsdPerMillion: "20" });
      expect(expression).toBe("FILL(in0, 0) * 4 / 1000000 + FILL(out0, 0) * 20 / 1000000 + FILL(cr0, 0) * 4 * 0.1 / 1000000 + FILL(cw0, 0) * 4 * 1.25 / 1000000");
      expect(spend().metrics.filter((metric) => metric.MetricStat)).toHaveLength(4);
    });

    test("cache reads cost 0.1 and cache writes 1.25 times the input price", () => {
      const expression = expressionFor({ ModelId: SONNET, InputUsdPerMillion: "0", OutputUsdPerMillion: "0" });
      expect(dollars(expression, { in0: 1e6 })).toBeCloseTo(3, 9);
      expect(dollars(expression, { out0: 1e6 })).toBeCloseTo(15, 9);
      expect(dollars(expression, { cr0: 1e6 })).toBeCloseTo(0.3, 9);
      expect(dollars(expression, { cw0: 1e6 })).toBeCloseTo(3.75, 9);
      // A demo answer with cache reads and writes (3,559 input, 12,206 cache read, 1,017 cache write, 510 output tokens).
      expect(dollars(expression, { in0: 3559, cr0: 12206, cw0: 1017, out0: 510 })).toBeCloseTo(0.0258, 4);
    });

    test("the price tokens of the alarm and of MODEL_INPUT_USD_PER_MILLION are the same condition", () => {
      const input = environmentOf(AGENT).MODEL_INPUT_USD_PER_MILLION as { "Fn::If": [string, ...unknown[]] };
      expect(JSON.stringify(spend().expression)).toContain(`"${input["Fn::If"][0]}"`);
    });

    test("the threshold, comparison and missing-data handling are unchanged and the description states the rules", () => {
      const { alarm } = spend();
      expect(alarm.Properties).toMatchObject({
        Threshold: { Ref: "BedrockHourlyUsdThreshold" },
        ComparisonOperator: "GreaterThanThreshold",
        EvaluationPeriods: 1,
        TreatMissingData: "notBreaching",
      });
      expect(alarm.Properties.AlarmDescription).toContain("A model whose prices are 0 is not counted, except the default model");
      expect(alarm.Properties.AlarmDescription).toContain("The scan model is counted only when it is the same as ModelId");
      expect((json.Parameters as Record<string, { Default: number }>).BedrockHourlyUsdThreshold.Default).toBe(10);
    });
  });

  describe("ModelConfigErrorAlarm", () => {
    test("alarms on one or more ModelConfigError in five minutes and notifies the alert topic", () => {
      const [, alarm] = resourcesOfType("AWS::CloudWatch::Alarm").find(([id]) => id.includes("ModelConfigErrorAlarm"))!;
      expect(alarm.Properties).toMatchObject({
        Namespace: "QuotaMonitor/Agent",
        MetricName: "ModelConfigError",
        Statistic: "Sum",
        Period: 300,
        Threshold: 1,
        EvaluationPeriods: 1,
        ComparisonOperator: "GreaterThanOrEqualToThreshold",
        TreatMissingData: "notBreaching",
        AlarmDescription: "Bedrock refused or rejected the configured model: see the reason in the audit trail (docs/MODELS.md, Troubleshooting)",
      });
      expect(alarm.Properties.AlarmActions).toHaveLength(1);
      expect(alarm.Properties.OKActions).toHaveLength(1);
      expect(alarm.Properties.InsufficientDataActions).toHaveLength(1);
      expect(alarm.Properties.Dimensions).toBeUndefined();
    });
  });

  describe("dashboard", () => {
    test("widget 1 graphs ModelConfigError and ModelFeatureDegraded, and the dashboard stays small", () => {
      const [, dashboard] = resourcesOfType("AWS::CloudWatch::Dashboard")[0];
      const body = JSON.stringify(dashboard.Properties.DashboardBody);
      expect(body).toContain("ModelConfigError");
      expect(body).toContain("ModelFeatureDegraded");
      expect((body.match(/\[\\"(AWS|QuotaMonitor)\//g) ?? []).length).toBeLessThan(50);
    });
  });

  describe("functions", () => {
    test("the agent, the scanner and OrgSync run with 1,024 MB", () => {
      [AGENT, SCANNER, ORG_SYNC].forEach((handler) => expect(functionByHandler(handler)[1].Properties.MemorySize).toBe(1024));
    });

    test("the scanner has zero retries and a one-hour maximum event age for asynchronous invocations", () => {
      const [scannerId] = functionByHandler(SCANNER);
      const configs = resourcesOfType("AWS::Lambda::EventInvokeConfig").filter(([, config]) => JSON.stringify(config.Properties.FunctionName) === JSON.stringify({ Ref: scannerId }));
      expect(configs).toHaveLength(1);
      expect(configs[0][1].Properties).toMatchObject({ MaximumRetryAttempts: 0, MaximumEventAgeInSeconds: 3600, Qualifier: "$LATEST" });
    });

    test("the scanner keeps its dead-letter queue next to the invoke configuration", () => {
      expect(functionByHandler(SCANNER)[1].Properties.DeadLetterConfig.TargetArn).toBeDefined();
    });
  });
});
