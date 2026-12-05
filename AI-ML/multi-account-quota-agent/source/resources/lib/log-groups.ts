// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { CfnParameter, aws_kms as kms, aws_logs as logs, RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";

export interface ManagedLogGroupProps {
  key: kms.IKey;
  /** Retention in days, taken from the LogRetentionDays stack parameter. */
  retentionDays: CfnParameter;
  logGroupName?: string;
}

/** A log group encrypted with the stack key whose retention follows the stack parameter. */
export function managedLogGroup(scope: Construct, id: string, props: ManagedLogGroupProps): logs.LogGroup {
  const logGroup = new logs.LogGroup(scope, id, {
    logGroupName: props.logGroupName,
    encryptionKey: props.key,
    removalPolicy: RemovalPolicy.DESTROY,
  });
  (logGroup.node.defaultChild as logs.CfnLogGroup).retentionInDays = props.retentionDays.valueAsNumber;
  return logGroup;
}
