// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { App, Stack, aws_lambda as lambda } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { spawnSync } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { AGENT_SOURCE_DIR, CommandResult, CommandRunner, LocalPythonBundling, agentCode } from "../lib/python-bundling";

const ALIAS_SHIM = path.join(__dirname, "../bundling/src-alias/__init__.py");
const tempDir = (prefix: string) => fs.mkdtempSync(path.join(os.tmpdir(), prefix));

/** A source tree shaped like quotaAgent: requirements.txt and a src/ folder. */
function fakeSource(): string {
  const root = tempDir("qs-source-");
  fs.writeFileSync(path.join(root, "requirements.txt"), "boto3\n");
  fs.mkdirSync(path.join(root, "src", "audit", "__pycache__"), { recursive: true });
  fs.writeFileSync(path.join(root, "src", "lambda_handler.py"), "def handler(event, context):\n    return {}\n");
  fs.writeFileSync(path.join(root, "src", "audit", "exporter.py"), "def handler(event, context):\n    return {}\n");
  fs.writeFileSync(path.join(root, "src", "audit", "__pycache__", "exporter.cpython-312.pyc"), "binary");
  fs.writeFileSync(path.join(root, "src", "stray.pyc"), "binary");
  return root;
}

describe("LocalPythonBundling", () => {
  let stderr: jest.SpyInstance;

  beforeEach(() => {
    stderr = jest.spyOn(process.stderr, "write").mockImplementation(() => true);
  });
  afterEach(() => stderr.mockRestore());

  const succeeding = (calls: Array<{ command: string; args: string[]; cwd: string }>): CommandRunner => (command, args, cwd): CommandResult => {
    calls.push({ command, args, cwd });
    return { status: 0, stderr: "" };
  };

  test("installs Linux wheels for the Lambda runtime with pinned constraints and no cache", () => {
    const source = fakeSource();
    const calls: Array<{ command: string; args: string[]; cwd: string }> = [];
    new LocalPythonBundling(source, succeeding(calls), "python3").tryBundle(tempDir("qs-out-"));

    expect(calls).toHaveLength(1);
    const { command, args, cwd } = calls[0];
    expect(command).toBe("python3");
    expect(cwd).toBe(source);
    expect(args.slice(0, 3)).toEqual(["-m", "pip", "install"]);
    expect(args).toEqual(expect.arrayContaining(["--only-binary=:all:", "--no-cache-dir", "--no-compile", "--implementation", "cp"]));
    expect(args[args.indexOf("--python-version") + 1]).toBe("3.12");
    const platforms = args.flatMap((arg, index) => (arg === "--platform" ? [args[index + 1]] : []));
    expect(platforms).toEqual(["manylinux2014_x86_64", "manylinux_2_28_x86_64"]);
    expect(args[args.indexOf("-r") + 1]).toBe(path.join(source, "requirements.txt"));
    expect(args[args.indexOf("-c") + 1]).toMatch(/bundling[\\/]constraints\.txt$/);
    expect(fs.existsSync(args[args.indexOf("-c") + 1])).toBe(true);
  });

  test("installs into the output directory and lays the sources next to the dependencies", () => {
    const source = fakeSource();
    const output = tempDir("qs-out-");
    const calls: Array<{ command: string; args: string[]; cwd: string }> = [];
    expect(new LocalPythonBundling(source, succeeding(calls), "python3").tryBundle(output)).toBe(true);

    expect(calls[0].args[calls[0].args.indexOf("--target") + 1]).toBe(output);
    expect(fs.existsSync(path.join(output, "lambda_handler.py"))).toBe(true);
    expect(fs.existsSync(path.join(output, "audit", "exporter.py"))).toBe(true);
  });

  test("leaves bytecode caches out of the bundle", () => {
    const output = tempDir("qs-out-");
    new LocalPythonBundling(fakeSource(), succeeding([]), "python3").tryBundle(output);
    expect(fs.existsSync(path.join(output, "audit", "__pycache__"))).toBe(false);
    expect(fs.existsSync(path.join(output, "stray.pyc"))).toBe(false);
  });

  test("adds the src alias package so src.<module> handlers resolve", () => {
    const output = tempDir("qs-out-");
    new LocalPythonBundling(fakeSource(), succeeding([]), "python3").tryBundle(output);
    expect(fs.readFileSync(path.join(output, "src", "__init__.py"), "utf-8")).toBe(fs.readFileSync(ALIAS_SHIM, "utf-8"));
  });

  test("returns false and explains when pip fails, so CDK falls back to Docker", () => {
    const output = tempDir("qs-out-");
    const failing: CommandRunner = () => ({ status: 1, stderr: "ERROR: No matching distribution found for strands-agents" });
    expect(new LocalPythonBundling(fakeSource(), failing, "python3").tryBundle(output)).toBe(false);
    expect(fs.readdirSync(output)).toEqual([]);
    expect(stderr).toHaveBeenCalledWith(expect.stringContaining("falling back to Docker"));
    expect(stderr).toHaveBeenCalledWith(expect.stringContaining("No matching distribution"));
  });

  test("returns false when Python cannot be started at all", () => {
    const missing: CommandRunner = () => ({ status: null, stderr: "Error: spawn python3 ENOENT" });
    expect(new LocalPythonBundling(fakeSource(), missing, "python3").tryBundle(tempDir("qs-out-"))).toBe(false);
    expect(stderr).toHaveBeenCalledWith(expect.stringContaining("ENOENT"));
  });

  test("returns false when the sources cannot be copied", () => {
    const sourceWithoutSrc = tempDir("qs-source-");
    expect(new LocalPythonBundling(sourceWithoutSrc, succeeding([]), "python3").tryBundle(tempDir("qs-out-"))).toBe(false);
    expect(stderr).toHaveBeenCalledWith(expect.stringContaining("could not copy the sources"));
  });

  test("the constraints file pins every package, including the Strands version of the agent requirements", () => {
    const lines = fs
      .readFileSync(path.join(__dirname, "../bundling/constraints.txt"), "utf-8")
      .split("\n")
      .filter((line) => line && !line.startsWith("#"));
    expect(lines.length).toBeGreaterThan(20);
    lines.forEach((line) => expect(line).toMatch(/^[A-Za-z0-9_.-]+==[A-Za-z0-9_.!+-]+$/));
    expect(lines).toContain("strands-agents==1.48.0");
  });
});

