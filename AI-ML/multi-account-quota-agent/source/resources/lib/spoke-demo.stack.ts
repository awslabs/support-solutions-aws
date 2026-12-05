// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Aws, cloudformation_include as include, Fn, Stack, StackProps } from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import * as path from "path";
import { SPOKE_ROLE_NAME } from "./agent-policies";

export const SPOKE_TEMPLATE_FILE = path.join(__dirname, "../../../spoke/multi-account-quota-agent-spoke.template.yaml");

export interface MultiAccountQuotaAgentSpokeDemoProps extends StackProps {
  hubAgentRoleArn: string;
  hubScannerRoleArn: string;
  /** The external id returned when the account was registered in Multi-Account Quota Agent. */
  externalId: string;
}

/** What the spoke template accepts as ExternalId (see its AllowedPattern, MinLength and MaxLength). */
export const EXTERNAL_ID_PATTERN = /^[A-Za-z0-9+=,.@:/_-]{16,1224}$/;

/**
 * The spoke template deployed in the hub account itself, as a same-day proof of the assume-role path.
 * Real spokes are other accounts: deploy the template there with CloudFormation, a StackSet or the console.
 *
 * ExternalId stays a (NoEcho) stack parameter whose default is the id given as CDK context spokeExternalId, so the id
 * can be replaced later with a stack update (scripts/verify_deployment.py does that when the hub generated another one).
 * Unlike a standalone deployment, the default is visible in the synthesized template.
 */
export class MultiAccountQuotaAgentSpokeDemo extends Stack {
  constructor(scope: App, id: string, props: MultiAccountQuotaAgentSpokeDemoProps) {
    super(scope, id, props);
    const spoke = new include.CfnInclude(this, "Spoke", {
      templateFile: SPOKE_TEMPLATE_FILE,
      parameters: {
        HubAccountId: this.account,
        HubAgentRoleArn: props.hubAgentRoleArn,
        HubScannerRoleArn: props.hubScannerRoleArn,
        SpokeRoleName: SPOKE_ROLE_NAME,
      },
    });
    spoke.getParameter("ExternalId").default = props.externalId;

    // The hub role ARNs arrive as cross-stack imports, which CloudFormation does not allow inside a condition. The
    // demo always trusts the scanner as well, so the condition on an empty HubScannerRoleArn is made constant.
    spoke.getCondition("TrustHubScanner").expression = Fn.conditionEquals(Aws.ACCOUNT_ID, Aws.ACCOUNT_ID);

    // Expected cfn-lint findings on this stack, neither is a defect:
    // W4001: the included template's console parameter groups still name the parameters filled in above. The groups are
    //        only read by the console wizard, which a CDK deployment does not use.
    // W8003: the condition above is constant on purpose (see there).
    this.templateOptions.metadata = { "cfn-lint": { config: { ignore_checks: ["W4001", "W8003"] } } };

    NagSuppressions.addStackSuppressions(this, [
      {
        id: "AwsSolutions-IAM5",
        reason: "The spoke role is read-only apart from the optional quota increase statement, which exists only when AllowIncreaseRequests is true: servicequotas:RequestServiceQuotaIncrease on the quotas of this account in any Region (service code and quota code left open), limited by an aws:RequestedRegion condition to IncreaseRegions, or to the stack Region when that is empty. The read statements use the action wildcards servicequotas:Get*, servicequotas:List* and elasticloadbalancing:Describe*, and are on * because most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch, EC2, Elastic Load Balancing, CloudTrail and Support read APIs have none; the optional CloudWatch Logs query statement (EnableLogsInsights) is on * with no condition, so it covers every log group of the account in any Region",
      },
    ]);
  }
}
