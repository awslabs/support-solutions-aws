// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Stack } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { createParameters } from "../lib/multi-account-quota-agent-parameters";

/**
 * Returns the groups of a regular expression that are repeated without an upper bound: a group followed by `*`, `+` or `{n,}`.
 * Escapes and character classes are skipped, so `\(`, `[(]` and `[a-z]+` are not groups. A repeated group that matches in more than
 * one way takes exponential time in a backtracking engine, and a repeat count without a limit lets the input grow without a limit,
 * so every repeated group of a parameter pattern carries a bound such as `{1,16}`.
 */
function unboundedGroups(pattern: string): string[] {
  const found: string[] = [];
  const open: number[] = [];
  let i = 0;
  while (i < pattern.length) {
    const c = pattern[i];
    if (c === "\\") {
      i += 2;
    } else if (c === "[") {
      i += 1;
      if (pattern[i] === "^") i += 1;
      if (pattern[i] === "]") i += 1;
      while (i < pattern.length && pattern[i] !== "]") i += pattern[i] === "\\" ? 2 : 1;
      i += 1;
    } else if (c === "(") {
      open.push(i);
      i += 1;
    } else if (c === ")") {
      const start = open.pop() ?? 0;
      i += 1;
      const rest = pattern.slice(i);
      if (/^(\*|\+|\{\d+,\})/.test(rest)) found.push(pattern.slice(start, i));
    } else {
      i += 1;
    }
  }
  return found;
}

describe("parameter patterns", () => {
  test("the check finds a repeated group without an upper bound and nothing else", () => {
    expect(unboundedGroups("^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$")).toEqual(["(-[a-z]+)"]);
    expect(unboundedGroups("^$|^[0-9]{12}(,[0-9]{12})*$")).toEqual(["(,[0-9]{12})"]);
    expect(unboundedGroups("^(a|b(c)){2,}$")).toEqual(["(a|b(c))"]);
    expect(unboundedGroups("^[a-z]{2}(-[a-z]+){1,16}-[0-9]{1,2}$")).toEqual([]);
    expect(unboundedGroups("^[0-9]{12}(,[0-9]{12}){0,24}$")).toEqual([]);
    expect(unboundedGroups("^(rate|cron)\\(.+\\)$")).toEqual([]);
    expect(unboundedGroups("^[(]+[^)]+\\)+(x)?$")).toEqual([]);
  });

  test("no AllowedPattern of the stack parameters repeats a group without an upper bound", () => {
    const stack = new Stack(new App(), "test-stack");
    createParameters(stack);
    const parameters = Template.fromStack(stack).toJSON().Parameters as Record<string, { AllowedPattern?: string }>;
    const patterns = Object.entries(parameters).filter(([, spec]) => spec.AllowedPattern !== undefined);
    expect(patterns.length).toBeGreaterThan(5);
    patterns.forEach(([name, spec]) => expect({ name, groups: unboundedGroups(spec.AllowedPattern as string) }).toEqual({ name, groups: [] }));
  });
});
