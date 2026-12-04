// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import * as fs from "fs";
import * as path from "path";
import { synthHub } from "./hub-template";

// Checks that join the infrastructure to the Python code it deploys. Each one reads the other layer as text, so a change on one side
// that the other side does not follow fails here instead of in a deployment:
//  1. every variable the stack puts into a Lambda environment is listed in settings.KNOWN_ENVIRONMENT (the inventory of what the code reads);
//  2. every handler the stack wires is a function that exists in the Python tree;
//  3. an alarm on a metric without dimensions needs the code to emit that metric without dimensions: an EMF line with a dimension
//     publishes only the dimensioned series, so such an alarm would never see data (CloudWatch alarms cannot search).

const AGENT_DIR = path.join(__dirname, "..", "..", "lambda", "services", "quotaIntelligenceAgent");
// QS_AGENT_SRC_DIR points the checks at another copy of the Python sources (for example a merged tree that is not this one).
const SRC_DIR = process.env.QS_AGENT_SRC_DIR ?? path.join(AGENT_DIR, "src");

/** Variables read by a library the code depends on, not by the code itself (OpenTelemetry, pulled in by the agent framework). */
const LIBRARY_VARIABLES = ["OTEL_PYTHON_CONTEXT", "OTEL_SDK_DISABLED"];

function pythonFiles(directory: string): string[] {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(directory, entry.name);
    if (entry.isDirectory()) return entry.name === "__pycache__" ? [] : pythonFiles(full);
    return entry.name.endsWith(".py") ? [full] : [];
  });
}

