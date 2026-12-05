// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Multi-Account Quota Agent stack: the console, the API, the agent, the audit trail and the fleet scanner in one account.
 *
 * The account it is deployed to is the hub. Other accounts, in any organization, join it by deploying the spoke
 * template (spoke/multi-account-quota-agent-spoke.template.yaml) and registering themselves through the Accounts page or API.
 */

import {
  App,
  Aspects,
  Aws,
  aws_cognito as cognito,
  CfnCondition,
  CfnOutput,
  Duration,
  Fn,
  RemovalPolicy,
  Stack,
  StackProps,
  Tags,
  Token,
} from "aws-cdk-lib";
import { NagSuppressions } from "cdk-nag";
import * as path from "path";
import { APPROVER_GROUP, QuotaAgent, VIEWER_GROUP } from "./quota-agent.construct";
import { FrontendHosting } from "./frontend-hosting.construct";
import { SPOKE_ROLE_NAME } from "./agent-policies";
import { createParameters } from "./multi-account-quota-agent-parameters";
import { PROJECT_TAGS, TagProviderResources } from "./tags";
import { EXTERNAL_ID_PATTERN, MultiAccountQuotaAgentSpokeDemo } from "./spoke-demo.stack";

export const DEFAULT_STACK_NAME = "multi-account-quota-agent";
const SPOKE_TEMPLATE_PATH = "spoke/multi-account-quota-agent-spoke.template.yaml";
const ORG_ONBOARDING_TEMPLATE_PATH = "spoke/multi-account-quota-agent-org-onboarding.template.yaml";
const STACK_NAME_PATTERN = /^[a-z][a-z0-9-]{1,30}$/;
// Cognito refuses hosted UI domain prefixes that contain these words, and the stack name is part of the prefix.
const COGNITO_RESERVED_WORDS = /aws|amazon|cognito/;

export class MultiAccountQuotaAgentStack extends Stack {
  public readonly agentRoleArn: string;
  public readonly scannerRoleArn: string;

