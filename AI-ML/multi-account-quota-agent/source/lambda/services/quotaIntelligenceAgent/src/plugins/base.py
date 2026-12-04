# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Plug-in contracts: usage providers, tool plug-ins and notifiers.

A plug-in is a class with `id`, `version`, `kind`, `required_iam` and `healthcheck()`.
Its constructor takes one argument, the `settings` dict from QS_PLUGINS. The
registry (registry.py) loads plug-ins and isolates their failures; this module
only defines the shapes they exchange.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

KIND_USAGE_PROVIDER = 'usage_provider'
KIND_TOOL = 'tool'
KIND_NOTIFIER = 'notifier'
KINDS = (KIND_USAGE_PROVIDER, KIND_TOOL, KIND_NOTIFIER)

SEVERITY_ORDER = {'WATCH': 0, 'WARN': 1, 'ERROR': 2}

# Builds a hub-account client: clients('sns', region='eu-west-1'). Built-in plug-ins take one so tests can stub it.
ClientProvider = Callable[..., Any]


@dataclass(frozen=True)
class UsageSample:
    value: float
    unit: str
    period_seconds: int
    source: str


@dataclass(frozen=True)
class Finding:
    severity: str
    title: str
    summary: str
    account_id: str
    region: str
    service_code: str
    quota_code: str
    utilization: float
    correlation_id: str
    links: tuple = ()
    workloads: tuple = ()       # names of at most 3 custom workloads whose scope contains the unit (scan only)


@dataclass(frozen=True)
class NotifyResult:
    notifier: str
    delivered: bool
    detail: str = ''


@runtime_checkable
class UsageProvider(Protocol):
    name: str

    def supports(self, service_code: str, quota: dict) -> bool: ...

    def get_usage(self, factory: Any, *, account_id: str, region: str, service_code: str,
                  quota: dict) -> Optional[UsageSample]: ...


@runtime_checkable
class ToolPlugin(Protocol):
    name: str

    def tools(self) -> List[Callable]: ...


@runtime_checkable
class Notifier(Protocol):
    name: str

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult: ...


def default_hub_client(service: str, region: str = '') -> Any:
    """Hub-account client through the shared factory (imported late: the factory needs AWS env)."""
    from accounts.factory import get_client_factory
    return get_client_factory().client(service, region=region)


def sort_findings(findings: List[Finding]) -> List[Finding]:
    """Most severe first, then most utilized; the order every notifier presents."""
    return sorted(findings, key=lambda f: (-SEVERITY_ORDER.get(f.severity, -1), -f.utilization))


def findings_to_dicts(findings: List[Finding]) -> List[Dict[str, Any]]:
    return [{
        'severity': f.severity, 'title': f.title, 'summary': f.summary, 'account_id': f.account_id,
        'region': f.region, 'service_code': f.service_code, 'quota_code': f.quota_code,
        'utilization': f.utilization, 'correlation_id': f.correlation_id, 'links': list(f.links),
    } for f in findings]
