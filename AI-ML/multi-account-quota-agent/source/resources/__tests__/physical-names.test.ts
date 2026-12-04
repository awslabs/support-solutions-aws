// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import { defaultParameters, evaluate } from "./cfn-eval";
import { synthHub } from "./hub-template";

/** 31 characters: the longest stack name the validator accepts (2 to 31), so every physical name that embeds it is the longest. */
const LONGEST_STACK_NAME = "qs-" + "e".repeat(28);

interface Bound {
  limit: number;
  /** Where the number comes from. */
  why: string;
}

// Every property of the synthesized hub that embeds the stack name (literally or through AWS::StackName) and the service limit it
// has to respect. A property that is not listed fails the test, so a new name built from the stack name needs a limit decision.
// A CloudFormation-generated name (no explicit name property) is shortened by CloudFormation itself and does not appear here.
const SSM_NAME_LIMIT = 1011;
const BOUNDS: Record<string, Bound> = {
  "AWS::Bedrock::Guardrail.Name": { limit: 50, why: "Bedrock guardrail name: 1 to 50 characters" },
  "AWS::Cognito::UserPoolDomain.Domain": { limit: 63, why: "Cognito domain prefix: at most 63 characters" },
  "AWS::Budgets::Budget.Budget.BudgetName": { limit: 100, why: "budget name: at most 100 characters" },
  "AWS::CloudWatch::Dashboard.DashboardName": { limit: 255, why: "dashboard name: at most 255 characters" },
  "AWS::CloudWatch::Dashboard.DashboardBody": { limit: 102400, why: "dashboard body: at most 100 KB" },
  "AWS::Logs::LogGroup.LogGroupName": { limit: 512, why: "log group name: at most 512 characters" },
  "AWS::CloudFront::ResponseHeadersPolicy.ResponseHeadersPolicyConfig.SecurityHeadersConfig.ContentSecurityPolicy.ContentSecurityPolicy": {
    limit: 1024,
    why: "a cap chosen by this project; the policy text is about 600 characters",
  },
  "AWS::ApiGateway::RestApi.Name": { limit: 128, why: "a cap chosen by this project; the name is a display label" },
  "AWS::CloudWatch::Alarm.Dimensions.*.Value": { limit: 255, why: "metric dimension value: at most 1,024 characters; 255 is the project cap (the API name)" },
  "AWS::Lambda::Function.Environment.Variables.SSM_PREFIX": {
    // The longest parameter of the product is <prefix>/accounts/<12 digits>/external-id.
    limit: SSM_NAME_LIMIT - "/accounts/123456789012/external-id".length,
    why: "SSM parameter names: at most 1,011 characters including the path",
  },
  "AWS::IAM::Policy.PolicyDocument.Statement.*.Resource": {
    limit: SSM_NAME_LIMIT + 60,
    why: "the ARN of an SSM parameter: a prefix of at most 60 characters plus the parameter name",
  },
};

interface Found {
  key: string;
  value: string;
}

/** Name properties the stack leaves to CloudFormation: a generated name is shortened to the service limit (64 for roles and functions) by CloudFormation. */
const GENERATED_NAMES: Record<string, string> = {
  "AWS::IAM::Role": "RoleName",
  "AWS::Lambda::Function": "FunctionName",
  "AWS::S3::Bucket": "BucketName",
  "AWS::SNS::Topic": "TopicName",
  "AWS::SQS::Queue": "QueueName",
  "AWS::DynamoDB::Table": "TableName",
  "AWS::KMS::Alias": "AliasName",
  "AWS::WAFv2::WebACL": "Name",
  "AWS::Cognito::UserPool": "UserPoolName",
  "AWS::Cognito::UserPoolClient": "ClientName",
};

