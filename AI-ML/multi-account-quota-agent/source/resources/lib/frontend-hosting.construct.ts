// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import {
  aws_cloudfront as cloudfront,
  aws_cloudfront_origins as origins,
  aws_s3 as s3,
  aws_s3_deployment as s3deploy,
  Duration,
  Lazy,
  RemovalPolicy,
} from "aws-cdk-lib";
import { createHash } from "crypto";
import * as fs from "fs";
import * as path from "path";
import { Construct } from "constructs";

export interface FrontendHostingProps {
  /** Directory of the React build; its inline scripts are allow-listed in the CSP by hash. */
  buildDir: string;
  /** Host name of the Cognito hosted UI the console redirects to for sign-in. */
  cognitoHostedUiHost: string;
}

/** sha256 source hashes of the inline scripts in index.html, so the CSP can allow them without 'unsafe-inline'. */
export function inlineScriptHashes(buildDir: string): string[] {
  const indexFile = path.join(buildDir, "index.html");
  if (!fs.existsSync(indexFile)) {
    return [];
  }
  const html = fs.readFileSync(indexFile, "utf-8");
  const inlineScripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)].map((match) => match[1]);
  return inlineScripts
    .filter((source) => source.trim().length > 0)
    .map((source) => `'sha256-${createHash("sha256").update(source).digest("base64")}'`);
}

/** The runtime configuration of the console: the browser must never serve a stale copy of it. */
export const CONFIG_PATH = "/config.json";

/**
 * Private S3 bucket behind a CloudFront distribution that reaches it through origin access control.
 *
 * The response headers policy pins the browser to the origins the console needs: itself, the Cognito hosted UI and
 * the API origin, nothing else. The API origin is only known once the API exists, and the API needs the address of
 * this distribution for CORS, so the stack passes it in with allowApiOrigin() after creating the API (the policy
 * refers to the REST API id only, which does not depend on the distribution).
 */
export class FrontendHosting extends Construct {
  public readonly bucket: s3.Bucket;
  public readonly accessLogsBucket: s3.Bucket;
  public readonly distribution: cloudfront.Distribution;
  private apiOrigin?: string;

  constructor(scope: Construct, id: string, props: FrontendHostingProps) {
    super(scope, id);

    this.accessLogsBucket = new s3.Bucket(this, "AccessLogsBucket", {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      versioned: true,
      // CloudFront standard logging delivers with ACLs, which needs the bucket owner to accept them.
      objectOwnership: s3.ObjectOwnership.OBJECT_WRITER,
      lifecycleRules: [
        {
          expiration: Duration.days(90),
          noncurrentVersionExpiration: Duration.days(7),
          abortIncompleteMultipartUploadAfter: Duration.days(7),
        },
      ],
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    this.bucket = new s3.Bucket(this, "SiteBucket", {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      versioned: true,
      serverAccessLogsBucket: this.accessLogsBucket,
      serverAccessLogsPrefix: "site-bucket/",
      lifecycleRules: [{ noncurrentVersionExpiration: Duration.days(30) }],
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    const scriptSources = ["'self'", ...inlineScriptHashes(props.buildDir)];
    const contentSecurityPolicy = Lazy.string({
      produce: () => {
        if (!this.apiOrigin) {
          throw new Error("FrontendHosting.allowApiOrigin() must be called before the stack is synthesized");
        }
        return [
          "default-src 'self'",
          `script-src ${scriptSources.join(" ")}`,
          "style-src 'self' 'unsafe-inline'",
          "img-src 'self' data:",
          "font-src 'self' data:",
          `connect-src 'self' ${this.apiOrigin} https://${props.cognitoHostedUiHost}`,
          "frame-ancestors 'none'",
          "base-uri 'self'",
          "form-action 'self'",
          "object-src 'none'",
        ].join("; ");
      },
    });

    const securityHeadersBehavior: cloudfront.ResponseSecurityHeadersBehavior = {
      strictTransportSecurity: { accessControlMaxAge: Duration.days(730), includeSubdomains: true, override: true },
      contentTypeOptions: { override: true },
      frameOptions: { frameOption: cloudfront.HeadersFrameOption.DENY, override: true },
      referrerPolicy: { referrerPolicy: cloudfront.HeadersReferrerPolicy.STRICT_ORIGIN_WHEN_CROSS_ORIGIN, override: true },
      contentSecurityPolicy: { contentSecurityPolicy, override: true },
    };
    const responseHeadersPolicy = new cloudfront.ResponseHeadersPolicy(this, "SecurityHeaders", {
      comment: "Multi-Account Quota Agent console security headers",
      securityHeadersBehavior,
    });
    const configHeadersPolicy = new cloudfront.ResponseHeadersPolicy(this, "ConfigHeaders", {
      comment: "Multi-Account Quota Agent console security headers and no-store for config.json",
      securityHeadersBehavior,
      customHeadersBehavior: { customHeaders: [{ header: "Cache-Control", value: "no-store", override: true }] },
    });
    const bucketOrigin = origins.S3BucketOrigin.withOriginAccessControl(this.bucket);

    this.distribution = new cloudfront.Distribution(this, "Distribution", {
      defaultBehavior: {
        origin: bucketOrigin,
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
        responseHeadersPolicy,
      },
      // The sign-in settings and the API address change with every deployment: no CloudFront cache, no browser cache.
      additionalBehaviors: {
        [CONFIG_PATH.slice(1)]: {
          origin: bucketOrigin,
          viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
          cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
          responseHeadersPolicy: configHeadersPolicy,
        },
      },
      defaultRootObject: "index.html",
      // Single-page app: unknown paths (S3 answers 403 for them when the bucket has no list permission) load the app.
      errorResponses: [
        { httpStatus: 403, responseHttpStatus: 200, responsePagePath: "/index.html", ttl: Duration.seconds(10) },
        { httpStatus: 404, responseHttpStatus: 200, responsePagePath: "/index.html", ttl: Duration.seconds(10) },
      ],
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
      comment: "Multi-Account Quota Agent console",
      enableLogging: true,
      logBucket: this.accessLogsBucket,
      logFilePrefix: "cloudfront/",
    });
  }

  /** The one API origin (scheme and host) the console may call; everything else stays blocked by the CSP. */
  allowApiOrigin(origin: string): void {
    this.apiOrigin = origin;
  }

  /** Publishes the React build plus the generated config.json and invalidates the cache. */
  deploy(buildDir: string, config: unknown): s3deploy.BucketDeployment {
    return new s3deploy.BucketDeployment(this, "Deploy", {
      sources: [s3deploy.Source.asset(buildDir), s3deploy.Source.jsonData("config.json", config)],
      destinationBucket: this.bucket,
      distribution: this.distribution,
      distributionPaths: ["/*"],
    });
  }
}
