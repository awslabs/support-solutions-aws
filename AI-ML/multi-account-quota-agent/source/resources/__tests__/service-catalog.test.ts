// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { FALLBACK_SCAN_SERVICES, readDefaultScanServices } from "../lib/service-catalog";
import { inlineScriptHashes } from "../lib/frontend-hosting.construct";
import { createHash } from "crypto";

const write = (name: string, content: string): string => {
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "qs-catalog-")), name);
  fs.writeFileSync(file, content);
  return file;
};

describe("readDefaultScanServices", () => {
  test("falls back to the documented default services when the catalog is not in the checkout", () => {
    expect(readDefaultScanServices("/nonexistent/services.json")).toEqual(FALLBACK_SCAN_SERVICES);
    expect(FALLBACK_SCAN_SERVICES.length).toBeGreaterThanOrEqual(20);
    expect(FALLBACK_SCAN_SERVICES).toEqual(expect.arrayContaining(["ec2", "bedrock", "elasticloadbalancing", "secretsmanager", "states"]));
  });

  test("reads the entries marked default from a list", () => {
    const file = write("services.json", JSON.stringify([{ code: "ec2", default: true }, { code: "glue", default: false }, { code: "sqs", default: true }]));
    expect(readDefaultScanServices(file)).toEqual(["ec2", "sqs"]);
  });

  test("reads the entries from an object that holds the list under services", () => {
    const file = write("services.json", JSON.stringify({ services: [{ code: "lambda", default: true }, { code: "emr" }] }));
    expect(readDefaultScanServices(file)).toEqual(["lambda"]);
  });

  test("rejects a catalog that is not valid JSON", () => {
    expect(() => readDefaultScanServices(write("services.json", "{not json"))).toThrow();
  });

  test("rejects a catalog without a list of services", () => {
    expect(() => readDefaultScanServices(write("services.json", '{"other": 1}'))).toThrow(/list of services/);
  });

  test("rejects a catalog that marks no service as default", () => {
    expect(() => readDefaultScanServices(write("services.json", '[{"code":"ec2"}]'))).toThrow(/no service as default/);
  });
});

describe("inlineScriptHashes", () => {
  const build = (html?: string): string => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qs-build-"));
    if (html !== undefined) fs.writeFileSync(path.join(dir, "index.html"), html);
    return dir;
  };
  const hashOf = (source: string) => `'sha256-${createHash("sha256").update(source).digest("base64")}'`;

  test("returns nothing when there is no index.html", () => {
    expect(inlineScriptHashes(build())).toEqual([]);
  });

  test("hashes inline scripts and ignores external and empty ones", () => {
    const html = `<script>a=1</script><script src="/main.js"></script><script defer="defer" src="x.js"></script><script></script><script type="text/javascript">b=2</script>`;
    expect(inlineScriptHashes(build(html))).toEqual([hashOf("a=1"), hashOf("b=2")]);
  });

  test("hashes the exact source text, whitespace included, as browsers do", () => {
    expect(inlineScriptHashes(build("<script>\n  x();\n</script>"))).toEqual([hashOf("\n  x();\n")]);
  });
});
