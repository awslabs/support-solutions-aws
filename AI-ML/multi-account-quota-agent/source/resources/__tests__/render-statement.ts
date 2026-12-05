// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Renders the statements of the IAM policies of a synthesized template as readable, stable text, so a test can pin a WHOLE statement
 * (Sid, Effect, actions, resources, conditions) instead of the presence of one field. A reference to a resource shows its logical id
 * without the construct prefix and the hash suffix (`{AuditTable.Arn}`); a pseudo parameter or a parameter shows its name
 * (`{AWS::Region}`); Fn::Join becomes the joined text. It is a helper of the jest suites, not a test file.
 */

export interface RenderedStatement {
  Sid?: string;
  Effect: string;
  Action: string[];
  Resource: string[];
  Condition?: unknown;
}

type Raw = { Sid?: string; Effect: string; Action: string | string[]; Resource: unknown; Condition?: unknown };

const shorten = (logicalId: string) => logicalId.replace(/^QuotaAgent/, "").replace(/[0-9A-F]{8}$/, "");

/** Renders any template fragment; intrinsics become text, plain objects and arrays keep their shape. */
export function show(node: unknown): unknown {
  if (Array.isArray(node)) return node.map(show);
  if (node === null || typeof node !== "object") return node;
  const entries = Object.entries(node as Record<string, unknown>);
  if (entries.length === 1) {
    const [key, value] = entries[0];
    const text = (part: unknown) => (typeof part === "string" ? part : JSON.stringify(part));
    switch (key) {
      case "Ref":
        return `{${shorten(value as string)}}`;
      case "Fn::GetAtt": {
        const [logicalId, attribute] = value as [string, string];
        return `{${shorten(logicalId)}.${attribute}}`;
      }
      case "Fn::Join": {
        const [delimiter, parts] = value as [string, unknown];
        // The list is a literal array, or itself an intrinsic (a Fn::Split of a parameter).
        if (!Array.isArray(parts)) return `join(${JSON.stringify(delimiter)}, ${text(show(parts))})`;
        return parts.map((part) => text(show(part))).join(delimiter);
      }
      case "Fn::Split": {
        const [delimiter, source] = value as [string, unknown];
        return `split(${JSON.stringify(delimiter)}, ${text(show(source))})`;
      }
      case "Fn::If": {
        const [condition, whenTrue, whenFalse] = value as [string, unknown, unknown];
        return `if(${shorten(condition)}, ${text(show(whenTrue))}, ${text(show(whenFalse))})`;
      }
      default:
        break;
    }
  }
  return Object.fromEntries(entries.map(([key, value]) => [key, show(value)]));
}

const list = (value: unknown): string[] => (Array.isArray(value) ? value : [value]).map((item) => String(show(item)));

/** One statement as readable text; actions and resources are sorted so the order of the code does not matter. */
export function renderStatement(statement: Raw): RenderedStatement {
  const rendered: RenderedStatement = {
    ...(statement.Sid ? { Sid: statement.Sid } : {}),
    Effect: statement.Effect,
    Action: list(statement.Action).sort(),
    Resource: list(statement.Resource).sort(),
  };
  if (statement.Condition !== undefined) rendered.Condition = show(statement.Condition);
  return rendered;
}

/**
 * Every statement of the inline policies (AWS::IAM::Policy) and managed policies (AWS::IAM::ManagedPolicy) attached to the role whose
 * logical id contains `rolePrefix`, rendered and keyed by Sid (statements without a Sid by their action list, prefixed `actions:`).
 */
export function statementsByKey(template: { Resources: Record<string, { Type: string; Properties: Record<string, any> }> }, rolePrefix: string): Record<string, RenderedStatement> {
  const result: Record<string, RenderedStatement> = {};
  for (const resource of Object.values(template.Resources)) {
    if (resource.Type !== "AWS::IAM::Policy" && resource.Type !== "AWS::IAM::ManagedPolicy") continue;
    const attached = ((resource.Properties.Roles ?? []) as Array<{ Ref: string }>).some((role) => role.Ref.includes(rolePrefix));
    if (!attached) continue;
    for (const raw of resource.Properties.PolicyDocument.Statement as Raw[]) {
      const rendered = renderStatement(raw);
      const key = rendered.Sid ?? `actions:${rendered.Action.join(",")}`;
      // The same key twice would hide a statement from a pinned table: refuse it.
      if (key in result) throw new Error(`two statements share the key ${key} on ${rolePrefix}`);
      result[key] = rendered;
    }
  }
  return result;
}
