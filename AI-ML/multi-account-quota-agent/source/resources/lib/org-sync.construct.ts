// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  aws_cloudwatch as cloudwatch,
  aws_events as events,
  aws_events_targets as targets,
  aws_iam as iam,
  aws_kms as kms,
  aws_lambda as lambda,
  CfnCondition,
  Duration,
  Fn,
  Token,
} from "aws-cdk-lib";
import { Construct } from "constructs";
import { Alerting } from "./alerting.construct";
import { managedLogGroup } from "./log-groups";
import { grantOrganizationAccess, organizationEnvironment } from "./org-access";
import { MultiAccountQuotaAgentParameters } from "./multi-account-quota-agent-parameters";

const AGENT_METRICS_NAMESPACE = "QuotaMonitor/Agent";

/** What the organization wiring needs from the agent construct. */
export interface OrganizationWiringProps {
  parameters: MultiAccountQuotaAgentParameters;
  /** True while AllowedOrganizationIds is not empty: the only time the organization IAM, the schedule and the alarms are active. */
  hasAllowedOrganizations: CfnCondition;
  code: lambda.Code;
  /** The environment shared by the agent, the scanner and OrgSync (it already carries the two ALLOWED_* lists). */
  environment: Record<string, string>;
  /** The role OrgSync runs as: the scanner role, which the spokes already trust. */
  scannerRole: iam.IRole;
  agentRole: iam.IRole;
  alerting: Alerting;
  /** Encrypts the OrgSync log group. */
  logsKey: kms.IKey;
}

/** What the agent function needs back from the organization wiring. */
export interface OrganizationWiring {
  /** Name of the OrgSync function, for ORG_SYNC_FUNCTION on the agent. The function exists in every deployment. */
  syncFunctionName: string;
}

/**
 * The organization sync: imports the accounts of the registered AWS organizations and verifies their
 * roles. It runs the scanner role, because every spoke already trusts that role, and reserves no concurrency: the sync lease
 * in the state table gives mutual exclusion.
 */
export class OrgSync extends Construct {
  public readonly function: lambda.Function;

  constructor(scope: Construct, id: string, props: OrganizationWiringProps) {
    super(scope, id);
    const params = props.parameters;

    this.function = new lambda.Function(this, "OrgSyncFunction", {
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: "src.accounts.org_sync.handler",
      code: props.code,
      role: props.scannerRole,
      // A verify page of 200 members builds up to 400 clients on 8 threads; the shared Session keeps a client at about 0.24 MB,
      // and 1,024 MB leaves room for the registry listing of a 1,000 account organization.
      timeout: Duration.minutes(15),
      memorySize: 1024,
      logGroup: managedLogGroup(this, "OrgSyncLogs", { key: props.logsKey, retentionDays: params.logRetentionDays }),
      environment: { ...props.environment, ...organizationEnvironment() },
      description: "Imports the accounts of registered AWS organizations and verifies their roles",
    });

    // A sync that waited in the asynchronous queue past its lease is dropped, not run late. No retry: a failed sync is recorded on
    // the organization and the next schedule or a manual Sync starts a new one. No reserved concurrency: the lease excludes a second sync.
    new lambda.EventInvokeConfig(this, "OrgSyncInvokeConfig", {
      function: this.function,
      retryAttempts: 0,
      maxEventAge: Duration.minutes(5),
    });

    const rule = new events.Rule(this, "OrgSyncSchedule", {
      schedule: events.Schedule.expression(params.orgSyncSchedule.valueAsString),
      description: "Runs the Multi-Account Quota Agent organization sync for every registered organization",
      targets: [
        new targets.LambdaFunction(this.function, {
          retryAttempts: 0,
          event: events.RuleTargetInput.fromObject({ source: "multi-account-quota-agent.schedule", action: "sync_all" }),
        }),
      ],
    });
    // Without organizations there is nothing to sync, so the rule is off; the function and the rule cost nothing at rest.
    (rule.node.defaultChild as events.CfnRule).state = Token.asString(Fn.conditionIf(props.hasAllowedOrganizations.logicalId, "ENABLED", "DISABLED"));

    const failing = this.function.metricErrors({ period: Duration.hours(1), statistic: "Sum" }).createAlarm(this, "OrgSyncErrorAlarm", {
      alarmDescription: "The organization sync function failed; new accounts of a registered organization may not be imported",
      threshold: 1,
      evaluationPeriods: 1,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    const failed = new cloudwatch.Metric({ namespace: AGENT_METRICS_NAMESPACE, metricName: "OrgSyncFailed", statistic: "Sum", period: Duration.hours(6) }).createAlarm(
      this,
      "OrgSyncFailedAlarm",
      {
        alarmDescription: "An organization sync ended in an error: see the sync status of the organization in the console and the OrgSync log group",
        threshold: 1,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }
    );
    [failing, failed].forEach((alarm) => {
      (alarm.node.defaultChild as cloudwatch.CfnAlarm).cfnOptions.condition = props.hasAllowedOrganizations;
      props.alerting.watch(alarm);
    });
  }
}

/**
 * Creates the organization resources next to the agent and returns what the agent needs: the OrgSync function (always), the
 * schedule rule (enabled only while AllowedOrganizationIds is set), the two conditional alarms, the organization IAM of the
 * agent and scanner roles (conditional) and the agent's permission to start a sync.
 */
export function wireOrganizations(scope: Construct, props: OrganizationWiringProps): OrganizationWiring {
  const sync = new OrgSync(scope, "OrgSync", props);

  grantOrganizationAccess(scope, [props.agentRole, props.scannerRole], props.hasAllowedOrganizations);

  // POST /organizations/{org_id}/sync starts the sync on demand; this one function is all the agent may invoke here (like StartFleetScan).
  props.agentRole.addToPrincipalPolicy(
    new iam.PolicyStatement({ sid: "StartOrganizationSync", actions: ["lambda:InvokeFunction"], resources: [sync.function.functionArn] })
  );

  return { syncFunctionName: sync.function.functionName };
}