/** The names listed in KNOWN_ENVIRONMENT of settings.py: dictionary keys with a tuple value, four spaces deep. */
function inventory(): Set<string> {
  const text = fs.readFileSync(path.join(SRC_DIR, "settings.py"), "utf-8");
  const start = text.indexOf("KNOWN_ENVIRONMENT = {");
  if (start < 0) throw new Error("settings.py has no KNOWN_ENVIRONMENT");
  const names = new Set<string>();
  for (const match of text.slice(start).matchAll(/^ {4}'([A-Z][A-Z0-9_]*)':\s*\(/gm)) names.add(match[1]);
  return names;
}

/** The arguments of a call at the top level, given the text after the opening parenthesis up to the matching one. */
export function topLevelArguments(callBody: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let quote = "";
  let current = "";
  for (const char of callBody) {
    if (quote) {
      current += char;
      if (char === quote) quote = "";
      continue;
    }
    if (char === "'" || char === '"') {
      quote = char;
      current += char;
    } else if ("([{".includes(char)) {
      depth += 1;
      current += char;
    } else if (")]}".includes(char)) {
      depth -= 1;
      current += char;
    } else if (char === "," && depth === 0) {
      parts.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

/** Every call `emit_metric('<name>', ...)` in the text, with its arguments. */
export function emitCalls(text: string, name: string): string[][] {
  const calls: string[][] = [];
  const opener = new RegExp(`emit_metric\\(\\s*['"]${name}['"]`, "g");
  for (const match of text.matchAll(opener)) {
    const open = (match.index ?? 0) + "emit_metric(".length;
    let depth = 1;
    let quote = "";
    let end = open;
    for (; end < text.length && depth > 0; end += 1) {
      const char = text[end];
      if (quote) {
        if (char === quote) quote = "";
      } else if (char === "'" || char === '"') quote = char;
      else if (char === "(") depth += 1;
      else if (char === ")") depth -= 1;
    }
    calls.push(topLevelArguments(text.slice(open, end - 1)));
  }
  return calls;
}

/** emit_metric(name, value, unit='None', dimensions=None, namespace=...): a call carries dimensions when it has a fourth positional argument or dimensions=. */
export function hasDimensions(args: string[]): boolean {
  return args.length >= 4 || args.some((arg) => /^dimensions\s*=/.test(arg));
}

describe("cross-layer checks between the stack and the Python code", () => {
  let template: Template;

  beforeAll(() => {
    template = synthHub();
  });

  test("every variable the stack sets on a function is listed in settings.KNOWN_ENVIRONMENT", () => {
    const known = inventory();
    expect(known.size).toBeGreaterThan(40);
    const missing: Record<string, string[]> = {};
    const set = new Set<string>();
    for (const [id, resource] of Object.entries(template.findResources("AWS::Lambda::Function"))) {
      // The helper functions of the CDK itself (the bucket deployment, the auto-delete provider) have their own variables.
      if (resource.Properties.Handler === "index.handler") continue;
      for (const name of Object.keys(resource.Properties.Environment?.Variables ?? {})) {
        set.add(name);
        if (!known.has(name) && !LIBRARY_VARIABLES.includes(name)) (missing[id] ??= []).push(name);
      }
    }
    expect(missing).toEqual({});
    // The allow-list is not a place to park names: each one must still be set by the stack.
    for (const name of LIBRARY_VARIABLES) expect(set.has(name)).toBe(true);
  });

  test("every handler the stack wires exists in the Python tree", () => {
    const handlers = Object.values(template.findResources("AWS::Lambda::Function"))
      .map((resource) => String(resource.Properties.Handler))
      .filter((handler) => handler !== "index.handler");
    expect(handlers.sort()).toEqual(
      expect.arrayContaining(["lambda_handler.handler", "src.accounts.org_sync.handler", "src.audit.exporter.handler", "src.fleet.scanner.handler"])
    );
    for (const handler of handlers) {
      const modulePath = handler.replace(/\.handler$/, "").replace(/^src\./, "").split(".").join("/");
      const file = path.join(SRC_DIR, `${modulePath}.py`);
      expect({ handler, exists: fs.existsSync(file) }).toEqual({ handler, exists: true });
      expect({ handler, defined: /^def handler\(/m.test(fs.readFileSync(file, "utf-8")) }).toEqual({ handler, defined: true });
    }
  });

  /** The series of the agent namespace that the alarms of the template read without a dimension. */
  function alarmSeriesWithoutDimensions(): string[] {
    return Object.values(template.findResources("AWS::CloudWatch::Alarm"))
      .map((resource) => resource.Properties)
      .filter((properties) => properties.Namespace === "QuotaMonitor/Agent" && !properties.Dimensions)
      .map((properties) => String(properties.MetricName));
  }

  /** The series of the agent namespace that a dashboard widget reads without a dimension: a row `["QuotaMonitor/Agent","Name",{...}]`. */
  function widgetSeriesWithoutDimensions(): string[] {
    const names = new Set<string>();
    for (const dashboard of Object.values(template.findResources("AWS::CloudWatch::Dashboard"))) {
      const body = JSON.stringify(dashboard.Properties.DashboardBody);
      for (const match of body.matchAll(/\[\\"QuotaMonitor\/Agent\\",\\"([A-Za-z]+)\\"(?:,\{[^}\]]*\})?\]/g)) names.add(match[1]);
    }
    return [...names];
  }

  /** True when a Python file prints the series as a raw EMF record with an empty dimension set (the audit modules do not use emit_metric). */
  function printedAsRawEmfWithoutDimensions(name: string): boolean {
    return pythonFiles(SRC_DIR).some((file) => {
      const text = fs.readFileSync(file, "utf-8");
      return text.includes(`'${name}'`) && text.includes("'Dimensions': [[]]");
    });
  }

  /** Series that are read without dimensions but published by neither emit_metric nor a raw record without dimensions. */
  function unpublishedWithoutDimensions(names: string[]): string[] {
    const source = pythonFiles(SRC_DIR).map((file) => fs.readFileSync(file, "utf-8")).join("\n");
    return names.filter((name) => {
      const calls = emitCalls(source, name);
      return calls.length > 0 ? !calls.some((args) => !hasDimensions(args)) : !printedAsRawEmfWithoutDimensions(name);
    });
  }

  test("an alarm on a metric without dimensions is fed by a call that emits it without dimensions", () => {
    const names = alarmSeriesWithoutDimensions();
    expect(names).toEqual(expect.arrayContaining(["ModelConfigError", "OrgSyncFailed", "AuditWriteFailed", "AuditTamperSuspected"]));
    expect(unpublishedWithoutDimensions(names)).toEqual([]);
  });

  test("a dashboard widget on a metric without dimensions is fed by a call that emits it without dimensions", () => {
    const names = widgetSeriesWithoutDimensions();
    expect(names).toEqual(expect.arrayContaining(["ChatTurn", "AuditWriteFailed", "ModelConfigError", "ModelFeatureDegraded"]));
    expect(unpublishedWithoutDimensions(names)).toEqual([]);
  });

  test("the series of the scan, which an operator alarm reads without dimensions, are emitted without dimensions", () => {
    // The operations guide recommends an alarm on FleetScanTruncated; no construct creates it, so the check is on the code.
    const scanSeries = ["FleetScanTruncated", "FleetScanTargetsPlanned", "FleetScanTargetsSkipped", "FleetScanTargetsUnreachable"];
    expect(unpublishedWithoutDimensions(scanSeries)).toEqual([]);
  });

  test("the checker notices a series that is emitted only with dimensions", () => {
    const only = "emit_metric('OnlyOrg', 1, 'Count', {'OrgId': org_id})\nemit_metric('Both', 1, 'Count')\nemit_metric('Both', 1, 'Count', dims)";
    expect(emitCalls(only, "OnlyOrg").some((args) => !hasDimensions(args))).toBe(false);
    expect(emitCalls(only, "Both").some((args) => !hasDimensions(args))).toBe(true);
  });

  describe("the emit_metric reader", () => {
    const sample = [
      "emit_metric('Plain', 1, 'Count')",
      "emit_metric('Plain', 1, 'Count', {'OrgId': org_id})",
      "emit_metric('OnlyDims', result.count(), 'Count', dims)",
      "emit_metric('OnlyKeyword', 1, 'Count', dimensions={'A': 'b,c'})",
      "emit_metric('Nested', compute(1, 2), 'Count')",
    ].join("\n");

    test("tells a call with dimensions from one without", () => {
      expect(emitCalls(sample, "Plain").map(hasDimensions)).toEqual([false, true]);
      expect(emitCalls(sample, "OnlyDims").map(hasDimensions)).toEqual([true]);
      expect(emitCalls(sample, "OnlyKeyword").map(hasDimensions)).toEqual([true]);
      expect(emitCalls(sample, "Nested").map(hasDimensions)).toEqual([false]);
      expect(emitCalls(sample, "Missing")).toEqual([]);
    });
  });
});
