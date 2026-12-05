// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { AssetHashType, BundlingOptions, FileSystem, ILocalBundling, aws_lambda as lambda } from "aws-cdk-lib";
import { spawnSync } from "child_process";
import { createHash } from "crypto";
import * as fs from "fs";
import * as path from "path";

export const AGENT_SOURCE_DIR = path.join(__dirname, "../../lambda/services/quotaAgent");
const BUNDLING_DIR = path.join(__dirname, "../bundling");
const CONSTRAINTS_FILE = path.join(BUNDLING_DIR, "constraints.txt");
const SRC_ALIAS_FILE = path.join(BUNDLING_DIR, "src-alias", "__init__.py");

const SOURCE_EXCLUDES = ["tests", "**/__pycache__", "**/*.pyc", ".pytest_cache", ".venv", "*.md", "test_agent_manual.py"];

const LAMBDA_PLATFORMS = ["manylinux2014_x86_64", "manylinux_2_28_x86_64"];
const LAMBDA_PYTHON_VERSION = "3.12";

export interface CommandResult {
  status: number | null;
  stderr: string;
}
export type CommandRunner = (command: string, args: string[], cwd: string) => CommandResult;

const runWithSpawn: CommandRunner = (command, args, cwd) => {
  const result = spawnSync(command, args, { cwd, encoding: "utf-8", stdio: ["ignore", "inherit", "pipe"] });
  return { status: result.status, stderr: result.error ? String(result.error) : (result.stderr ?? "") };
};

/**
 * Builds the Python bundle on the deployer's machine without Docker.
 *
 * pip downloads Linux wheels for the Lambda runtime (manylinux, CPython 3.12) whatever the host platform is, so a
 * macOS or Windows laptop produces the same dependency set as the Docker image would. Returns false on any failure so
 * CDK falls back to the Docker bundling declared next to it.
 */
export class LocalPythonBundling implements ILocalBundling {
  constructor(
    private readonly sourceDir: string = AGENT_SOURCE_DIR,
    private readonly run: CommandRunner = runWithSpawn,
    private readonly python: string = process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON ?? "python3"
  ) {}

  tryBundle(outputDir: string): boolean {
    const pip = this.run(this.python, this.pipArgs(outputDir), this.sourceDir);
    if (pip.status !== 0) {
      process.stderr.write(`Local Python bundling failed, falling back to Docker: ${pip.stderr.trim().slice(-500)}\n`);
      return false;
    }
    try {
      this.copyApplicationCode(outputDir);
    } catch (error) {
      process.stderr.write(`Local Python bundling could not copy the sources, falling back to Docker: ${error}\n`);
      return false;
    }
    return true;
  }

  private pipArgs(outputDir: string): string[] {
    return [
      "-m",
      "pip",
      "install",
      ...LAMBDA_PLATFORMS.flatMap((platform) => ["--platform", platform]),
      "--implementation",
      "cp",
      "--python-version",
      LAMBDA_PYTHON_VERSION,
      "--only-binary=:all:",
      "--no-cache-dir",
      "--no-compile",
      "--disable-pip-version-check",
      "--target",
      outputDir,
      "-r",
      path.join(this.sourceDir, "requirements.txt"),
      "-c",
      CONSTRAINTS_FILE,
    ];
  }

  private copyApplicationCode(outputDir: string): void {
    const skip = (source: string) => !/(^|[\\/])(__pycache__)([\\/]|$)/.test(source) && !source.endsWith(".pyc");
    fs.cpSync(path.join(this.sourceDir, "src"), outputDir, { recursive: true, filter: skip });
    const aliasDir = path.join(outputDir, "src");
    fs.mkdirSync(aliasDir, { recursive: true });
    fs.copyFileSync(SRC_ALIAS_FILE, path.join(aliasDir, "__init__.py"));
  }
}

/** Same layout as the local bundling, for machines that have Docker and no suitable Python. */
function dockerBundling(): BundlingOptions {
  return {
    image: lambda.Runtime.PYTHON_3_12.bundlingImage,
    volumes: [{ hostPath: BUNDLING_DIR, containerPath: "/bundling" }],
    command: [
      "bash",
      "-c",
      [
        "pip install -r requirements.txt -c /bundling/constraints.txt -t /asset-output --no-cache-dir --no-compile",
        "cp -r src/. /asset-output/",
        "find /asset-output -name __pycache__ -prune -exec rm -rf {} +",
        "mkdir -p /asset-output/src",
        "cp /bundling/src-alias/__init__.py /asset-output/src/__init__.py",
      ].join(" && "),
    ],
  };
}

/** Hash of everything that ends up in the bundle, so the asset only changes when its contents do. */
function bundleHash(sourceDir: string): string {
  const hash = createHash("sha256");
  hash.update(FileSystem.fingerprint(sourceDir, { exclude: SOURCE_EXCLUDES }));
  for (const file of [CONSTRAINTS_FILE, SRC_ALIAS_FILE]) {
    hash.update(fs.readFileSync(file));
  }
  return hash.digest("hex");
}

/**
 * Lambda code for the agent, the audit exporter and the fleet scanner (the three differ only by handler).
 *
 * MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR points at a pre-built directory and skips bundling (used by tests and CI).
 */
export function agentCode(): lambda.Code {
  const prebuiltDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
  if (prebuiltDir) {
    return lambda.Code.fromAsset(prebuiltDir);
  }
  return lambda.Code.fromAsset(AGENT_SOURCE_DIR, {
    exclude: SOURCE_EXCLUDES,
    assetHashType: AssetHashType.CUSTOM,
    assetHash: bundleHash(AGENT_SOURCE_DIR),
    bundling: { ...dockerBundling(), local: new LocalPythonBundling() },
  });
}
