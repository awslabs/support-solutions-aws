# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""AWS console deep links used in reports and by the MCP server. Links open in the viewer's own console session."""
from __future__ import annotations


def _enc(s: str) -> str:
    """Console URL grammar: percent-encode every byte except [A-Za-z0-9-._], writing '*' instead of '%'."""
    return "".join(c if c.isalnum() and c.isascii() or c in "-._" else "".join("*%02X" % b for b in c.encode()) for c in s)


def _base(region: str) -> str:
    return f"https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}"


def dashboard(region: str, name: str) -> str:
    return f"{_base(region)}#dashboards/dashboard/{name}"


def log_group(region: str, group: str) -> str:
    return f"{_base(region)}#logsV2:log-groups/log-group/{group.replace('/', '$252F')}"


def insights(region: str, groups: list[str], query: str, seconds: int = 10800) -> str:
    src = "".join(f"~'{_enc(g)}" for g in groups)
    detail = f"~(end~0~start~-{seconds}~timeType~'RELATIVE~unit~'seconds~editorString~'{_enc(query)}~isLiveTail~false~source~({src}))"
    return f"{_base(region)}#logsV2:logs-insights$3FqueryDetail$3D{detail}"


def alarm(region: str, name: str) -> str:
    return f"{_base(region)}#alarmsV2:alarm/{_enc(name)}"


def service_quotas(region: str) -> str:
    return f"https://{region}.console.aws.amazon.com/servicequotas/home/services/bedrock/quotas"
