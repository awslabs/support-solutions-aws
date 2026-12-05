// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Aspects } from "aws-cdk-lib";
import { AwsSolutionsChecks } from "cdk-nag";
import { addMultiAccountQuotaAgentStacks } from "../lib/multi-account-quota-agent.stack";

/**
 * Entry point of the CDK app. `cdk deploy -c stackName=<name>` selects the stack name; see lib/multi-account-quota-agent.stack.ts for
 * the other context values.
 */
function main(): void {
  const app = new App();
  // Every synthesized stack is checked against the AWS Solutions rule pack; justified exceptions live next to the code.
  Aspects.of(app).add(new AwsSolutionsChecks({ verbose: true }));
  addMultiAccountQuotaAgentStacks(app);
}

main();
