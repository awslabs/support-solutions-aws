// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  Aws,
  aws_cloudwatch as cloudwatch,
  aws_dynamodb as dynamodb,
  aws_events as events,
  aws_events_targets as targets,
  aws_iam as iam,
  aws_kms as kms,
  aws_lambda as lambda,
  aws_sqs as sqs,
  CfnCondition,
  CfnParameter,
  Duration,
  Fn,
  Token,
} from "aws-cdk-lib";
import { Construct } from "constructs";
import { Alerting } from "./alerting.construct";
import {
  SpokeAccessProps,
  grantAuditAppend,
  grantBedrockInvoke,
  grantQuotaReadAccess,
  grantSpokeAccess,
  grantStateTable,
} from "./agent-policies";
import { managedLogGroup } from "./log-groups";

export interface FleetScannerProps {
  code: lambda.Code;
  environment: Record<string, string>;
  auditTable: dynamodb.ITable;
  stateTable: dynamodb.ITable;
  alerting: Alerting;
  logsKey: kms.IKey;
  logRetentionDays: CfnParameter;
  enabled: CfnParameter;
  schedule: CfnParameter;
  /** True when the stack reserves Lambda concurrency (AgentReservedConcurrency above 0). */
  reserveConcurrency: CfnCondition;
  spokeAccess: SpokeAccessProps;
  guardrailArn: string;
  /** The effective model id of the scan summary and event analyses (ProactiveModelId, or ModelId while that is empty). */
  scanModelId: string;
}

/**
 * Scheduled scan of the hub and every registered account.
 *
 * One scan makes at most one summarizing model call, so spend stays bounded no matter how many quotas are close to
 * their limits. The function has its own role: it can assume the spoke roles, read the account parameters, append to
 * the audit table and publish alerts, and it cannot request quota increases.
 */
export class FleetScanner extends Construct {
  public readonly function: lambda.Function;
  public readonly role: iam.Role;
  /** Receives scan invocations that failed after Lambda's asynchronous retries (EventBridge and POST /fleet/scan invoke asynchronously). */
  public readonly dlq: sqs.Queue;

  constructor(scope: Construct, id: string, props: FleetScannerProps) {
    super(scope, id);

    this.role = new iam.Role(this, "ScannerRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      description: "Fleet scanner: reads quotas in the hub and spoke accounts, writes audit records and alerts",
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole")],
    });
    grantQuotaReadAccess(this.role);
    grantAuditAppend(this.role, props.auditTable);
    grantStateTable(this.role, props.stateTable);
    grantSpokeAccess(this.role, props.spokeAccess);
    // The scanner holds the scan model only; the chat model is the agent's.
    grantBedrockInvoke(this, this.role, { slot: "Scan", id: props.scanModelId });
    props.alerting.topic.grantPublish(this.role);
    this.role.addToPrincipalPolicy(
      new iam.PolicyStatement({ sid: "BedrockGuardrail", actions: ["bedrock:ApplyGuardrail"], resources: [props.guardrailArn] })
    );

    const dlq = new sqs.Queue(this, "ScannerDlq", {
      retentionPeriod: Duration.days(14),
      enforceSSL: true,
      encryption: sqs.QueueEncryption.KMS_MANAGED,
    });
    this.dlq = dlq;
    dlq.grantSendMessages(this.role);

    this.function = new lambda.Function(this, "Scanner", {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: "src.fleet.scanner.handler",
      code: props.code,
      role: this.role,
      // A scan works through every registered account and Region within one invocation: its duration grows with the number
      // of accounts, and so does its memory, because every account holds cached clients for the quota services. 1,024 MB
      // holds the shared-Session client cache (at most 8 clients per account) with headroom. 15 minutes is
      // the Lambda maximum.
      timeout: Duration.minutes(15),
      memorySize: 1024,
      deadLetterQueue: dlq,
      logGroup: managedLogGroup(this, "ScannerLogs", { key: props.logsKey, retentionDays: props.logRetentionDays }),
      environment: props.environment,
      description: "Scans the hub and registered accounts for quotas near their limits and sends one summary per scan",
    });

    // EventBridge and POST /fleet/scan invoke asynchronously. Lambda retries a failed asynchronous invocation twice by default,
    // and each retry would be another scan of up to 15 minutes, so none is made; an event that waits in the asynchronous queue
    // for more than one hour is dropped. The failed invocation still reaches the dead-letter queue. The run lock of the scan
    // keeps overlapping scans safe.
    new lambda.EventInvokeConfig(this, "ScannerInvokeConfig", {
      function: this.function,
      retryAttempts: 0,
      maxEventAge: Duration.hours(1),
    });

    // One scan at a time. Skipped together with the agent reservation, because accounts whose Lambda limit is below 111 (100 stay unreserved, the agent reserves 10 and the scanner 1) cannot reserve anything.
    (this.function.node.defaultChild as lambda.CfnFunction).addPropertyOverride(
      "ReservedConcurrentExecutions",
      Fn.conditionIf(props.reserveConcurrency.logicalId, 1, Aws.NO_VALUE)
    );

    const rule = new events.Rule(this, "ScanSchedule", {
      schedule: events.Schedule.expression(props.schedule.valueAsString),
      description: "Runs the Multi-Account Quota Agent fleet scan",
      targets: [new targets.LambdaFunction(this.function, { retryAttempts: 0 })],
    });
    const scanEnabled = new CfnCondition(this, "ScanEnabled", { expression: Fn.conditionEquals(props.enabled.valueAsString, "true") });
    (rule.node.defaultChild as events.CfnRule).state = Token.asString(Fn.conditionIf(scanEnabled.logicalId, "ENABLED", "DISABLED"));

    const failing = this.function.metricErrors({ period: Duration.hours(1), statistic: "Sum" }).createAlarm(this, "ScannerErrorAlarm", {
      alarmDescription: "The fleet scan failed; quotas near their limits may go unnoticed",
      threshold: 1,
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    const parked = new cloudwatch.Alarm(this, "ScannerDlqAlarm", {
      metric: dlq.metricApproximateNumberOfMessagesVisible({ period: Duration.minutes(5), statistic: "Maximum" }),
      alarmDescription: "A fleet scan invocation failed and was parked in the scanner DLQ",
      threshold: 1,
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    [failing, parked].forEach((alarm) => props.alerting.watch(alarm));
  }
}
