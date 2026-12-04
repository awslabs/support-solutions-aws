// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import { evaluate, Parameters } from "./cfn-eval";
import { synthHub } from "./hub-template";

// A Lambda environment is limited to 4,096 bytes (names plus values). The guarantee is an ENVELOPE, not "every
// parameter at its maximum at once": outside it CloudFormation rejects the update and rolls back.

/** 31 characters: the longest stack name accepted, so the physical names are the longest. */
const LONGEST_STACK_NAME = "qs-" + "e".repeat(28);
const LIMIT_BYTES = 4096;
const ASSERTED_BYTES = 3800;
const ARN_TOKEN_BYTES = 100;
const OTHER_TOKEN_BYTES = 64;

const orgIds = (count: number) => Array.from({ length: count }, (_, index) => `o-${String(index).padStart(2, "0")}${"a".repeat(30)}`).join(",");
const accountIds = (count: number) => Array.from({ length: count }, (_, index) => String(100000000000 + index)).join(",");

/** The parameter values of the documented envelope (docs/OPERATIONS.md). Every parameter not named keeps its default. */
const ENVELOPE: Parameters = {
  ModelId: "m".repeat(128),
  ProactiveModelId: "p".repeat(128),
  AllowedOrganizationIds: orgIds(10),
  AllowedSpokeAccountIds: accountIds(25),
  SpokeTemplateUrl: "https://" + "u".repeat(111),
  Plugins: JSON.stringify([{ id: "x".repeat(580) }]).slice(0, 600).padEnd(600, " "),
};

describe("Lambda environment envelope", () => {
  let template: Template;
  let json: ReturnType<Template["toJSON"]>;

  beforeAll(() => {
    template = synthHub(LONGEST_STACK_NAME);
    json = template.toJSON();
  });

  const values = (overrides: Parameters): Parameters => ({
    ...Object.fromEntries(Object.entries(json.Parameters as Record<string, { Default?: unknown }>).map(([name, parameter]) => [name, String(parameter.Default ?? "")])),
    ...overrides,
  });

  /** Renders every variable of a function: parameters at the given values, tokens at 100 bytes for ARNs and 64 for every other token. */
  const environmentBytes = (handler: string, parameters: Parameters) => {
    const match = Object.values(template.findResources("AWS::Lambda::Function")).find((resource) => resource.Properties.Handler === handler);
    if (!match) throw new Error(`no function with handler ${handler}`);
    const variables = match.Properties.Environment.Variables as Record<string, unknown>;
    const rendered = Object.entries(variables).map(([name, value]) => {
      const text = String(
        evaluate(value, parameters, json.Conditions, {
          unknownRef: (ref) => (ref === "AWS::StackName" ? LONGEST_STACK_NAME : "t".repeat(OTHER_TOKEN_BYTES)),
          getAtt: (_id, attribute) => "t".repeat(/Arn$/.test(attribute) ? ARN_TOKEN_BYTES : OTHER_TOKEN_BYTES),
        })
      );
      return { name, bytes: Buffer.byteLength(name) + Buffer.byteLength(text) };
    });
    return { count: rendered.length, total: rendered.reduce((sum, entry) => sum + entry.bytes, 0), largest: [...rendered].sort((a, b) => b.bytes - a.bytes).slice(0, 5) };
  };

  test("the envelope values fit every pattern and length of the parameters (the test fills real, accepted values)", () => {
    const parameters = json.Parameters as Record<string, { AllowedPattern?: string; MaxLength?: number }>;
    for (const [name, value] of Object.entries(ENVELOPE)) {
      const { AllowedPattern: pattern, MaxLength: maxLength } = parameters[name];
      if (pattern) expect({ name, ok: new RegExp(pattern).test(value) }).toEqual({ name, ok: true });
      if (maxLength !== undefined) expect({ name, ok: value.length <= maxLength }).toEqual({ name, ok: true });
    }
    expect(ENVELOPE.ModelId).toHaveLength(128);
    expect(ENVELOPE.AllowedOrganizationIds).toHaveLength(349);
    expect(ENVELOPE.AllowedSpokeAccountIds).toHaveLength(324);
    expect(ENVELOPE.Plugins).toHaveLength(600);
  });

  test("Lambda environment stays under 4,096 bytes within the documented envelope", () => {
    expect(LONGEST_STACK_NAME).toHaveLength(31);
    const parameters = values(ENVELOPE);
    for (const handler of ["lambda_handler.handler", "src.fleet.scanner.handler", "src.accounts.org_sync.handler"]) {
      const { count, total } = environmentBytes(handler, parameters);
      expect({ handler, count, within: total <= ASSERTED_BYTES }).toEqual({ handler, count, within: true });
      expect(total).toBeLessThan(LIMIT_BYTES);
    }
  });

  test("the agent has the largest environment, which the report quotes", () => {
    const parameters = values(ENVELOPE);
    const agent = environmentBytes("lambda_handler.handler", parameters);
    const scanner = environmentBytes("src.fleet.scanner.handler", parameters);
    const orgSync = environmentBytes("src.accounts.org_sync.handler", parameters);
    expect(agent.total).toBeGreaterThan(scanner.total);
    expect(agent.total).toBeGreaterThan(orgSync.total);
    // Printed so that the figure quoted in docs/OPERATIONS.md can be re-read; not an assertion about a number.
    process.stdout.write(`environment bytes: agent ${agent.total} (${agent.count} variables), scanner ${scanner.total} (${scanner.count}), OrgSync ${orgSync.total} (${orgSync.count})\n`);
  });

  test("the defaults are far below the limit", () => {
    const { total } = environmentBytes("lambda_handler.handler", values({}));
    expect(total).toBeLessThan(2600);
  });

  test("the measurement reacts to the parameters it bounds: the envelope is much larger than the defaults", () => {
    const filled = environmentBytes("lambda_handler.handler", values(ENVELOPE)).total;
    const empty = environmentBytes("lambda_handler.handler", values({})).total;
    // Two model ids (MODEL_ID, PROACTIVE_MODEL_ID: 2 x 128), the two allow lists (349 + 324, the second one only counted while
    // organizations are listed), the template URL (120) and the plug-in list (600) are what the envelope adds to the defaults.
    expect(filled - empty).toBeGreaterThan(1500);
  });
});
