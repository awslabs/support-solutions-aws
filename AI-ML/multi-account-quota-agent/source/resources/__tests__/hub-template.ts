// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { ServiceQuotaAgentStack } from "../lib/service-quota-agent.stack";

/**
 * Synthesizes the whole hub stack with stand-ins for the Python bundle and the React build, so a test needs neither Docker nor a
 * frontend build. `stackName` is the construct id (and with it the physical stack name); the longest accepted name has 31 characters.
 */
export function synthHub(stackName = "test-service-quota-agent"): Template {
  const saved = { bundle: process.env.SERVICE_QUOTA_AGENT_BUNDLE_DIR, frontend: process.env.SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR };
  const bundle = fs.mkdtempSync(path.join(os.tmpdir(), "service-quota-agent-bundle-"));
  fs.writeFileSync(path.join(bundle, "lambda_handler.py"), "def handler(event, context):\n    return {}\n");
  const frontend = fs.mkdtempSync(path.join(os.tmpdir(), "service-quota-agent-frontend-"));
  fs.writeFileSync(path.join(frontend, "index.html"), "<html><head><script>window.__QS__=1</script></head></html>");
  process.env.SERVICE_QUOTA_AGENT_BUNDLE_DIR = bundle;
  process.env.SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR = frontend;
  try {
    const stack = new ServiceQuotaAgentStack(new App(), stackName, { env: { account: "123456789012", region: "us-east-1" } });
    return Template.fromStack(stack);
  } finally {
    if (saved.bundle === undefined) delete process.env.SERVICE_QUOTA_AGENT_BUNDLE_DIR;
    else process.env.SERVICE_QUOTA_AGENT_BUNDLE_DIR = saved.bundle;
    if (saved.frontend === undefined) delete process.env.SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR;
    else process.env.SERVICE_QUOTA_AGENT_FRONTEND_BUILD_DIR = saved.frontend;
    fs.rmSync(bundle, { recursive: true, force: true });
    fs.rmSync(frontend, { recursive: true, force: true });
  }
}
