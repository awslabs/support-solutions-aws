#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build build/mcp-bundle/: arm64 Python 3.12 dependencies plus this package, for AgentCore Runtime direct code deployment.

Nothing here is committed: the bundle is produced at deploy time. Requires `uv` (https://docs.astral.sh/uv/).
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT = os.path.join(ROOT, "build", "mcp-bundle")
ENTRY = '''# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AgentCore Runtime entry point: serve MCP over streamable HTTP on 0.0.0.0:8000 (path /mcp)."""
from tal_advisor.mcp_server.server import main

if __name__ == "__main__":
    main(["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"])
'''


def main() -> int:
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    subprocess.run(["uv", "pip", "install", "-q", "--target", OUT, "--python-platform", "aarch64-manylinux2014", "--python-version", "3.12",
                    "--only-binary", ":all:", "-r", os.path.join(ROOT, "requirements-mcp.txt")], check=True)
    shutil.copytree(os.path.join(ROOT, "src", "tal_advisor"), os.path.join(OUT, "tal_advisor"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for junk in ("bin",):
        shutil.rmtree(os.path.join(OUT, junk), ignore_errors=True)
    with open(os.path.join(OUT, "main.py"), "w") as f:
        f.write(ENTRY)
    for d, _, files in os.walk(OUT):               # readable by the runtime user
        os.chmod(d, 0o755)
        for name in files:
            os.chmod(os.path.join(d, name), 0o644)
    size = sum(os.path.getsize(os.path.join(d, n)) for d, _, fs in os.walk(OUT) for n in fs) / 1e6
    print(f"built {OUT} ({size:.0f} MB uncompressed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
