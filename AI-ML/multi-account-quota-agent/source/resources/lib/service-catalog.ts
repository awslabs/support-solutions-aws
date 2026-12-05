// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import * as fs from "fs";
import * as path from "path";
import { AGENT_SOURCE_DIR } from "./python-bundling";

export const CATALOG_FILE = path.join(AGENT_SOURCE_DIR, "src", "catalog", "services.json");

/** Used only when the catalog file is not part of the checkout. */
export const FALLBACK_SCAN_SERVICES = [
  "ec2", "vpc", "ebs", "elasticloadbalancing", "rds", "lambda", "dynamodb", "cloudformation", "ecs", "eks", "sagemaker", "bedrock",
  "apigateway", "kinesis", "sqs", "sns", "states", "es", "elasticache", "route53", "logs", "kms", "secretsmanager",
];

interface CatalogEntry {
  code: string;
  default?: boolean;
}

/**
 * Service codes the fleet scan and the pipeline cover by default, taken from src/catalog/services.json.
 *
 * The file is a list of entries or an object holding that list under "services". A missing file falls back to the
 * built-in list; a file that exists but cannot be read is an error so a broken catalog never ships silently.
 */
export function readDefaultScanServices(catalogFile: string = CATALOG_FILE): string[] {
  if (!fs.existsSync(catalogFile)) {
    return FALLBACK_SCAN_SERVICES;
  }
  const parsed: unknown = JSON.parse(fs.readFileSync(catalogFile, "utf-8"));
  const entries = Array.isArray(parsed) ? parsed : (parsed as { services?: unknown }).services;
  if (!Array.isArray(entries)) {
    throw new Error(`${catalogFile} must contain a list of services or an object with a "services" list`);
  }
  const codes = (entries as CatalogEntry[]).filter((entry) => entry.default === true).map((entry) => entry.code);
  if (codes.length === 0) {
    throw new Error(`${catalogFile} marks no service as default`);
  }
  return codes;
}
