# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build a self-contained spoke package for accounts that cannot run the CDK (or are outside your AWS Organization).

    python scripts/package_spoke.py --prefix <PREFIX> --hub-bus-arn <HUB_BUS_ARN> [--out dist/spoke] [-c key=value ...]

Writes ``template.json`` (CloudFormation, no assets), ``code.zip``, ``install.sh`` and ``INSTALL.md``. Copy the folder to the target
account's administrator; they need only the AWS CLI. Generating the package needs Node.js (for ``npx aws-cdk@2 synth``)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from tal_advisor_cdk.settings import parse_bus_arn  # noqa: E402

# exactly what the spoke Lambda imports (kept in step with the CDK asset by tests/unit/test_spoke_package.py)
CODE_FILES = ["tal_advisor/__init__.py", "tal_advisor/spoke/__init__.py", "tal_advisor/spoke/model.py", "tal_advisor/spoke/discovery.py",
              "tal_advisor/spoke/reconcile.py", "tal_advisor/spoke/handler.py"]

INSTALL_MD = """# Install the Troubleshooting Advisor for LLM Inference spoke

This package watches the Amazon Bedrock workloads of **one AWS account and Region** and reports to the Troubleshooting Advisor for LLM Inference hub
(`{hub_bus_arn}`). It creates CloudWatch alarms, forwards alarm events to the hub, and a read-only role the hub uses to diagnose.
It never changes your application.

**You need:** the AWS CLI, credentials for the target account with permission to create IAM roles, Lambda functions, EventBridge
rules, SQS queues and CloudWatch alarms, and an S3 bucket (the script creates a private one).

```bash
./install.sh --region <REGION> [--profile <PROFILE>]      # repeat for each Region that has workloads
./install.sh --region <REGION> --uninstall                # removes the stack and the alarms it created
```

**Before or after installing, tell the hub about this account.** In the hub deployment, add the account id and redeploy the hub:
`-c spoke_accounts=<ACCOUNT_ID>[,<ACCOUNT_ID>...]` (or `-c org_id=<ORGANIZATION_ID>` for a whole organization).

What gets created: stack `{prefix}-spoke` (Lambda `{prefix}-reconciler`, an EventBridge rule that forwards alarm events,
a schedule, role `{prefix}-reader-<REGION>`, a dead-letter queue) and the alarms `{prefix}-*`.

Options (set when this package was generated): auto discovery is {auto}; models always watched: {models}.
To change them, ask the hub operator for a new package.
"""


def build_zip(path: str) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in CODE_FILES:
            z.write(os.path.join(ROOT, "src", rel), rel)


def synth(out: str, ctx: dict) -> str:
    args = ["npx", "--yes", "aws-cdk@2", "synth", "-q", "-o", out] + [x for k, v in ctx.items() for x in ("-c", f"{k}={v}")]
    # Build-time only (not shipped): argument list, no shell; the only variable parts are -c context values the operator passes on their own machine.
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
    if r.returncode:
        sys.exit(f"cdk synth failed:\n{r.stdout}\n{r.stderr}")
    return os.path.join(out, f"{ctx['prefix']}-spoke.template.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--hub-bus-arn", required=True)
    ap.add_argument("--out", default=os.path.join(ROOT, "dist", "spoke"))
    ap.add_argument("-c", "--context", action="append", default=[], help="extra CDK context, key=value (for example auto_discover=false, model_ids=a,b)")
    a = ap.parse_args(argv)
    parse_bus_arn(a.hub_bus_arn)
    extra = dict(c.split("=", 1) for c in a.context)
    ctx = {"deploy": "spoke", "standalone": "true", "prefix": a.prefix, "hub_bus_arn": a.hub_bus_arn, **extra}
    os.makedirs(a.out, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(synth(os.path.join(tmp, "cdk.out"), ctx), os.path.join(a.out, "template.json"))
    build_zip(os.path.join(a.out, "code.zip"))
    with open(os.path.join(ROOT, "scripts", "install_spoke.sh")) as f:
        script = f.read().replace("@PREFIX@", a.prefix)
    dest = os.path.join(a.out, "install.sh")
    with open(dest, "w") as f:
        f.write(script)
    os.chmod(dest, 0o755)
    with open(os.path.join(a.out, "INSTALL.md"), "w") as f:
        f.write(INSTALL_MD.format(prefix=a.prefix, hub_bus_arn=a.hub_bus_arn, auto=extra.get("auto_discover", "true"), models=extra.get("model_ids") or "none"))
    t = json.load(open(os.path.join(a.out, "template.json")))
    print(f"Package written to {a.out}: template.json ({len(t['Resources'])} resources), code.zip, install.sh, INSTALL.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
