# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Amazon Bedrock resources a model id is allowed to reach, and the IAM policy-simulation cases that prove it.

``ModelId`` and ``ProactiveModelId`` take ids only (a model id, a geography profile id or the global profile id), so the ARNs are
derived from the id and the stack Region and account without looking the model up. The hub grants two statements per model slot:

* the direct statement, no condition: ``foundation-model/<id>`` in the stack Region and ``inference-profile/<id>`` in the account;
* the routed statement: any ``foundation-model/*`` (also the Region-less form a global profile needs), allowed only when the
  request carries ``bedrock:InferenceProfileArn`` equal to the profile of the configured id in the stack Region. AWS documents
  that ARN both with an account id and with an empty account field, so both forms are simulated.

Pure functions: no AWS access. The check (``checks_model.model_iam``) runs the cases through ``iam:SimulatePrincipalPolicy``.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

ACTIONS = ("bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream")
PROFILE_ARN_KEY = "bedrock:InferenceProfileArn"
ALLOWED, IMPLICIT_DENY = "allowed", "implicitDeny"

# A geography or global prefix in front of the model id: global., us., eu., au., jp., apac., us-gov. Never counts dots, so ids
# such as deepseek.v3.2 or anthropic.claude-3-5-sonnet-20241022-v2:0 are not read as profiles.
GEO_RE = re.compile(r"^(global|apac|[a-z]{2}(?:-[a-z]+)?)\.(?=[a-z0-9-]+\.)")

# Ids that are not the configured ones, for the negative controls. Plain ids of other providers; none is a profile.
FOREIGN_MODEL_IDS = ("amazon.titan-embed-text-v2:0", "cohere.embed-english-v3")


@dataclass(frozen=True)
class Case:
    """One simulation: ``expect`` is the decision both actions must receive for ``resource`` under ``context``."""

    name: str
    resource: str
    expect: str
    context: Tuple[Tuple[str, str], ...] = ()      # ((context key, value), ...), all of type string

    def entries(self) -> List[Dict[str, object]]:
        return [{"ContextKeyName": key, "ContextKeyValues": [value], "ContextKeyType": "string"} for key, value in self.context]


def partition_of(role_arn: str) -> str:
    """``aws`` for ``arn:aws:iam::...``; the partition field of any ARN."""
    parts = role_arn.split(":")
    return parts[1] if len(parts) > 1 and parts[0] == "arn" and parts[1] else "aws"


def is_profile_id(model_id: str) -> bool:
    return bool(GEO_RE.match(model_id.strip()))


def base_model_id(model_id: str) -> str:
    """The model id behind a profile id (``anthropic.claude-sonnet-4-6`` for ``global.anthropic.claude-sonnet-4-6``)."""
    return GEO_RE.sub("", model_id.strip(), count=1)


def foundation_model_arn(partition: str, region: str, model_id: str) -> str:
    return f"arn:{partition}:bedrock:{region}::foundation-model/{model_id}"


def profile_arn(partition: str, region: str, account: str, model_id: str) -> str:
    """The inference-profile ARN; ``account`` is empty for the form AWS documents without an account id."""
    return f"arn:{partition}:bedrock:{region}:{account}:inference-profile/{model_id}"


def other_region(region: str) -> str:
    """A destination Region different from the stack Region (the routed statement allows any Region)."""
    return "us-west-2" if region != "us-west-2" else "us-east-2"


def foreign_id(*configured: str) -> str:
    """A model id that is none of the configured ones."""
    taken = {c.strip() for c in configured}
    return next(model for model in FOREIGN_MODEL_IDS if model not in taken)


def positive_cases(model_id: str, region: str, account: str, partition: str = "aws") -> List[Case]:
    """What a role holding the statements for ``model_id`` must be allowed to invoke."""
    model_id = model_id.strip()
    cases = [
        Case("direct foundation-model ARN", foundation_model_arn(partition, region, model_id), ALLOWED),
        Case("direct inference-profile ARN", profile_arn(partition, region, account, model_id), ALLOWED),
    ]
    if not is_profile_id(model_id):
        return cases
    destination = other_region(region)
    base = base_model_id(model_id)
    forms = (("account id in the profile ARN", account), ("empty account field in the profile ARN", ""))
    for label, form_account in forms:
        context = ((PROFILE_ARN_KEY, profile_arn(partition, region, form_account, model_id)),)
        cases.append(Case(f"routed, destination Region, {label}", foundation_model_arn(partition, destination, base), ALLOWED, context))
        cases.append(Case(f"routed, Region-less ARN, {label}", f"arn:{partition}:bedrock:::foundation-model/{base}", ALLOWED, context))
    return cases


def negative_cases(model_id: str, region: str, account: str, partition: str = "aws", other_ids: Tuple[str, ...] = ()) -> List[Case]:
    """What the same role must NOT be allowed: an unrelated model, and a routed call that names an unrelated profile.

    ``other_ids`` are further ids the role must not reach (for the scanner role: the chat model when it differs from the scan model).
    """
    model_id = model_id.strip()
    foreign = foreign_id(model_id, *other_ids)
    destination = other_region(region)
    cases = [
        Case("foreign foundation-model ARN", foundation_model_arn(partition, region, foreign), IMPLICIT_DENY),
        Case("foreign inference-profile ARN", profile_arn(partition, region, account, f"global.{foreign}"), IMPLICIT_DENY),
        Case("routed call that names a foreign profile", foundation_model_arn(partition, destination, foreign), IMPLICIT_DENY,
             ((PROFILE_ARN_KEY, profile_arn(partition, region, account, f"global.{foreign}")),)),
    ]
    for other in other_ids:
        other = other.strip()
        if other and other != model_id:
            cases.append(Case(f"other configured model {other}", foundation_model_arn(partition, region, other), IMPLICIT_DENY))
            if is_profile_id(other):
                cases.append(Case(f"other configured profile {other}", profile_arn(partition, region, account, other), IMPLICIT_DENY))
    return cases


def decision_problems(case: Case, decisions: Dict[str, str]) -> List[str]:
    """``decisions`` maps an action to the EvalDecision the simulator returned for the case. Empty when the case holds."""
    problems = []
    for action in ACTIONS:
        got = decisions.get(action, "not evaluated")
        if got != case.expect:
            problems.append(f"{action} on {case.name}: {got}, expected {case.expect}")
    return problems


def profile_form_verdict(cases: List[Case], decisions_by_name: Dict[str, Dict[str, str]]) -> Optional[str]:
    """Which forms of the profile ARN the simulation accepted: ``both``, ``account``, ``empty``, ``neither``, or None for a bare id."""
    forms = {"account": "account id in the profile ARN", "empty": "empty account field in the profile ARN"}
    seen = {}
    for case in cases:
        for key, label in forms.items():
            if case.name.startswith("routed") and label in case.name:
                ok = all(decisions_by_name.get(case.name, {}).get(action) == ALLOWED for action in ACTIONS)
                seen[key] = seen.get(key, True) and ok
    if not seen:
        return None
    accepted = [key for key in ("account", "empty") if seen.get(key)]
    return "both" if len(accepted) == 2 else (accepted[0] if accepted else "neither")
