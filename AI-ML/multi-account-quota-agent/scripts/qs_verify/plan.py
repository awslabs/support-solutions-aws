# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the acceptance checks will call, read from their source, and the API they are checked against.

``--dry-run`` prints this plan without any AWS or HTTP access. The unit tests use the same extraction to prove that every
route, query parameter and body field a check sends exists in the API (``API``), so a change to a route cannot leave a
check calling something that is gone.
"""

import ast
import inspect
import textwrap
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from . import checks_core, checks_tier2, checks_model, checks_r2   # the import order is the order of the registry
from .framework import REGISTRY, CheckSpec
from .names import ACCOUNTS_LIST_QUERY, ORGANIZATION_BODY_FIELDS, ORGANIZATION_SYNC_FIELDS, WORKLOAD_BODY_FIELDS

DYNAMIC = "<dynamic>"


@dataclass(frozen=True)
class Route:
    body: FrozenSet[str] = frozenset()      # JSON body fields the handler reads
    query: FrozenSet[str] = frozenset()     # query string parameters the handler reads
    approver_only: bool = False
    note: str = ""


def _route(body=(), query=(), approver_only=False, note=""):
    return Route(frozenset(body), frozenset(query), approver_only, note)


# The routes of the deployed API (API Gateway resources in source/resources/lib/quota-intelligence-agent.construct.ts and
# the route table of src/lambda_handler.py). {id} stands for any path parameter.
API: Dict[Tuple[str, str], Route] = {
    ("GET", "/health"): _route(note="public, answered by API Gateway"),
    ("POST", "/query"): _route(body=("message", "session_id", "accounts", "regions", "workload_id")),
    ("DELETE", "/session/{id}"): _route(),
    ("POST", "/pipeline"): _route(body=("threshold_pct", "services", "accounts", "regions", "auto_increase")),
    ("GET", "/pipeline/status"): _route(query=("pipeline_id",)),
    ("GET", "/pipeline/runs"): _route(query=("limit",)),
    ("GET", "/audit/events"): _route(query=("correlation_id",)),
    ("GET", "/accounts"): _route(query=ACCOUNTS_LIST_QUERY),
    ("GET", "/accounts/summary"): _route(note="counts cover the accounts the caller may use"),
    ("POST", "/accounts/resolve"): _route(body=("selectors", "limit")),
    ("PUT", "/accounts/{id}"): _route(
        body=("alias", "regions", "allowed_groups", "role_arn", "external_id"), approver_only=True,
        note="external_id lets the operator register the id the spoke stack was deployed with"),
    ("POST", "/accounts/{id}/verify"): _route(approver_only=True),
    ("DELETE", "/accounts/{id}"): _route(approver_only=True),
    ("GET", "/plugins"): _route(),
    ("GET", "/catalog"): _route(),
    ("POST", "/fleet/scan"): _route(body=("workload_id",), approver_only=True),
    ("GET", "/model"): _route(note="configured chat and scan model; no Bedrock call"),
    ("GET", "/organizations"): _route(note="approvers get the organizations, everyone else an empty list"),
    ("GET", "/organizations/{id}"): _route(note="approvers only; the same 404 for everyone else"),
    ("PUT", "/organizations/{id}"): _route(
        body=ORGANIZATION_BODY_FIELDS,
        approver_only=True, note="needs AllowedOrganizationIds; the answer carries the one-time external_id on create"),
    ("DELETE", "/organizations/{id}"): _route(query=("members",), approver_only=True),
    ("GET", "/organizations/{id}/ous"): _route(note="approvers only; the same 404 for everyone else"),
    ("POST", "/organizations/{id}/sync"): _route(
        body=ORGANIZATION_SYNC_FIELDS, approver_only=True),
    ("POST", "/organizations/{id}/verify"): _route(approver_only=True),
    ("GET", "/workloads"): _route(),
    ("POST", "/workloads"): _route(body=WORKLOAD_BODY_FIELDS, approver_only=True),
    ("PUT", "/workloads/{id}"): _route(body=WORKLOAD_BODY_FIELDS + ("revision",), approver_only=True),
    ("DELETE", "/workloads/{id}"): _route(approver_only=True),
    ("GET", "/workloads/{id}/dashboard"): _route(query=("trend_days",)),
}


@dataclass(frozen=True)
class PlannedCall:
    method: str
    path: str
    body: FrozenSet[str] = frozenset()
    query: FrozenSet[str] = frozenset()

    def key(self) -> Tuple[str, str]:
        return (self.method, self.path)


@dataclass
class _FunctionFacts:
    calls: List[PlannedCall] = field(default_factory=list)
    names: Set[str] = field(default_factory=set)


def _path_of(node: ast.AST, assigned: Dict[str, ast.AST]) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else "{id}" for part in node.values)
    if isinstance(node, ast.Name) and node.id in assigned:
        return _path_of(assigned[node.id], assigned)
    return DYNAMIC


def _dict_keys(node: Optional[ast.AST], assigned: Dict[str, ast.AST]) -> FrozenSet[str]:
    if isinstance(node, ast.Name) and node.id in assigned:
        node = assigned[node.id]
    if isinstance(node, ast.Dict):
        return frozenset(k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str))
    return frozenset()


def _facts_of(function: ast.FunctionDef) -> _FunctionFacts:
    assigned: Dict[str, ast.AST] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            assigned.setdefault(node.targets[0].id, node.value)
    facts = _FunctionFacts()
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            facts.names.add(node.func.id)
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "call" and len(node.args) >= 2):
            continue
        method = node.args[0].value if isinstance(node.args[0], ast.Constant) else DYNAMIC
        keywords = {k.arg: k.value for k in node.keywords if k.arg}
        body = node.args[3] if len(node.args) > 3 else keywords.get("json_body")
        facts.calls.append(PlannedCall(method, _path_of(node.args[1], assigned), _dict_keys(body, assigned),
                                       _dict_keys(keywords.get("params"), assigned)))
    return facts


def _module_facts(module) -> Dict[str, _FunctionFacts]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(module)))
    return {node.name: _facts_of(node) for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


_FACTS: Dict[str, _FunctionFacts] = {}
for _module in (checks_core, checks_tier2, checks_model, checks_r2):
    _FACTS.update(_module_facts(_module))


def planned_calls(spec: CheckSpec) -> List[PlannedCall]:
    """Every API call the check makes, including the ones made by the helper functions it uses."""
    seen: Set[str] = set()
    calls: List[PlannedCall] = []

    def visit(name: str) -> None:
        if name in seen or name not in _FACTS:
            return
        seen.add(name)
        calls.extend(_FACTS[name].calls)
        for called in sorted(_FACTS[name].names):
            visit(called)

    visit(spec.fn.__name__)
    unique = {(c.method, c.path, c.body, c.query): c for c in calls}
    return sorted(unique.values(), key=lambda c: (c.path, c.method, sorted(c.body), sorted(c.query)))


def mismatches(calls: List[PlannedCall]) -> List[str]:
    """Problems between planned calls and the API: unknown routes, unknown body fields, unknown query parameters."""
    problems = []
    for call in calls:
        route = API.get(call.key())
        if route is None:
            problems.append(f"{call.method} {call.path} is not a route of the API")
            continue
        unknown_body = sorted(call.body - route.body)
        unknown_query = sorted(call.query - route.query)
        if unknown_body:
            problems.append(f"{call.method} {call.path} sends body fields the API does not read: {', '.join(unknown_body)}")
        if unknown_query:
            problems.append(f"{call.method} {call.path} sends query parameters the API does not read: {', '.join(unknown_query)}")
    return problems


def render_plan(specs: List[CheckSpec]) -> Tuple[str, List[str]]:
    """The human-readable plan and the list of problems found in it."""
    lines, problems = [], []
    for spec in specs:
        calls = planned_calls(spec)
        problems.extend(f"{spec.group}/{spec.id}: {p}" for p in mismatches(calls))
        flag = "  [calls the model]" if spec.spends_model else ""
        lines.append(f"{spec.group}/{spec.id}{flag}: {spec.title}")
        for call in calls:
            extras = []
            if call.body:
                extras.append("body " + ",".join(sorted(call.body)))
            if call.query:
                extras.append("query " + ",".join(sorted(call.query)))
            lines.append(f"    {call.method:6} {call.path}" + (f"  ({'; '.join(extras)})" if extras else ""))
        if not calls:
            lines.append("    (reads AWS resources only, no API call)")
    return "\n".join(lines), problems


__all__ = ["API", "PlannedCall", "REGISTRY", "mismatches", "planned_calls", "render_plan"]
