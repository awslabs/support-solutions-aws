// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Aws, aws_iam as iam, CfnCondition } from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";

/**
 * The only role name the hub may assume for organization discovery. The hub IAM allows this one name, so a different name
 * could only break every discovery; the onboarding template creates the role under it.
 */
export const ORG_READER_ROLE_NAME = "MultiAccountQuotaAgentOrgReaderRole";

/**
 * Read-only AWS Organizations actions of the hub and of the reader role, exactly the six operations accounts/org_discovery.py calls
 * (DescribeOrganization, ListRoots, ListAccounts, ListAccountsForParent, ListOrganizationalUnitsForParent,
 * DescribeOrganizationalUnit): the tree walk that replaces the `Paths` of ListAccounts needs the two "ForParent" lists, and the name of
 * an organizational unit needs DescribeOrganizationalUnit. Nothing else is granted: ListChildren, ListParents and DescribeAccount
 * are not called. A test derives the called operations from the code and fails when this list and the code differ.
 */
export const ORGANIZATIONS_READ_ACTIONS = [
  "organizations:DescribeOrganization",
  "organizations:ListRoots",
  "organizations:ListOrganizationalUnitsForParent",
  "organizations:DescribeOrganizationalUnit",
  "organizations:ListAccounts",
  "organizations:ListAccountsForParent",
];

/** Environment variables of the agent and OrgSync that describe the organization sync. */
export function organizationEnvironment(): Record<string, string> {
  return {
    ORG_READER_ROLE_NAME,
    ORG_MAX_MEMBERS: "2000",
    // The page size of the verify loop after a sync, not a cap.
    ORG_VERIFY_BATCH: "200",
  };
}

/**
 * Organization access of the hub roles, one managed policy that exists only while AllowedOrganizationIds is set:
 * - `AssumeOrgReaderRole`: assume the reader role of the discovery account (the management account or a delegated
 *   administrator), under its one fixed name;
 * - `OrganizationsReadInHubAccount`: the read-only Organizations actions in the hub account itself, for hub-direct
 *   discovery when the hub is the management account or a delegated administrator. Resource-level scoping of these
 *   actions is not documented, so the resource is `*` as in the AWS example.
 *
 * It is a managed policy so that the inline policy limit of the roles is not consumed, and it carries the condition, so a
 * deployment without organizations has no organization permission at all.
 */
export function grantOrganizationAccess(scope: Construct, roles: iam.IRole[], condition: CfnCondition): iam.ManagedPolicy {
  const policy = new iam.ManagedPolicy(scope, "OrganizationAccess", {
    description: "Reads AWS Organizations for the Multi-Account Quota Agent organization sync; present only when AllowedOrganizationIds is set",
    roles,
    statements: [
      new iam.PolicyStatement({
        sid: "AssumeOrgReaderRole",
        actions: ["sts:AssumeRole", "sts:TagSession"],
        resources: [`arn:${Aws.PARTITION}:iam::*:role/${ORG_READER_ROLE_NAME}`],
      }),
      new iam.PolicyStatement({
        sid: "OrganizationsReadInHubAccount",
        actions: ORGANIZATIONS_READ_ACTIONS,
        resources: ["*"],
      }),
    ],
  });
  (policy.node.defaultChild as iam.CfnManagedPolicy).cfnOptions.condition = condition;
  NagSuppressions.addResourceSuppressions(policy, [
    {
      id: "AwsSolutions-IAM5",
      reason:
        "AWS Organizations read actions do not support resource-level permissions and are granted only when AllowedOrganizationIds is set; the reader role is assumed under its one fixed name in the discovery account",
    },
  ]);
  return policy;
}