  constructor(scope: App, id: string, props: StackProps) {
    super(scope, id, props);
    const params = createParameters(this);

    //=============================================================================================
    // Sign-in: users are created by an administrator, never by self sign-up
    //=============================================================================================
    const userPool = new cognito.UserPool(this, "UserPool", {
      selfSignUpEnabled: false,
      signInAliases: { email: true },
      autoVerify: { email: true },
      passwordPolicy: { minLength: 12, requireLowercase: true, requireUppercase: true, requireDigits: true, requireSymbols: true },
      mfa: cognito.Mfa.OPTIONAL,
      mfaSecondFactor: { sms: false, otp: true },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const cfnPool = userPool.node.defaultChild as cognito.CfnUserPool;
    // The parameter says REQUIRED; Cognito calls the same setting ON.
    const mfaIsRequired = new CfnCondition(this, "MfaIsRequired", {
      expression: Fn.conditionEquals(params.mfaMode.valueAsString, "REQUIRED"),
    });
    cfnPool.mfaConfiguration = Token.asString(Fn.conditionIf(mfaIsRequired.logicalId, "ON", params.mfaMode.valueAsString));
    const mfaIsOff = new CfnCondition(this, "MfaIsOff", {
      expression: Fn.conditionEquals(params.mfaMode.valueAsString, "OFF"),
    });
    cfnPool.enabledMfas = Token.asList(Fn.conditionIf(mfaIsOff.logicalId, Aws.NO_VALUE, ["SOFTWARE_TOKEN_MFA"]));

    new cognito.CfnUserPoolGroup(this, "ApproversGroup", {
      userPoolId: userPool.userPoolId,
      groupName: APPROVER_GROUP,
      description: "Can register accounts, request quota increases and read every user's audit records",
    });
    new cognito.CfnUserPoolGroup(this, "ViewersGroup", {
      userPoolId: userPool.userPoolId,
      groupName: VIEWER_GROUP,
      description: "Can ask questions and run pipelines; sees only their own runs and audit records",
    });

    const cognitoDomainPrefix = `${this.stackName}-${Aws.ACCOUNT_ID}`;
    const cognitoHost = `${cognitoDomainPrefix}.auth.${Aws.REGION}.amazoncognito.com`;

    //=============================================================================================
    // Console hosting, backend, then the pieces that need both
    //=============================================================================================
    const frontendBuildDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR ?? path.join(__dirname, "../../../frontend/build");
    const hosting = new FrontendHosting(this, "Frontend", { buildDir: frontendBuildDir, cognitoHostedUiHost: cognitoHost });
    const siteUrl = `https://${hosting.distribution.domainName}`;

    const agent = new QuotaAgent(this, "QuotaAgent", {
      parameters: params,
      userPool,
      allowedOrigin: siteUrl,
      accessLogsBucket: hosting.accessLogsBucket,
    });
    hosting.allowApiOrigin(`https://${agent.api.restApiId}.execute-api.${Aws.REGION}.amazonaws.com`);
    this.agentRoleArn = agent.agentRole.roleArn;
    this.scannerRoleArn = agent.scanner.role.roleArn;

    const userPoolDomain = userPool.addDomain("UserPoolDomain", { cognitoDomain: { domainPrefix: cognitoDomainPrefix } });
    // The redirect URI is the site origin with a trailing slash (frontend/src/lib/auth.js redirectUri()).
    const userPoolClient = userPool.addClient("WebClient", {
      generateSecret: false,
      oAuth: {
        flows: { authorizationCodeGrant: true },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.PROFILE, cognito.OAuthScope.EMAIL],
        callbackUrls: [`${siteUrl}/`],
        logoutUrls: [`${siteUrl}/`],
      },
      authFlows: { adminUserPassword: true },
      supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      idTokenValidity: Duration.minutes(60),
      accessTokenValidity: Duration.minutes(60),
      refreshTokenValidity: Duration.days(30),
    });

    hosting.deploy(frontendBuildDir, {
      apiEndpoint: agent.api.url,
      cognito: { domain: userPoolDomain.baseUrl(), clientId: userPoolClient.userPoolClientId },
      branding: { appName: "Multi-Account Quota Agent", tagline: "Agentic quota intelligence" },
    });

    //=============================================================================================
    // Outputs
    //=============================================================================================
    const output = (id: string, value: string, description: string) => new CfnOutput(this, id, { value, description });
    output("FrontendUrl", siteUrl, "Multi-Account Quota Agent console: sign in with a Cognito user");
    output("ApiEndpoint", agent.api.url, "API endpoint of the agent");
    output("UserPoolId", userPool.userPoolId, "Cognito user pool: create users and add them to quota-approvers or quota-viewers");
    output("UserPoolClientId", userPoolClient.userPoolClientId, "Cognito app client of the console");
    output("CognitoDomain", userPoolDomain.baseUrl(), "Cognito hosted UI domain used for sign-in");
    output("AgentFunctionName", agent.agentFunction.functionName, "Agent Lambda function");
    output("FleetScannerFunctionName", agent.scanner.function.functionName, "Fleet scanner Lambda function");
    output("AuditExporterFunctionName", agent.archive.exporter.functionName, "Audit archive exporter Lambda function");
    output("AuditTableName", agent.auditTable.tableName, "Audit table (append-only for the application roles)");
    output("StateTableName", agent.stateTable.tableName, "Sessions, usage caps, cooldowns and the account registry");
    output("AuditArchiveBucketName", agent.archive.bucket.bucketName, "Object Lock bucket that holds the audit archive");
    output("AlertTopicArn", agent.alerting.topic.topicArn, "SNS topic for alarms and scan summaries");
    output("GuardrailVersion", agent.guardrailVersion.attrVersion, "Published Bedrock guardrail version used by the agent");
    output("AgentRoleArn", this.agentRoleArn, "Principal that spoke accounts trust (HubAgentRoleArn)");
    output("ScannerRoleArn", this.scannerRoleArn, "Principal of the fleet scanner that spoke accounts also trust (HubScannerRoleArn)");
    output("EffectiveModelId", agent.effectiveModelId, "Bedrock model or inference profile id used for chat (the ModelId parameter)");
    output(
      "EffectiveProactiveModelId",
      agent.effectiveProactiveModelId,
      "Bedrock model or inference profile id used for the fleet scan summary and event analyses (ProactiveModelId, or ModelId while that is empty)"
    );
    output("OrgSyncFunctionName", agent.orgSyncFunctionName, "Organization sync Lambda function (its schedule runs only while AllowedOrganizationIds is set)");
    output("OrgOnboardingTemplate", ORG_ONBOARDING_TEMPLATE_PATH, "Onboarding template to deploy once in the management account or a delegated administrator of an organization");
    output(
      "ExternalIdParameterPrefix",
      `${agent.ssmPrefix}/accounts/`,
      "SSM prefix under which the external id of each registered organization is kept (the prefix, then the organization id, then /external-id); used to read a lost id back"
    );
    output("SpokeTemplate", SPOKE_TEMPLATE_PATH, "Spoke template to deploy in every account that should be monitored");
    output(
      "SpokeDeployCommand",
      [
        `aws cloudformation deploy --template-file ${SPOKE_TEMPLATE_PATH} --stack-name multi-account-quota-agent-spoke --capabilities CAPABILITY_NAMED_IAM`,
        `--parameter-overrides HubAccountId=${Aws.ACCOUNT_ID} HubAgentRoleArn=${this.agentRoleArn} HubScannerRoleArn=${this.scannerRoleArn}`,
        `SpokeRoleName=${SPOKE_ROLE_NAME} ExternalId=<external id shown once when you register the account>`,
      ].join(" "),
      "Run in each spoke account after registering it; the external id comes from the registration response"
    );

    this.addSuppressions();
    this.documentLintFalsePositives();
  }

  /**
   * cfn-lint checks that are expected on the synthesized template and are not defects:
   * W3005: the CDK adds a DependsOn for each role next to the GetAtt that already orders it (it is needed for the
   * role's default policy, which cfn-lint does not distinguish).
   * W3045: the access logs bucket uses the LogDeliveryWrite ACL, which CloudFront standard logging requires.
   * Unused parameters (W2001) are not expected: a jest test fails when any parameter is unused.
   * Everything else cfn-lint reports must be fixed.
   */
  private documentLintFalsePositives(): void {
    this.templateOptions.metadata = { ...this.templateOptions.metadata, "cfn-lint": { config: { ignore_checks: ["W3005", "W3045"] } } };
  }

  private addSuppressions(): void {
    NagSuppressions.addStackSuppressions(this, [
      { id: "AwsSolutions-IAM4", reason: "AWS managed policies for Lambda logging and the S3 deployment custom resource" },
      {
        id: "AwsSolutions-IAM5",
        reason: "Audit exporter role: s3:PutObject is limited to the audit/ prefix of the archive bucket (a wildcard under it), and dynamodb:ListStreams is on * (the CDK stream event source adds it with the resource *). S3 deployment role (CDK BucketDeployment): the wildcard actions GetObject*, GetBucket* and List* on the CDK assets bucket of this account and Region and on the console bucket, plus DeleteObject* and Abort* on the console bucket, with all objects of both buckets (/*), and cloudfront:GetInvalidation and cloudfront:CreateInvalidation on *. Quota increase policy of the agent role (present only when AllowQuotaIncrease is true): servicequotas:RequestServiceQuotaIncrease on the quotas of this account in this Region, with the service code and quota code left open, under an aws:RequestedRegion condition equal to the stack Region. Agent and scanner roles: most Service Quotas read actions do not support resource-level permissions (GetServiceQuota and ListRequestedServiceQuotaChangeHistoryByQuota accept the quota ARN, but the product reads quotas across the whole account), and CloudWatch read APIs have none; the other wildcards of those two roles are described in the reasons set on them in quota-agent.construct.ts",
      },
      { id: "AwsSolutions-L1", reason: "The runtime of the S3 deployment custom resource is chosen by the aws-cdk-lib version; the product's own Lambda functions (Exporter, Scanner, OrgSyncFunction, AgentFunction) run Python 3.12, the runtime the dependency bundle is built for" },
      { id: "AwsSolutions-CFR1", reason: "The console is used by the owner's own users; geo restriction is not a requirement" },
      { id: "AwsSolutions-CFR2", reason: "The distribution serves static files only; the API behind it has its own regional web ACL" },
      { id: "AwsSolutions-CFR4", reason: "The distribution uses the default *.cloudfront.net certificate, which does not allow choosing the minimum TLS version" },
      { id: "AwsSolutions-COG2", reason: "MFA is a stack parameter (MfaMode); OPTIONAL is the default so the first sign-in works without extra setup" },
      { id: "AwsSolutions-COG3", reason: "The template enables no Cognito advanced security add-on (no UserPoolAddOns); the pool has a 12-character password policy that requires lowercase, uppercase, numbers and symbols, administrator-created users only (AllowAdminCreateUserOnly), and MFA that is optional by default and required when the MfaMode parameter is REQUIRED (OFF is also an allowed value)" },
    ]);
  }
}

/** Stack name from the CDK context `stackName`, validated so it is safe inside bucket, domain and parameter names. */
export function resolveStackName(app: App): string {
  const configured = app.node.tryGetContext("stackName");
  const name = configured === undefined ? DEFAULT_STACK_NAME : String(configured);
  if (!STACK_NAME_PATTERN.test(name)) {
    throw new Error(`Context stackName "${name}" must be 2-31 characters: lowercase letters, digits and hyphens, starting with a letter`);
  }
  if (COGNITO_RESERVED_WORDS.test(name)) {
    throw new Error(`Context stackName "${name}" must not contain "aws", "amazon" or "cognito": it becomes part of the Cognito sign-in domain`);
  }
  return name;
}

/** Adds the Multi-Account Quota Agent stack, and the demo spoke stack when `-c deploySpokeDemo=true` is given. */
export function addMultiAccountQuotaAgentStacks(app: App): MultiAccountQuotaAgentStack {
  Object.entries(PROJECT_TAGS).forEach(([key, value]) => Tags.of(app).add(key, value));
  Aspects.of(app).add(new TagProviderResources());
  const stackName = resolveStackName(app);
  const hub = new MultiAccountQuotaAgentStack(app, stackName, {
    stackName,
    description: "Multi-Account Quota Agent: agentic AWS service quota monitoring with audit, multi-account scanning and plug-ins",
    analyticsReporting: false,
  });
  if (String(app.node.tryGetContext("deploySpokeDemo")) === "true") {
    const externalId = app.node.tryGetContext("spokeExternalId");
    if (!externalId) {
      throw new Error(
        "deploySpokeDemo=true requires -c spokeExternalId=<external id>: choose one (for example openssl rand -hex 16) and give the same " +
          "value to scripts/verify_deployment.py as --spoke-external-id so the hub registers the account with it"
      );
    }
    if (!EXTERNAL_ID_PATTERN.test(String(externalId))) {
      throw new Error("Context spokeExternalId must be 16 to 1224 characters from A-Z a-z 0-9 + = , . @ : / _ -");
    }
    const demo = new MultiAccountQuotaAgentSpokeDemo(app, `${stackName}-spoke-demo`, {
      stackName: `${stackName}-spoke-demo`,
      hubAgentRoleArn: hub.agentRoleArn,
      hubScannerRoleArn: hub.scannerRoleArn,
      externalId: String(externalId),
    });
    demo.addDependency(hub);
  }
  return hub;
}
