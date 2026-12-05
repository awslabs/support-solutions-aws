// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  aws_cloudwatch as cloudwatch,
  aws_dynamodb as dynamodb,
  aws_iam as iam,
  aws_kms as kms,
  aws_lambda as lambda,
  aws_lambda_event_sources as eventSources,
  aws_s3 as s3,
  aws_sqs as sqs,
  CfnParameter,
  Duration,
  RemovalPolicy,
} from "aws-cdk-lib";
import { Construct } from "constructs";
import { Alerting } from "./alerting.construct";
import { managedLogGroup } from "./log-groups";

const AUDIT_ARCHIVE_PREFIX = "audit/";

export interface AuditArchiveProps {
  auditTable: dynamodb.ITable;
  code: lambda.Code;
  logsKey: kms.IKey;
  logRetentionDays: CfnParameter;
  retentionDays: CfnParameter;
  lockMode: CfnParameter;
  alerting: Alerting;
  accessLogsBucket: s3.IBucket;
}

/**
 * Tamper-evident copy of the audit table.
 *
 * Every table change flows through the stream to a Lambda that appends JSON Lines objects to a bucket with S3 Object
 * Lock, so a record that was written once cannot be altered or removed during the retention period, not even by an
 * administrator of the application.
 */
export class AuditArchive extends Construct {
  public readonly bucket: s3.Bucket;
  public readonly exporter: lambda.Function;
  /** Holds shard and sequence metadata of stream batches the exporter could not archive. */
  public readonly dlq: sqs.Queue;

  constructor(scope: Construct, id: string, props: AuditArchiveProps) {
    super(scope, id);

    const archiveKey = new kms.Key(this, "ArchiveKey", {
      description: "Encrypts the Multi-Account Quota Agent audit archive",
      enableKeyRotation: true,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    this.bucket = new s3.Bucket(this, "ArchiveBucket", {
      encryption: s3.BucketEncryption.KMS,
      encryptionKey: archiveKey,
      bucketKeyEnabled: true,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      versioned: true,
      objectLockEnabled: true,
      serverAccessLogsBucket: props.accessLogsBucket,
      serverAccessLogsPrefix: "audit-archive/",
      lifecycleRules: [
        {
          expiration: Duration.days(props.retentionDays.valueAsNumber),
          noncurrentVersionExpiration: Duration.days(props.retentionDays.valueAsNumber),
          abortIncompleteMultipartUploadAfter: Duration.days(7),
        },
      ],
      removalPolicy: RemovalPolicy.RETAIN,
    });
    // The lock mode and the retention come from stack parameters, which the L2 construct cannot express.
    (this.bucket.node.defaultChild as s3.CfnBucket).objectLockConfiguration = {
      objectLockEnabled: "Enabled",
      rule: {
        defaultRetention: { mode: props.lockMode.valueAsString, days: props.retentionDays.valueAsNumber },
      },
    };

    const dlq = new sqs.Queue(this, "ExporterDlq", {
      retentionPeriod: Duration.days(14),
      enforceSSL: true,
      encryption: sqs.QueueEncryption.KMS_MANAGED,
    });
    this.dlq = dlq;

    const role = new iam.Role(this, "ExporterRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      description: "Reads the audit stream and appends to the audit archive; nothing else",
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole")],
    });
    // Only the plain upload: no retention, legal hold or tagging calls that could change what the lock protects.
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "AppendToArchive",
        actions: ["s3:PutObject"],
        resources: [this.bucket.arnForObjects(`${AUDIT_ARCHIVE_PREFIX}*`)],
      })
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "UseArchiveKey",
        actions: ["kms:GenerateDataKey", "kms:Decrypt"],
        resources: [archiveKey.keyArn],
      })
    );
    dlq.grantSendMessages(role);

    this.exporter = new lambda.Function(this, "Exporter", {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: "src.audit.exporter.handler",
      code: props.code,
      role,
      timeout: Duration.minutes(2),
      memorySize: 256,
      deadLetterQueue: dlq,
      logGroup: managedLogGroup(this, "ExporterLogs", { key: props.logsKey, retentionDays: props.logRetentionDays }),
      environment: {
        AUDIT_ARCHIVE_BUCKET: this.bucket.bucketName,
        LOG_LEVEL: "INFO",
      },
      description: "Appends audit table changes to the Object Lock archive",
    });
    this.exporter.addEventSource(
      new eventSources.DynamoEventSource(props.auditTable, {
        startingPosition: lambda.StartingPosition.TRIM_HORIZON,
        batchSize: 100,
        maxBatchingWindow: Duration.seconds(30),
        bisectBatchOnError: true,
        // Retry until the 24 hour stream retention ends instead of dropping a batch after a few minutes of S3 or KMS errors.
        // A DynamoDB stream failure destination holds only shard and sequence metadata, never the records.
        retryAttempts: -1,
        onFailure: new eventSources.SqsDlq(dlq),
      })
    );

    const failing = this.exporter.metricErrors({ period: Duration.minutes(5), statistic: "Sum" }).createAlarm(this, "ExporterErrorAlarm", {
      alarmDescription: "The audit exporter failed; audit records are not reaching the archive",
      threshold: 1,
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    const lagging = new cloudwatch.Metric({
      namespace: "AWS/Lambda",
      metricName: "IteratorAge",
      dimensionsMap: { FunctionName: this.exporter.functionName },
      statistic: "Maximum",
      period: Duration.minutes(5),
    }).createAlarm(this, "ExporterIteratorAgeAlarm", {
      alarmDescription: "The oldest unarchived audit record is more than 15 minutes old",
      threshold: Duration.minutes(15).toMilliseconds(),
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    const stuck = new cloudwatch.Alarm(this, "ExporterDlqAlarm", {
      metric: dlq.metricApproximateNumberOfMessagesVisible({ period: Duration.minutes(5), statistic: "Maximum" }),
      alarmDescription: "A batch of audit records could not be archived and was parked in the exporter DLQ",
      threshold: 1,
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    [failing, lagging, stuck].forEach((alarm) => props.alerting.watch(alarm));
  }
}