describe("src alias package", () => {
  /** Runs Python against a bundle that has audit/exporter.py and context.py at its root plus the shim as src/. */
  function runInBundle(code: string): { status: number | null; stdout: string; stderr: string } {
    const bundle = tempDir("qs-shim-");
    fs.mkdirSync(path.join(bundle, "audit"));
    fs.mkdirSync(path.join(bundle, "src"));
    fs.copyFileSync(ALIAS_SHIM, path.join(bundle, "src", "__init__.py"));
    fs.writeFileSync(path.join(bundle, "audit", "__init__.py"), "");
    fs.writeFileSync(path.join(bundle, "audit", "exporter.py"), "STATE = {'calls': 0}\ndef handler(event, context):\n    STATE['calls'] += 1\n    return STATE['calls']\n");
    fs.writeFileSync(path.join(bundle, "context.py"), "VALUE = 7\n");
    const result = spawnSync(process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON ?? "python3", ["-c", code], { cwd: bundle, encoding: "utf-8" });
    return { status: result.status, stdout: result.stdout.trim(), stderr: result.stderr };
  }

  test("a handler imported with the src prefix is the same module object as the bare import", () => {
    const result = runInBundle(
      "import src.audit.exporter as a, audit.exporter as b, src.context as c1, context as c2\n" +
        "print(a is b, c1 is c2, a.handler(1, 2), b.handler(1, 2))"
    );
    expect(result.stderr).toBe("");
    expect(result.stdout).toBe("True True 1 2");
  });

  test("the module keeps its real name and spec after being imported through the alias", () => {
    const result = runInBundle("import src.audit.exporter as a\nprint(a.__name__, a.__spec__.name)");
    expect(result.stdout).toBe("audit.exporter audit.exporter");
  });

  test("a module that does not exist still raises ImportError", () => {
    const result = runInBundle("try:\n    import src.nothere\nexcept ImportError as error:\n    print('ImportError', error.name)");
    expect(result.stdout).toBe("ImportError src.nothere");
  });
});

