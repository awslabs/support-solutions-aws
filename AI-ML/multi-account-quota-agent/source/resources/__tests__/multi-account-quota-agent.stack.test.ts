// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { createHash } from "crypto";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { MultiAccountQuotaAgentStack } from "../lib/multi-account-quota-agent.stack";

const INLINE_SCRIPT = "window.__QS__=1";

// The single-account stack must be deployable on its own: it creates the Cognito user pool the console signs
// in with and writes the console's config.json, so no manual step is needed after `cdk deploy`.
describe("MultiAccountQuotaAgentStack", () => {
  let template: Template;
  let savedBundleDir: string | undefined;
  let savedFrontendDir: string | undefined;

  beforeAll(() => {
    savedBundleDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    savedFrontendDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR;
    // Stand-ins for the Python bundle and the React build, so the test needs neither Docker nor a frontend build.
    const bundle = fs.mkdtempSync(path.join(os.tmpdir(), "multi-account-quota-agent-bundle-"));
    fs.writeFileSync(path.join(bundle, "lambda_handler.py"), "def handler(event, context):\n    return {}\n");
    const frontend = fs.mkdtempSync(path.join(os.tmpdir(), "multi-account-quota-agent-frontend-"));
    fs.writeFileSync(path.join(frontend, "index.html"), `<html><head><script>${INLINE_SCRIPT}</script><script src="/main.js"></script></head></html>`);
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = bundle;
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR = frontend;
    const stack = new MultiAccountQuotaAgentStack(new App(), "test-multi-account-quota-agent", {
      env: { account: "123456789012", region: "us-east-1" },
    });
    template = Template.fromStack(stack);
  });

  afterAll(() => {
    if (savedBundleDir === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = savedBundleDir;
    if (savedFrontendDir === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_FRONTEND_BUILD_DIR = savedFrontendDir;
  });

  describe("Cognito", () => {
    test("creates a user pool where only an administrator can create users", () => {
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        AdminCreateUserConfig: { AllowAdminCreateUserOnly: true },
        Policies: { PasswordPolicy: Match.objectLike({ MinimumLength: 12, RequireSymbols: true, RequireNumbers: true }) },
      });
    });

    test("multi-factor authentication follows the MfaMode parameter, OPTIONAL by default", () => {
      template.hasResourceProperties("AWS::Cognito::UserPool", {
        // The parameter value REQUIRED is Cognito's ON; every other value passes through.
        MfaConfiguration: { "Fn::If": [Match.anyValue(), "ON", { Ref: "MfaMode" }] },
        EnabledMfas: { "Fn::If": [Match.anyValue(), { Ref: "AWS::NoValue" }, ["SOFTWARE_TOKEN_MFA"]] },
      });
      expect(template.toJSON().Parameters.MfaMode).toMatchObject({ Default: "OPTIONAL", AllowedValues: ["OFF", "OPTIONAL", "REQUIRED"] });
    });

    test("creates the quota-approvers and quota-viewers groups", () => {
      template.hasResourceProperties("AWS::Cognito::UserPoolGroup", { GroupName: "quota-approvers" });
      template.hasResourceProperties("AWS::Cognito::UserPoolGroup", { GroupName: "quota-viewers" });
      template.resourceCountIs("AWS::Cognito::UserPoolGroup", 2);
    });

    test("creates no users", () => {
      template.resourceCountIs("AWS::Cognito::UserPoolUser", 0);
      template.resourceCountIs("AWS::Cognito::UserPoolUserToGroupAttachment", 0);
    });

    test("the app client is public, uses the authorization-code flow and redirects to the CloudFront URL", () => {
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        GenerateSecret: false,
        AllowedOAuthFlows: ["code"],
        AllowedOAuthFlowsUserPoolClient: true,
        AllowedOAuthScopes: ["openid", "profile", "email"],
        SupportedIdentityProviders: ["COGNITO"],
        PreventUserExistenceErrors: "ENABLED",
        CallbackURLs: [Match.objectLike({ "Fn::Join": ["", ["https://", Match.anyValue(), "/"]] })],
        LogoutURLs: [Match.objectLike({ "Fn::Join": ["", ["https://", Match.anyValue(), "/"]] })],
      });
    });

    test("tokens last 60 minutes, refresh tokens 30 days and revocation is on", () => {
      template.hasResourceProperties("AWS::Cognito::UserPoolClient", {
        IdTokenValidity: 60,
        AccessTokenValidity: 60,
        RefreshTokenValidity: 43200,
        TokenValidityUnits: { IdToken: "minutes", AccessToken: "minutes", RefreshToken: "minutes" },
        EnableTokenRevocation: true,
      });
    });

    test("creates a hosted UI domain whose prefix includes the stack name", () => {
      template.hasResourceProperties("AWS::Cognito::UserPoolDomain", {
        Domain: { "Fn::Join": ["", [Match.stringLikeRegexp("^test-multi-account-quota-agent-"), { Ref: "AWS::AccountId" }]] },
      });
    });

    test("the API authorizer uses the pool this stack creates", () => {
      template.hasResourceProperties("AWS::ApiGateway::Authorizer", {
        Type: "COGNITO_USER_POOLS",
        ProviderARNs: [{ "Fn::GetAtt": [Match.stringLikeRegexp("^UserPool"), "Arn"] }],
      });
    });

    test("no longer asks for an existing user pool id", () => {
      expect(Object.keys(template.toJSON().Parameters ?? {})).not.toContain("CognitoUserPoolId");
    });
  });

  describe("lint", () => {
    test("the template documents the cfn-lint checks that are expected false positives", () => {
      expect(template.toJSON().Metadata["cfn-lint"]).toEqual({ config: { ignore_checks: ["W3005", "W3045"] } });
    });
  });

  describe("console hosting", () => {
    test("serves the private bucket through origin access control, not an access identity", () => {
      template.resourceCountIs("AWS::CloudFront::OriginAccessControl", 1);
      template.resourceCountIs("AWS::CloudFront::CloudFrontOriginAccessIdentity", 0);
      template.hasResourceProperties("AWS::CloudFront::OriginAccessControl", {
        OriginAccessControlConfig: Match.objectLike({ OriginAccessControlOriginType: "s3", SigningBehavior: "always", SigningProtocol: "sigv4" }),
      });
    });

    test("every bucket blocks public access and refuses plain HTTP", () => {
      const buckets = Object.values(template.findResources("AWS::S3::Bucket"));
      expect(buckets.length).toBeGreaterThanOrEqual(3);
      buckets.forEach((bucket) =>
        expect(bucket.Properties.PublicAccessBlockConfiguration).toEqual({
          BlockPublicAcls: true, BlockPublicPolicy: true, IgnorePublicAcls: true, RestrictPublicBuckets: true,
        })
      );
      template.hasResourceProperties("AWS::S3::BucketPolicy", {
        PolicyDocument: { Statement: Match.arrayWith([Match.objectLike({ Effect: "Deny", Condition: { Bool: { "aws:SecureTransport": "false" } } })]) },
      });
    });

    test("security headers: HSTS, nosniff, no framing, referrer policy and a CSP with frame-ancestors none", () => {
      template.hasResourceProperties("AWS::CloudFront::ResponseHeadersPolicy", {
        ResponseHeadersPolicyConfig: Match.objectLike({
          SecurityHeadersConfig: Match.objectLike({
            StrictTransportSecurity: { AccessControlMaxAgeSec: 63072000, IncludeSubdomains: true, Override: true },
            ContentTypeOptions: { Override: true },
            FrameOptions: { FrameOption: "DENY", Override: true },
            ReferrerPolicy: { ReferrerPolicy: "strict-origin-when-cross-origin", Override: true },
            ContentSecurityPolicy: Match.objectLike({ Override: true }),
          }),
        }),
      });
    });

    const cspOf = (policyConfigName: "SecurityHeaders" | "ConfigHeaders") => {
      const policies = template.findResources("AWS::CloudFront::ResponseHeadersPolicy");
      const key = Object.keys(policies).find((logicalId) => logicalId.includes(policyConfigName));
      if (!key) throw new Error(`no ${policyConfigName} policy`);
      return policies[key].Properties.ResponseHeadersPolicyConfig.SecurityHeadersConfig.ContentSecurityPolicy.ContentSecurityPolicy;
    };

    test("the CSP allows the console, this stack's API origin and the Cognito hosted UI, and nothing else", () => {
      const csp = cspOf("SecurityHeaders");
      const flat = JSON.stringify(csp);
      expect(flat).toContain("frame-ancestors 'none'");
      expect(flat).toContain("default-src 'self'");
      expect(flat).toContain("object-src 'none'");
      expect(flat).not.toContain("script-src 'self' 'unsafe-inline'");
      expect(flat).not.toContain("'unsafe-eval'");
      // No wildcard host anywhere: connect-src names the REST API of this stack and the hosted UI domain exactly.
      expect(flat).not.toContain("*");
      const joined = csp["Fn::Join"][1] as unknown[];
      const connectIndex = joined.findIndex((part) => typeof part === "string" && part.includes("connect-src 'self' https://"));
      expect(connectIndex).toBeGreaterThanOrEqual(0);
      expect(joined[connectIndex + 1]).toEqual({ Ref: expect.stringMatching(/^QuotaAgentAgentApi/) });
      expect(joined[connectIndex + 2]).toContain(".execute-api.");
      expect(joined[connectIndex + 3]).toEqual({ Ref: "AWS::Region" });
      expect(flat).toContain("amazoncognito.com");
    });

    test("config.json is served with no CloudFront cache and Cache-Control: no-store", () => {
      const distribution = Object.values(template.findResources("AWS::CloudFront::Distribution"))[0].Properties.DistributionConfig;
      expect(distribution.CacheBehaviors).toHaveLength(1);
      const behavior = distribution.CacheBehaviors[0];
      expect(behavior.PathPattern).toBe("config.json");
      // 4135ea2d-... is the managed CachingDisabled policy.
      expect(behavior.CachePolicyId).toBe("4135ea2d-6df8-44a3-9df3-4b5a84be39ad");
      expect(behavior.ViewerProtocolPolicy).toBe("redirect-to-https");
      template.hasResourceProperties("AWS::CloudFront::ResponseHeadersPolicy", {
        ResponseHeadersPolicyConfig: Match.objectLike({
          CustomHeadersConfig: { Items: [{ Header: "Cache-Control", Value: "no-store", Override: true }] },
          SecurityHeadersConfig: Match.objectLike({ ContentSecurityPolicy: Match.objectLike({ Override: true }) }),
        }),
      });
      // The default behavior keeps the optimized cache for the hashed build files.
      expect(distribution.DefaultCacheBehavior.CachePolicyId).not.toBe(behavior.CachePolicyId);
    });

    test("the CSP allows the inline script of the build by hash and not the external one", () => {
      const csp = JSON.stringify(cspOf("SecurityHeaders"));
      const hash = createHash("sha256").update(INLINE_SCRIPT).digest("base64");
      expect(csp).toContain(`'sha256-${hash}'`);
      expect(csp.match(/sha256-/g)).toHaveLength(1);
    });

    test("the distribution redirects to HTTPS, applies the headers, logs and answers unknown paths with the app", () => {
      template.hasResourceProperties("AWS::CloudFront::Distribution", {
        DistributionConfig: Match.objectLike({
          DefaultRootObject: "index.html",
          DefaultCacheBehavior: Match.objectLike({ ViewerProtocolPolicy: "redirect-to-https", ResponseHeadersPolicyId: Match.anyValue() }),
          CustomErrorResponses: [
            Match.objectLike({ ErrorCode: 403, ResponseCode: 200, ResponsePagePath: "/index.html" }),
            Match.objectLike({ ErrorCode: 404, ResponseCode: 200, ResponsePagePath: "/index.html" }),
          ],
          Logging: Match.objectLike({ Prefix: "cloudfront/" }),
        }),
      });
    });

    test("the access logs bucket expires logs", () => {
      template.hasResourceProperties("AWS::S3::Bucket", {
        LifecycleConfiguration: { Rules: Match.arrayWith([Match.objectLike({ ExpirationInDays: 90, Status: "Enabled" })]) },
        OwnershipControls: { Rules: [{ ObjectOwnership: "ObjectWriter" }] },
      });
    });

    test("writes config.json (API endpoint, Cognito domain and client id) into the frontend bucket", () => {
      const deployments = Object.values(template.findResources("Custom::CDKBucketDeployment")) as Array<{
        Properties: { SourceObjectKeys: unknown[]; SourceMarkers: Array<Record<string, unknown>> };
      }>;
      expect(deployments).toHaveLength(1);
      const props = deployments[0].Properties;
      expect(props.SourceObjectKeys).toHaveLength(2); // the React build and config.json
      const markers = props.SourceMarkers.flatMap((marker) => Object.values(marker));
      expect(markers).toHaveLength(3); // apiEndpoint, cognito.domain, cognito.clientId
      const serialized = JSON.stringify(markers);
      expect(serialized).toContain("execute-api");
      expect(serialized).toContain("amazoncognito.com");
      expect(serialized).toContain("UserPoolWebClient");
    });
  });

  describe("outputs and parameters", () => {
    test("exposes what a person needs to use and operate the deployment", () => {
      const outputs = Object.keys(template.toJSON().Outputs ?? {});
      expect(outputs).toEqual(
        expect.arrayContaining([
          "FrontendUrl", "ApiEndpoint", "UserPoolId", "UserPoolClientId", "CognitoDomain", "AgentFunctionName", "AuditTableName", "StateTableName",
          "AuditArchiveBucketName", "AlertTopicArn", "GuardrailVersion", "AgentRoleArn", "ScannerRoleArn", "SpokeTemplate", "SpokeDeployCommand",
        ])
      );
    });

    test("the spoke deploy command names both hub roles and the template path", () => {
      const output = template.toJSON().Outputs.SpokeDeployCommand.Value;
      const text = JSON.stringify(output);
      expect(text).toContain("spoke/multi-account-quota-agent-spoke.template.yaml");
      expect(text).toContain("HubAgentRoleArn=");
      expect(text).toContain("HubScannerRoleArn=");
      expect(text).toContain("CAPABILITY_NAMED_IAM");
    });

    test("every user-facing parameter exists with its default", () => {
      const parameters = template.toJSON().Parameters;
      expect(parameters).toMatchObject({
        AlertEmail: { Default: "" },
        MfaMode: { Default: "OPTIONAL" },
        RetainAuditData: { Default: "Yes" },
        AuditRetentionDays: { Default: 400 },
        AuditLockMode: { Default: "GOVERNANCE" },
        InputUsdPerMillion: { Default: 0 },
        OutputUsdPerMillion: { Default: 0 },
        ModelId: { Default: "global.anthropic.claude-sonnet-4-6" },
        ProactiveModelId: { Default: "" },
        BedrockHourlyUsdThreshold: { Default: 10 },
        MonthlyBudgetUsd: { Default: 150 },
        AgentReservedConcurrency: { Default: 10 },
        LogRetentionDays: { Default: "30" },
        FleetScanEnabled: { Default: "true" },
        FleetScanSchedule: { Default: "rate(3 hours)" },
        AllowedSpokeAccountIds: { Default: "" },
        AllowedOrganizationIds: { Default: "" },
        OrgSyncSchedule: { Default: "rate(1 day)" },
        Plugins: { Type: "String" },
        AllowQuotaIncrease: { Default: "false" },
      });
    });

    test("every parameter is used: cfn-lint's unused-parameter check (W2001) is not ignored", () => {
      const json = template.toJSON();
      const ignored: string[] = json.Metadata["cfn-lint"].config.ignore_checks;
      expect(ignored).not.toContain("W2001");
      const { Parameters: parameters, ...rest } = json;
      const body = JSON.stringify(rest);
      const used = (name: string) => body.includes(`{"Ref":"${name}"}`) || body.includes("${" + name + "}") || body.includes(`"${name}"`);
      expect(Object.keys(parameters).filter((name) => !used(name))).toEqual([]);
    });

    test("the alert e-mail address must look like an address or be empty", () => {
      const pattern = new RegExp(template.toJSON().Parameters.AlertEmail.AllowedPattern);
      expect(pattern.test("")).toBe(true);
      expect(pattern.test("ops@example.com")).toBe(true);
      expect(pattern.test("not-an-address")).toBe(false);
    });

    test("the log retention parameter only allows values CloudWatch accepts", () => {
      const allowed = template.toJSON().Parameters.LogRetentionDays.AllowedValues as string[];
      expect(allowed).toEqual(expect.arrayContaining(["30", "400"]));
      expect(allowed).not.toContain("31");
    });
  });

  // scripts/pricing.json prices the resources counted here. If this test fails, the fixed cost model is out of date:
  // recount, edit the `fixed` section of scripts/pricing.json and docs/COST_ESTIMATE.md, and run scripts/measure_cost.py --print-fixed.
  describe("the fixed cost model in scripts/pricing.json describes this template", () => {
    const pricing = JSON.parse(fs.readFileSync(path.join(__dirname, "../../../scripts/pricing.json"), "utf-8"));
    const counts = pricing.fixed.template_counts as Record<string, number>;
    const resources = () => Object.values(template.toJSON().Resources as Record<string, { Type: string; Properties: Record<string, any> }>);
    const ofType = (type: string) => resources().filter((resource) => resource.Type === type);
    const alarmMetrics = () =>
      ofType("AWS::CloudWatch::Alarm").reduce(
        (sum, alarm) => sum + (alarm.Properties.Metrics ? (alarm.Properties.Metrics as Array<{ MetricStat?: unknown }>).filter((m) => m.MetricStat).length : 1),
        0
      );

    test("billable resource counts equal the counts the price table was built from", () => {
      expect({
        kms_keys: ofType("AWS::KMS::Key").length,
        cloudwatch_alarms: ofType("AWS::CloudWatch::Alarm").length,
        cloudwatch_alarm_metrics: alarmMetrics(),
        cloudwatch_dashboards: ofType("AWS::CloudWatch::Dashboard").length,
        waf_web_acls: ofType("AWS::WAFv2::WebACL").length,
        waf_rules: ofType("AWS::WAFv2::WebACL").reduce((sum, acl) => sum + acl.Properties.Rules.length, 0),
        budgets: ofType("AWS::Budgets::Budget").length,
        dynamodb_tables: ofType("AWS::DynamoDB::Table").length,
        s3_buckets: ofType("AWS::S3::Bucket").length,
        sqs_queues: ofType("AWS::SQS::Queue").length,
        sns_topics: ofType("AWS::SNS::Topic").length,
        log_groups: ofType("AWS::Logs::LogGroup").length,
        api_gateway_methods: ofType("AWS::ApiGateway::Method").length,
      }).toEqual({
        kms_keys: counts.kms_keys,
        cloudwatch_alarms: counts.cloudwatch_alarms,
        cloudwatch_alarm_metrics: counts.cloudwatch_alarm_metrics,
        cloudwatch_dashboards: counts.cloudwatch_dashboards,
        waf_web_acls: counts.waf_web_acls,
        waf_rules: counts.waf_rules,
        budgets: counts.budgets,
        dynamodb_tables: counts.dynamodb_tables,
        s3_buckets: counts.s3_buckets,
        sqs_queues: counts.sqs_queues,
        sns_topics: counts.sns_topics,
        log_groups: counts.log_groups,
        api_gateway_methods: counts.api_gateway_methods,
      });
    });

    test("the fleet scan lines are priced at the FleetScanSchedule default of the stack", () => {
      expect(template.toJSON().Parameters.FleetScanSchedule.Default).toBe(pricing.fixed.schedule.fleet_scan_schedule);
      expect(pricing.fixed.schedule.fleet_scan_schedule).toBe("rate(3 hours)");
    });

    test("no API Gateway method publishes billed detailed metrics", () => {
      const [stage] = ofType("AWS::ApiGateway::Stage");
      const detailed = (stage.Properties.MethodSettings as Array<{ MetricsEnabled?: boolean }>).some((setting) => setting.MetricsEnabled === true);
      const series = detailed ? 5 * ofType("AWS::ApiGateway::Method").length : 0;
      expect(series).toBe(counts.api_gateway_detailed_metric_series);
    });

    test("the dashboard stays under 50 metrics, the size the 3 USD price covers", () => {
      const [dashboard] = ofType("AWS::CloudWatch::Dashboard");
      const body = JSON.stringify(dashboard.Properties.DashboardBody);
      // Every metric row starts with its namespace in the widget JSON: [\"AWS/...\" or [\"QuotaMonitor/Agent\".
      const rows = (body.match(/\[\\"(AWS|QuotaMonitor)\//g) ?? []).length;
      expect(rows).toBeGreaterThan(0);
      expect(rows).toBeLessThan(50);
    });
  });

  describe("no leftovers from the unwired upstream hub", () => {
    test("has no self poller, event bus, summary table or inline Lambda code", () => {
      expect(JSON.stringify(template.toJSON())).not.toMatch(/SelfPoller|QuotaMonitorBus|QMTable|ProactiveAnalysisRule/);
      template.resourceCountIs("AWS::Events::EventBus", 0);
      template.resourceCountIs("AWS::DynamoDB::Table", 2);
    });

    test("does not depend on the Quota Monitor utilities layer", () => {
      // The only layer left is the AWS CLI layer that CDK's BucketDeployment adds for itself.
      const layers = Object.keys(template.findResources("AWS::Lambda::LayerVersion"));
      expect(layers.every((id) => id.startsWith("FrontendDeployAwsCliLayer"))).toBe(true);
    });
  });
});
