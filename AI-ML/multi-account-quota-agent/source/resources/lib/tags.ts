// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { CfnResource, IAspect, TagManager } from "aws-cdk-lib";
import { IConstruct } from "constructs";

/**
 * Tags every taggable resource of the app carries. The app applies them with Tags.of(), which cannot reach L1
 * resources that do not implement the CDK tagging interface (the budget takes its tags as a property), so both paths
 * read this one list.
 */
export const PROJECT_TAGS: Readonly<Record<string, string>> = {
  Project: "MultiAccountQuotaAgent",
  "auto-delete": "never",
};

const PROVIDER_RESOURCE_TYPES = new Set(["AWS::IAM::Role", "AWS::Lambda::Function"]);

/**
 * Tags the role and function of CDK's own custom resource providers (the auto-delete handler of the S3 buckets).
 * The CDK declares them as plain CfnResource objects without a tag manager, so Tags.of() never reaches them; this
 * aspect adds the same tags as a property, and only to resources that no tag manager owns.
 */
export class TagProviderResources implements IAspect {
  visit(node: IConstruct): void {
    if (CfnResource.isCfnResource(node) && PROVIDER_RESOURCE_TYPES.has(node.cfnResourceType) && !TagManager.isTaggable(node)) {
      node.addPropertyOverride("Tags", Object.entries(PROJECT_TAGS).map(([Key, Value]) => ({ Key, Value })));
    }
  }
}
