// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  Aws,
  aws_budgets as budgets,
  aws_cloudwatch as cloudwatch,
  aws_cloudwatch_actions as cw_actions,
  aws_iam as iam,
  aws_kms as kms,
  aws_sns as sns,
  CfnCondition,
  CfnParameter,
  Fn,
  RemovalPolicy,
} from "aws-cdk-lib";
import { Construct } from "constructs";
import { PROJECT_TAGS } from "./tags";

export interface AlertingProps {
  alertEmail: CfnParameter;
  monthlyBudgetUsd: CfnParameter;
}

const BUDGET_THRESHOLDS_PERCENT = [50, 80, 100];

/**
 * Alert topic, the optional e-mail subscription and the monthly cost budget.
 *
 * The topic uses a customer managed key because CloudWatch alarms cannot publish to a topic that is encrypted with the
 * AWS managed key for SNS.
 */
export class Alerting extends Construct {
  public readonly topic: sns.Topic;
  public readonly key: kms.Key;
  private readonly action: cw_actions.SnsAction;

  constructor(scope: Construct, id: string, props: AlertingProps) {
    super(scope, id);

    this.key = new kms.Key(this, "AlertsKey", {
      description: "Encrypts the Multi-Account Quota Agent alert topic",
      enableKeyRotation: true,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    this.key.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "AllowCloudWatchAlarmsToPublish",
        principals: [new iam.ServicePrincipal("cloudwatch.amazonaws.com")],
        actions: ["kms:Decrypt", "kms:GenerateDataKey*"],
        resources: ["*"],
        conditions: { StringEquals: { "aws:SourceAccount": Aws.ACCOUNT_ID } },
      })
    );

    this.topic = new sns.Topic(this, "AlertTopic", {
      displayName: "Multi-Account Quota Agent alerts",
      masterKey: this.key,
      enforceSSL: true,
    });
    // enforceSSL creates a topic policy, and a topic policy REPLACES the SNS default policy (the one that lets the owner
    // account publish). Without this statement CloudWatch has no right to publish and every alarm fails to notify.
    // The identity-based grants of the Lambda roles (grantPublish) need no statement here: the Deny above only matches
    // plain-HTTP requests. The budget notifications go to the e-mail address directly, not through this topic.
    this.topic.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "AllowCloudWatchAlarmsToPublish",
        principals: [new iam.ServicePrincipal("cloudwatch.amazonaws.com")],
        actions: ["sns:Publish"],
        resources: [this.topic.topicArn],
        conditions: {
          StringEquals: { "aws:SourceAccount": Aws.ACCOUNT_ID },
          ArnLike: { "aws:SourceArn": `arn:${Aws.PARTITION}:cloudwatch:${Aws.REGION}:${Aws.ACCOUNT_ID}:alarm:*` },
        },
      })
    );
    this.action = new cw_actions.SnsAction(this.topic);

    const hasAlertEmail = new CfnCondition(this, "HasAlertEmail", {
      expression: Fn.conditionNot(Fn.conditionEquals(props.alertEmail.valueAsString, "")),
    });
    const subscription = new sns.CfnSubscription(this, "AlertEmailSubscription", {
      topicArn: this.topic.topicArn,
      protocol: "email",
      endpoint: props.alertEmail.valueAsString,
    });
    subscription.cfnOptions.condition = hasAlertEmail;

    const budget = new budgets.CfnBudget(this, "MonthlyBudget", {
      // CfnBudget does not implement the CDK tagging interface, so Tags.of(app) never reaches it: pass the tags here.
      resourceTags: Object.entries(PROJECT_TAGS).map(([key, value]) => ({ key, value })),
      budget: {
        budgetName: `${Aws.STACK_NAME}-monthly-cost`,
        budgetType: "COST",
        timeUnit: "MONTHLY",
        budgetLimit: { amount: props.monthlyBudgetUsd.valueAsNumber, unit: "USD" },
      },
      notificationsWithSubscribers: BUDGET_THRESHOLDS_PERCENT.map((threshold) => ({
        notification: {
          notificationType: "ACTUAL",
          comparisonOperator: "GREATER_THAN",
          thresholdType: "PERCENTAGE",
          threshold,
        },
        subscribers: [{ subscriptionType: "EMAIL", address: props.alertEmail.valueAsString }],
      })),
    });
    budget.cfnOptions.condition = hasAlertEmail;
  }

  /** Notifies the alert topic when the alarm fires, recovers or loses its data. */
  watch(alarm: cloudwatch.Alarm): void {
    alarm.addAlarmAction(this.action);
    alarm.addOkAction(this.action);
    alarm.addInsufficientDataAction(this.action);
  }
}
