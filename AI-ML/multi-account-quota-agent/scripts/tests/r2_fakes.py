# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""In-memory stand-ins for the API of the organization and workload features and for IAM, used by the tests of the model, organization, workload and scale checks. No AWS, no network.

``PathApi`` routes by method and path pattern (the ``FakeApi`` of test_checks.py does not pass the path to its handlers).
``Policy`` is a small evaluator of the Amazon Bedrock statements of docs/PERMISSIONS.md: it is how the tests prove that the policy-simulation
cases of ``qs_verify.bedrock_arns`` accept the statements the stack grants and refuse everything else.
"""

import json
import re
from typing import Any, Callable, Dict, List, Optional, Pattern, Tuple

from qs_verify.http import ApiResponse


def reply(status: int = 200, body: Any = None, headers: Optional[Dict[str, str]] = None) -> ApiResponse:
    return ApiResponse(status, {k.lower(): v for k, v in (headers or {}).items()}, body, json.dumps(body) if body is not None else "", 0.1)


class PathApi:
    """Handlers are ``handler(role, match, body, params, correlation_id) -> ApiResponse``; ``role`` is None for an anonymous call."""

    def __init__(self):
        self.routes: List[Tuple[str, Pattern, Callable]] = []
        self.tokens: Dict[str, str] = {}
        self.calls: List[Tuple[str, str, Optional[str], Any, Dict[str, str]]] = []

    def route(self, method: str, pattern: str, handler: Callable) -> None:
        self.routes.insert(0, (method, re.compile(pattern + r"\Z"), handler))   # the newest route wins

    def call(self, method, path, token=None, json_body=None, params=None, correlation_id=None, headers=None):
        role = next((r for r, t in self.tokens.items() if t == token), None)
        self.calls.append((method, path, role, json_body, dict(params or {})))
        for verb, pattern, handler in self.routes:
            match = pattern.match(path)
            if verb == method and match:
                return handler(role, match, json_body, params or {}, correlation_id)
        return reply(404, {"error": "not_found", "message": "no such route in the fake", "correlation_id": correlation_id})

    def seen(self, method: str, path_prefix: str = "") -> List[Tuple[str, str, Optional[str], Any, Dict[str, str]]]:
        return [c for c in self.calls if c[0] == method and c[1].startswith(path_prefix)]


# --- IAM -----------------------------------------------------------------------------------------------------------

def wildcard(pattern: str) -> Pattern:
    """An IAM wildcard (``*`` and ``?``) as a regular expression."""
    return re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern) + r"\Z")


class Policy:
    """Statements of {resources, condition_key, condition_pattern}; an action is allowed when some statement matches."""

    def __init__(self, statements: List[Dict[str, Any]]):
        self.statements = statements

    def decide(self, resource: str, context: Dict[str, str]) -> str:
        for statement in self.statements:
            if not any(wildcard(r).match(resource) for r in statement["resources"]):
                continue
            key = statement.get("condition_key")
            if key and not (key in context and wildcard(statement["condition_pattern"]).match(context[key])):
                continue
            return "allowed"
        return "implicitDeny"


def bedrock_statements(model_id: str, region: str, account: str, partition: str = "aws") -> List[Dict[str, Any]]:
    """The two statements the hub grants for one model slot (docs/PERMISSIONS.md)."""
    return [
        {"resources": [f"arn:{partition}:bedrock:{region}::foundation-model/{model_id}",
                       f"arn:{partition}:bedrock:{region}:{account}:inference-profile/{model_id}"]},
        {"resources": [f"arn:{partition}:bedrock:*::foundation-model/*", f"arn:{partition}:bedrock:::foundation-model/*"],
         "condition_key": "bedrock:InferenceProfileArn",
         "condition_pattern": f"arn:{partition}:bedrock:{region}:*:inference-profile/{model_id}"},
    ]


class FakeIam:
    """``simulate_principal_policy`` over a policy per role ARN."""

    def __init__(self, policies: Dict[str, Policy]):
        self.policies = policies
        self.requests: List[Dict[str, Any]] = []

    def simulate_principal_policy(self, PolicySourceArn, ActionNames, ResourceArns, ContextEntries=None):
        self.requests.append({"role": PolicySourceArn, "actions": list(ActionNames), "resources": list(ResourceArns), "context": ContextEntries})
        policy = self.policies[PolicySourceArn]
        context = {e["ContextKeyName"]: e["ContextKeyValues"][0] for e in (ContextEntries or [])}
        return {"EvaluationResults": [{"EvalActionName": action, "EvalResourceName": resource, "EvalDecision": policy.decide(resource, context)}
                                      for resource in ResourceArns for action in ActionNames]}


# --- Lambda --------------------------------------------------------------------------------------------------------

class FakeLambda:
    def __init__(self, configs: Dict[str, Dict[str, Any]], probes: Optional[Dict[Tuple[str, str], Any]] = None, function_error: str = ""):
        self.configs, self.probes, self.function_error = configs, probes or {}, function_error
        self.invocations: List[Dict[str, Any]] = []

    def get_function_configuration(self, FunctionName):
        return self.configs[FunctionName]

    def invoke(self, FunctionName, InvocationType, Payload):
        event = json.loads(Payload)
        self.invocations.append({"function": FunctionName, "type": InvocationType, "event": event})
        answer = self.probes.get((FunctionName, event.get("model")), {"ok": False, "reason": "no_probe_in_fake"})

        class Stream:
            def read(self_inner):
                return json.dumps(answer).encode()

        response = {"Payload": Stream()}
        if self.function_error:
            response["FunctionError"] = self.function_error
        return response