describe(`physical names with the longest accepted stack name (${LONGEST_STACK_NAME.length} characters)`, () => {
  let found: Found[];

  beforeAll(() => {
    const template: Template = synthHub(LONGEST_STACK_NAME);
    const json = template.toJSON();
    const pseudo: Record<string, string> = {
      "AWS::Partition": "aws",
      "AWS::Region": "ap-southeast-2",
      "AWS::AccountId": "123456789012",
      "AWS::StackName": LONGEST_STACK_NAME,
    };
    const render = (node: unknown): string =>
      String(
        evaluate(node, defaultParameters(json), json.Conditions ?? {}, {
          unknownRef: (name) => pseudo[name] ?? "t".repeat(64),
          getAtt: (_id, attribute) => "t".repeat(/Arn$/.test(attribute) ? 100 : 64),
        })
      );
    const isIntrinsic = (node: unknown) => {
      if (node === null || typeof node !== "object" || Array.isArray(node)) return false;
      const keys = Object.keys(node as object);
      return keys.length === 1 && (keys[0] === "Ref" || keys[0].startsWith("Fn::"));
    };
    found = [];
    const walk = (node: unknown, type: string, path: string[]) => {
      const mentionsName = (text: string) => text.includes(LONGEST_STACK_NAME) || text.includes("AWS::StackName");
      if (typeof node === "string") {
        if (mentionsName(node)) found.push({ key: `${type}.${path.join(".")}`, value: node });
      } else if (isIntrinsic(node)) {
        if (mentionsName(JSON.stringify(node))) found.push({ key: `${type}.${path.join(".")}`, value: render(node) });
      } else if (Array.isArray(node)) {
        node.forEach((item) => walk(item, type, [...path, "*"]));
      } else if (node !== null && typeof node === "object") {
        Object.entries(node as Record<string, unknown>).forEach(([name, value]) => walk(value, type, [...path, name]));
      }
    };
    for (const resource of Object.values(json.Resources as Record<string, { Type: string; Properties?: unknown }>)) {
      walk(resource.Properties ?? {}, resource.Type, []);
    }
  });

  test("roles, functions, buckets, topics, queues and tables get generated names, which CloudFormation keeps within their limits", () => {
    const json = synthHub(LONGEST_STACK_NAME).toJSON();
    const explicit = Object.entries(json.Resources as Record<string, { Type: string; Properties?: Record<string, unknown> }>)
      .filter(([, resource]) => GENERATED_NAMES[resource.Type] && resource.Properties?.[GENERATED_NAMES[resource.Type]] !== undefined)
      .map(([id, resource]) => `${resource.Type} ${id}`);
    expect(explicit).toEqual([]);
  });

  test("the walk finds the names that are known to embed the stack name", () => {
    const keys = new Set(found.map((entry) => entry.key));
    for (const expected of ["AWS::Bedrock::Guardrail.Name", "AWS::Cognito::UserPoolDomain.Domain", "AWS::Budgets::Budget.Budget.BudgetName", "AWS::Logs::LogGroup.LogGroupName"]) {
      expect(keys).toContain(expected);
    }
  });

  test("every property that embeds the stack name has a listed service limit", () => {
    const unlisted = [...new Set(found.map((entry) => entry.key))].filter((key) => !(key in BOUNDS));
    expect(unlisted).toEqual([]);
  });

  test("every rendered name is within its service limit", () => {
    const over = found
      .filter((entry) => entry.key in BOUNDS && entry.value.length > BOUNDS[entry.key].limit)
      .map((entry) => ({ key: entry.key, length: entry.value.length, limit: BOUNDS[entry.key].limit, why: BOUNDS[entry.key].why }));
    expect(over).toEqual([]);
  });

  test("the guardrail name has room to spare for a 31 character stack name", () => {
    const guardrail = found.find((entry) => entry.key === "AWS::Bedrock::Guardrail.Name");
    expect(guardrail?.value).toBeDefined();
    expect(guardrail!.value.length).toBeLessThanOrEqual(50);
    expect(guardrail!.value).toContain(LONGEST_STACK_NAME);
  });
});
