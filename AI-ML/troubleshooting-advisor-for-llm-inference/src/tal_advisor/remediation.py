# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Advisory remediation catalogue. Nothing here is executed: each option is guidance with copy-paste examples
that use placeholders. Review against your own requirements before applying anything."""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from .classifier import (CAPACITY_5XX, COLD_START, GUARDRAIL_FP, HEALTHY, LATENCY_REGRESSION, RPM_THROTTLE, TPM_THROTTLE, UNKNOWN)


@dataclass
class Option:
    id: str
    title: str
    why: str
    steps: list[str]
    commands: list[tuple[str, str]] = field(default_factory=list)   # (language, snippet)
    effort: str = "low"          # low | medium | high
    risk: str = "low"
    verify: str = ""             # what you should see afterwards
    recommended: bool = False


@dataclass
class Plan:
    cls: str
    obvious_fix_fails: str
    options: list[Option]

    def to_dict(self) -> dict:
        return {"class": self.cls, "obvious_fix_fails": self.obvious_fix_fails,
                "options": [{**o.__dict__, "commands": [{"lang": a, "code": b} for a, b in o.commands]} for o in self.options]}


_PROFILE = Option(
    "cross-region-profile", "Route through a cross-Region (or global) inference profile",
    "Inference profiles spread requests across Regions, so you are less exposed to the limits and capacity of a single Region.",
    ["Find the inference profile id for your model in the Bedrock console or with `aws bedrock list-inference-profiles`.",
     "Point your application at the profile id instead of the plain model id.",
     "Confirm data-residency requirements allow your data to be processed in the profile's Regions before switching."],
    [("bash", "aws bedrock list-inference-profiles --region <REGION> \\\n  --query \"inferenceProfileSummaries[?contains(inferenceProfileId, '<MODEL_NAME>')].[inferenceProfileId,type]\" --output table"),
     ("python", "response = bedrock_runtime.converse(\n    modelId=\"<INFERENCE_PROFILE_ID>\",   # was: <MODEL_ID>\n    messages=messages,\n)")],
    effort="low", risk="medium", recommended=True,
    verify="Throttles and server errors fall back to baseline; requests appear under the profile id in the dashboard.")

_QUOTA = Option(
    "quota-increase", "Request a quota increase",
    "If sustained demand is legitimately above the default quota, a higher quota removes the limit instead of working around it.",
    ["Find the quota code for the limiting quota (the report names the quota it matched, when it could).",
     "Request an increase with a business justification. Approval is not instant, so use this together with a short-term option."],
    [("bash", "aws service-quotas list-service-quotas --service-code bedrock --region <REGION> \\\n  --query \"Quotas[?contains(QuotaName, '<MODEL_NAME>')].[QuotaName,QuotaCode,Value]\" --output table\n\n"
              "aws service-quotas request-service-quota-increase --service-code bedrock \\\n  --quota-code <QUOTA_CODE> --desired-value <NEW_VALUE> --region <REGION>")],
    effort="medium", risk="low", verify="The quota value in Service Quotas is higher and utilisation drops below about 80%.")

_RETRY = Option(
    "adaptive-retry", "Use adaptive retries with jitter in the client",
    "Retries smooth short bursts. They do not add capacity, so treat them as a complement, not the fix.",
    ["Enable adaptive retry mode in the AWS SDK client used for inference.", "Keep a hard cap on attempts so retries cannot amplify an incident."],
    [("python", "from botocore.config import Config\nimport boto3\n\nbedrock_runtime = boto3.client(\n    \"bedrock-runtime\",\n    config=Config(retries={\"mode\": \"adaptive\", \"max_attempts\": 5}),\n)")],
    effort="low", risk="low", verify="Fewer failed calls during bursts; latency may rise slightly while retries wait.")

_SMOOTH = Option(
    "smooth-traffic", "Smooth demand with a queue or rate limiter",
    "A queue in front of inference turns spikes into a steady rate the quota can absorb.",
    ["Put requests on an SQS queue and consume at a controlled concurrency.", "Alternatively add a token-bucket limiter at the API layer."],
    effort="high", risk="low", verify="Request rate plateaus under the quota during spikes; queue depth rises and drains.")

PLANS: dict[str, Plan] = {
    RPM_THROTTLE: Plan(RPM_THROTTLE,
        "Reducing max output tokens will not help: the limiter is the number of requests, not the tokens in them.",
        [_PROFILE, _QUOTA, _RETRY, _SMOOTH]),
    TPM_THROTTLE: Plan(TPM_THROTTLE,
        "Retrying makes this worse: each retry spends more tokens against the same per-minute token budget, and some models count output tokens at a higher weight toward the quota.",
        [Option("cap-output", "Lower max output tokens and tighten prompts",
                "Fewer tokens per request means more requests fit inside the same per-minute token budget.",
                ["Set a realistic `maxTokens` for each use case (often far below the model maximum).", "Trim long system prompts and conversation history; summarise old turns."],
                [("python", "response = bedrock_runtime.converse(\n    modelId=\"<MODEL_ID>\",\n    messages=messages,\n    inferenceConfig={\"maxTokens\": <LOWER_LIMIT>},\n)")],
                effort="low", risk="low", recommended=True, verify="Tokens per request fall toward baseline and throttles stop."),
         replace(_PROFILE, recommended=False), _QUOTA,
         Option("prompt-caching", "Use prompt caching for large repeated context",
                "Caching repeated context can reduce the tokens you send on every call (check how your model counts cached tokens toward quota).",
                ["Mark the stable prefix of your prompt as cacheable where the model supports it."], effort="medium", risk="low",
                verify="Input tokens per request drop for repeated prompts.")]),
    CAPACITY_5XX: Plan(CAPACITY_5XX,
        "Raising quotas will not help: the errors are server-side availability or capacity, which your quota does not control.",
        [_PROFILE,
         Option("fallback-model", "Fail over to a second model or Region",
                "A fallback keeps the application answering while the primary is degraded.",
                ["Catch `ServiceUnavailableException` and `InternalServerException` and retry once on the fallback.", "Check the AWS Health Dashboard for an open event in your Region."],
                [("python", "try:\n    r = bedrock_runtime.converse(modelId=\"<PRIMARY_ID>\", messages=messages)\nexcept bedrock_runtime.exceptions.ServiceUnavailableException:\n    r = bedrock_runtime.converse(modelId=\"<FALLBACK_ID>\", messages=messages)")],
                effort="medium", risk="medium", verify="Server errors on the primary no longer reach users; fallback invocations show in the dashboard."),
         _RETRY]),
    COLD_START: Plan(COLD_START,
        "Quotas, retries and model changes do not help: no call fails. The delay is the start-up cost of each new session or container.",
        [Option("prewarm", "Pre-warm sessions or runtimes before traffic arrives",
                "A scheduled warm-up call removes the start-up cost from the first real user.",
                ["Create a scheduled rule that sends a lightweight request ahead of the expected traffic peak.", "Reuse sessions where your design allows."],
                [("bash", "aws scheduler create-schedule --name <WARMUP_SCHEDULE> --schedule-expression \"rate(5 minutes)\" \\\n  --flexible-time-window Mode=OFF --target '{\"Arn\":\"<WARMUP_TARGET_ARN>\",\"RoleArn\":\"<SCHEDULER_ROLE_ARN>\"}'")],
                effort="low", risk="low", recommended=True, verify="p95 latency returns to baseline and cold-start count falls.")]),
    LATENCY_REGRESSION: Plan(LATENCY_REGRESSION,
        "Quota increases and retries will not help: calls succeed, they are just slow.",
        [Option("shorten-output", "Check reply length and cap it", "Longer generations take proportionally longer.",
                ["Compare output tokens per request with baseline in the dashboard.", "Lower `maxTokens` or ask for shorter answers if replies grew."],
                effort="low", risk="low", recommended=True, verify="Output tokens per request and p95 latency fall."),
         Option("stream", "Stream responses", "Streaming improves perceived latency by showing the first tokens immediately.",
                ["Use `converse_stream` and render tokens as they arrive."], effort="medium", risk="low", verify="Time to first token is low even when total latency is unchanged."),
         replace(_PROFILE, recommended=False)]),
    GUARDRAIL_FP: Plan(GUARDRAIL_FP,
        "Changing the model or retry settings cannot help: the model is healthy and the guardrail is rejecting the input before or after it.",
        [Option("tune-guardrail", "Review blocked samples and tune the guardrail",
                "Over-broad topic, regex or PII filters block harmless content such as order numbers or prices.",
                ["Enable guardrail trace in a test call to see which policy matched.", "Narrow the denied-topic definition or the regular expression; prefer anonymise over block where acceptable.",
                 "Create a new guardrail version, test it against a representative sample, then point the application at it."],
                [("bash", "aws bedrock list-guardrails --region <REGION>\naws bedrock create-guardrail-version --guardrail-identifier <GUARDRAIL_ID> \\\n  --description \"tuned after review\" --region <REGION>")],
                effort="medium", risk="medium", recommended=True, verify="Block rate returns to baseline while genuinely sensitive test inputs are still blocked.")]),
    UNKNOWN: Plan(UNKNOWN, "No single fix is indicated yet.",
        [Option("gather", "Gather more evidence", "The pattern did not match a known class.",
                ["Open the investigation dashboard and compare errors, latency and tokens with the baseline.", "Check recent deployments or configuration changes and the AWS Health Dashboard."],
                effort="low", risk="low", recommended=True)]),
    HEALTHY: Plan(HEALTHY, "", []),
}


def plan_for(cls: str) -> Plan:
    return PLANS.get(cls, PLANS[UNKNOWN])
