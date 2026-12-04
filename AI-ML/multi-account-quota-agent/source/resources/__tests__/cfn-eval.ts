// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A small evaluator for the CloudFormation intrinsics the Multi-Account Quota Agent templates use (Ref, Fn::Join, Fn::Split, Fn::If,
 * Fn::Equals, Fn::Not, Fn::And, Fn::Or, Condition), so a test can check what a deployment with given parameter values would
 * render, not only the shape of the template. It is a helper of the jest suites, not a test file.
 */

export const NO_VALUE = Symbol("AWS::NoValue");

export type Parameters = Record<string, string>;
export type Conditions = Record<string, unknown>;

export interface EvaluateOptions {
  /** Answers a Ref to anything that is not a parameter (a resource, a pseudo parameter). Without it such a Ref throws. */
  unknownRef?: (name: string) => unknown;
  /** Answers a Fn::GetAtt. Without it the intrinsic throws. */
  getAtt?: (logicalId: string, attribute: string) => unknown;
}

/** Evaluates a condition (or any template fragment) for the given parameter values. */
export function evaluate(node: unknown, parameters: Parameters, conditions: Conditions, options: EvaluateOptions = {}): unknown {
  const go = (value: unknown): unknown => evaluate(value, parameters, conditions, options);
  if (Array.isArray(node)) return node.map(go).filter((item) => item !== NO_VALUE);
  if (node === null || typeof node !== "object") return node;
  const entries = Object.entries(node as Record<string, unknown>);
  if (entries.length !== 1 || !(entries[0][0].startsWith("Fn::") || entries[0][0] === "Ref" || entries[0][0] === "Condition")) {
    return Object.fromEntries(entries.map(([key, value]) => [key, go(value)]).filter(([, value]) => value !== NO_VALUE));
  }
  const [[key, arg]] = entries;
  const args = arg as unknown[];
  switch (key) {
    case "Ref":
      if (arg === "AWS::NoValue") return NO_VALUE;
      if (Object.prototype.hasOwnProperty.call(parameters, arg as string)) return parameters[arg as string];
      if (options.unknownRef) return options.unknownRef(arg as string);
      throw new Error(`no value for Ref ${String(arg)}`);
    case "Fn::ImportValue":
      // A value exported by another stack: kept as a readable marker, never resolved.
      return `<import ${typeof arg === "string" ? arg : JSON.stringify(arg)}>`;
    case "Fn::GetAtt":
      if (options.getAtt) return options.getAtt(args[0] as string, args[1] as string);
      throw new Error(`unsupported Fn::GetAtt ${JSON.stringify(arg)}`);
    case "Fn::Join": {
      const list = (go(args[1]) as unknown[]).flat();
      return list.map(String).join(args[0] as string);
    }
    case "Fn::Split":
      return String(go(args[1])).split(args[0] as string);
    case "Fn::Equals":
      return String(go(args[0])) === String(go(args[1]));
    case "Fn::Not":
      return !go(args[0]);
    case "Fn::And":
      return args.every((item) => Boolean(go(item)));
    case "Fn::Or":
      return args.some((item) => Boolean(go(item)));
    case "Condition":
      return Boolean(go(conditions[arg as string]));
    case "Fn::If":
      return go(go(conditions[args[0] as string]) ? args[1] : args[2]);
    default:
      throw new Error(`unsupported intrinsic ${key}`);
  }
}

/** The parameters of a template at their defaults, as the strings CloudFormation substitutes. */
export function defaultParameters(template: { Parameters?: Record<string, { Default?: unknown }> }): Parameters {
  return Object.fromEntries(Object.entries(template.Parameters ?? {}).map(([name, parameter]) => [name, String(parameter.Default ?? "")]));
}