describe("agentCode", () => {
  let savedBundleDir: string | undefined;
  let savedPython: string | undefined;

  beforeEach(() => {
    savedBundleDir = process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    savedPython = process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON;
  });
  afterEach(() => {
    if (savedBundleDir === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = savedBundleDir;
    if (savedPython === undefined) delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON;
    else process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON = savedPython;
  });

  test("uses a pre-built directory as is when MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR is set", () => {
    const prebuilt = tempDir("qs-prebuilt-");
    fs.writeFileSync(path.join(prebuilt, "marker.py"), "x = 1\n");
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR = prebuilt;
    const app = new App();
    const stack = new Stack(app, "PrebuiltStack");
    new lambda.Function(stack, "Fn", { runtime: lambda.Runtime.PYTHON_3_12, handler: "marker.handler", code: agentCode() });
    const assembly = app.synth();
    const staged = fs.readdirSync(assembly.directory).filter((entry) => entry.startsWith("asset."));
    expect(staged).toHaveLength(1);
    expect(fs.existsSync(path.join(assembly.directory, staged[0], "marker.py"))).toBe(true);
  });

  test("without a pre-built directory it bundles locally (no Docker) and stages sources plus the alias package", () => {
    delete process.env.MULTI_ACCOUNT_QUOTA_AGENT_BUNDLE_DIR;
    // `true` accepts any arguments and exits 0, standing in for a pip run that needs no network.
    process.env.MULTI_ACCOUNT_QUOTA_AGENT_PYTHON = "/usr/bin/true";
    const app = new App();
    const stack = new Stack(app, "LocalBundleStack");
    new lambda.Function(stack, "Fn", { runtime: lambda.Runtime.PYTHON_3_12, handler: "lambda_handler.handler", code: agentCode() });
    const assembly = app.synth();
    const staged = fs.readdirSync(assembly.directory).filter((entry) => entry.startsWith("asset.") && !entry.endsWith("-building"));
    expect(staged).toHaveLength(1);
    const root = path.join(assembly.directory, staged[0]);
    expect(fs.existsSync(path.join(root, "lambda_handler.py"))).toBe(true);
    expect(fs.existsSync(path.join(root, "src", "__init__.py"))).toBe(true);
    expect(fs.existsSync(path.join(AGENT_SOURCE_DIR, "requirements.txt"))).toBe(true);
    expect(Template.fromStack(stack).findResources("AWS::Lambda::Function")).not.toEqual({});
  });
});

// A pin in requirements.txt that disagrees with a constraint makes pip fail ("ResolutionImpossible"), local bundling then
// falls back to Docker, and a machine without Docker cannot deploy. The constraints are the resolved set of the requirements.
describe("bundling constraints", () => {
  const pins = (file: string) =>
    new Map(
      fs
        .readFileSync(file, "utf-8")
        .split("\n")
        .map((line) => line.split("#")[0].trim())
        .map((line) => /^([A-Za-z0-9_.-]+)==([^\s;]+)/.exec(line))
        .filter((match): match is RegExpExecArray => match !== null)
        .map((match) => [match[1].toLowerCase().replace(/_/g, "-"), match[2]] as [string, string])
    );

  test("every exact pin in requirements.txt equals the version in constraints.txt", () => {
    const required = pins(path.join(AGENT_SOURCE_DIR, "requirements.txt"));
    const constrained = pins(path.join(__dirname, "../bundling/constraints.txt"));
    const conflicts = [...required].filter(([name, version]) => constrained.has(name) && constrained.get(name) !== version);
    expect(conflicts).toEqual([]);
  });

  test("constraints.txt pins every package exactly once", () => {
    const lines = fs
      .readFileSync(path.join(__dirname, "../bundling/constraints.txt"), "utf-8")
      .split("\n")
      .filter((line) => line.trim() && !line.startsWith("#"));
    const names = lines.map((line) => line.split("==")[0].toLowerCase());
    expect(lines.every((line) => /^[A-Za-z0-9_.-]+==\S+$/.test(line))).toBe(true);
    expect(new Set(names).size).toBe(names.length);
  });
});
