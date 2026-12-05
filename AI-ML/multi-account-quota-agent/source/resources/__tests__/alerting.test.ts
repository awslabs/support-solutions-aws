// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { Template } from "aws-cdk-lib/assertions";
import { defaultParameters, evaluate } from "./cfn-eval";
import { synthHub } from "./hub-template";

// A topic policy REPLACES the default policy of an SNS topic (the one that allows the owner account). A policy that only
// holds the Deny for plain-HTTP publishes therefore leaves CloudWatch without the right to publish: every alarm of the stack
// then fails with "Failed to execute action" and nobody is told. These tests pin the whole document.

const ACCOUNT = "123456789012";
const REGION = "us-east-1";
const TOPIC_ARN = `arn:aws:sns:${REGION}:${ACCOUNT}:alert-topic`;

describe("alert topic policy", () => {
  let template: Template;
  let json: ReturnType<Template["toJSON"]>;

  beforeAll(() => {
    template = synthHub();
    json = template.toJSON();
  });

  /** The single topic policy of the stack, rendered for the account and Region of the test with the topic as a fixed ARN. */
  const renderedPolicy = () => {
    const policies = Object.values(template.findResources("AWS::SNS::TopicPolicy"));
    expect(policies).toHaveLength(1);
    const pseudo: Record<string, string> = {
      "AWS::Partition": "aws",
      "AWS::Region": REGION,
      "AWS::AccountId": ACCOUNT,
      "AWS::StackName": "test-multi-account-quota-agent",
    };
    const rendered = evaluate(policies[0].Properties, defaultParameters(json), json.Conditions ?? {}, {
      unknownRef: (name) => pseudo[name] ?? TOPIC_ARN,
    }) as { PolicyDocument: { Version: string; Statement: Record<string, unknown>[] }; Topics: string[] };
    return rendered;
  };

  test("the policy document holds exactly the SSL-only Deny and the CloudWatch Allow, and nothing else", () => {
    const { PolicyDocument: document, Topics: topics } = renderedPolicy();
    expect(topics).toEqual([TOPIC_ARN]);
    expect(document.Version).toBe("2012-10-17");
    expect(document.Statement).toHaveLength(2);
    expect(document.Statement).toEqual(
      expect.arrayContaining([
        {
          Sid: "AllowCloudWatchAlarmsToPublish",
          Effect: "Allow",
          Principal: { Service: "cloudwatch.amazonaws.com" },
          Action: "sns:Publish",
          Resource: TOPIC_ARN,
          Condition: {
            StringEquals: { "aws:SourceAccount": ACCOUNT },
            ArnLike: { "aws:SourceArn": `arn:aws:cloudwatch:${REGION}:${ACCOUNT}:alarm:*` },
          },
        },
        {
          Sid: "AllowPublishThroughSSLOnly",
          Effect: "Deny",
          Principal: "*",
          Action: "sns:Publish",
          Resource: TOPIC_ARN,
          Condition: { Bool: { "aws:SecureTransport": "false" } },
        },
      ])
    );
  });

  test("no Allow reaches beyond the CloudWatch service principal (the role grants are identity based)", () => {
    const allows = renderedPolicy().PolicyDocument.Statement.filter((statement) => statement.Effect === "Allow");
    expect(allows.map((statement) => statement.Principal)).toEqual([{ Service: "cloudwatch.amazonaws.com" }]);
    for (const statement of allows) {
      expect(statement.Action).toBe("sns:Publish");
      expect(statement.Condition).toBeDefined();
    }
  });

  test("the budget notifies e-mail subscribers directly, so no further service principal publishes to the topic", () => {
    const budgets = Object.values(template.findResources("AWS::Budgets::Budget"));
    expect(budgets).toHaveLength(1);
    const subscribers = budgets[0].Properties.NotificationsWithSubscribers.flatMap((entry: { Subscribers: { SubscriptionType: string }[] }) => entry.Subscribers);
    expect(subscribers.length).toBeGreaterThan(0);
    expect(new Set(subscribers.map((subscriber: { SubscriptionType: string }) => subscriber.SubscriptionType))).toEqual(new Set(["EMAIL"]));
  });

  test("every alarm of the stack notifies the topic whose policy allows CloudWatch", () => {
    const topicIds = Object.keys(template.findResources("AWS::SNS::Topic"));
    expect(topicIds).toHaveLength(1);
    const alarms = Object.values(template.findResources("AWS::CloudWatch::Alarm"));
    const notifying = alarms.filter((alarm) => JSON.stringify(alarm.Properties.AlarmActions ?? []).includes(topicIds[0]));
    // Alarms that notify nobody would not need the Allow; all of those of this stack do.
    expect(notifying.length).toBeGreaterThan(0);
    expect(notifying).toHaveLength(alarms.length);
  });
});
