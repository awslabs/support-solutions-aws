# Plug-ins: add a usage source, a tool or a notifier

A plug-in adds one capability without changing the agent: a way to read usage for quotas that Service Quotas
has no metric for, an extra tool the model can call, or a place to send findings. Plug-ins load from one
configuration string, are health-checked, and cannot break the agent: a plug-in that fails to load or throws is
skipped and reported, and the others keep working.

## The three kinds

| Kind | You implement | Used by |
|---|---|---|
| `usage_provider` | `supports(service_code, quota) -> bool` and `get_usage(factory, *, account_id, region, service_code, quota) -> UsageSample or None` | the pipeline's detect step and the fleet scan, for quotas whose usage Service Quotas does not report |
| `tool` | `tools() -> list of Strands @tool functions` | the chat agent, which sees the tools' docstrings |
| `notifier` | `notify(findings, summary) -> NotifyResult` | the fleet scan, after it finds new quotas at or above 80 percent |

Every plug-in class declares these attributes and method:

```python
id = "my_plugin"            # unique, lower case; shown by GET /plugins
name = "my_plugin"          # used in logs and results
version = "1.0.0"
kind = "notifier"           # "usage_provider", "tool" or "notifier"
required_iam = [ ... ]      # IAM statements it needs, for the person who deploys it
def __init__(self, settings: dict): ...   # the "settings" object from the configuration
def healthcheck(self) -> None: ...        # raise if it cannot work (missing parameter, bad setting)
```

The shapes (`UsageSample`, `Finding`, `NotifyResult`) are in `src/plugins/base.py`. Always obtain AWS clients
through the factory you are given (`factory.client("ec2", account_id=..., region=...)`), never `boto3.client`:
the factory applies authorization, assumes the right role for the account and records who asked.

## Built-in plug-ins

| Id | Kind | What it does | Settings | IAM it needs |
|---|---|---|---|---|
| `bedrock_usage` | usage provider | Reports usage for Bedrock tokens-per-minute and requests-per-minute quotas from the `AWS/Bedrock` metrics of the model the quota names; the value is the busiest single minute of the last hour. Input plus output tokens, without any output-token burndown multiplier. | none | `cloudwatch:GetMetricData`, `cloudwatch:ListMetrics` |
| `trusted_advisor` | tool | `trusted_advisor_service_limits(account_id, region)`: the Trusted Advisor service-limit checks near or over their limit. Answers "unavailable" with the reason when the support plan does not allow the AWS Support API. | none | `support:DescribeTrustedAdvisorChecks`, `support:DescribeTrustedAdvisorCheckResult` |
| `sns_notifier` | notifier | Publishes the scan summary and top findings to an SNS topic. | `topic_arn` (default: the stack's alert topic) | `sns:Publish` on the topic |
| `slack_notifier` | notifier | Posts Slack blocks to an incoming webhook. The URL is read from an SSM SecureString and never logged. The URL must use https and the host must be `hooks.slack.com` or `hooks.slack-gov.com`; anything else is refused before a request is sent. | `webhook_param` (the parameter name) | `ssm:GetParameter` on that parameter, `kms:Decrypt` through SSM |
| `eventbridge_notifier` | notifier | Puts a summary event and one event per top finding on an event bus. | `event_bus_name` (default `default`) | `events:PutEvents` on the bus |

The stack enables `bedrock_usage`, `trusted_advisor` and `sns_notifier` by default.

## Enable, disable and configure

The stack parameter `Plugins` holds a JSON list; it becomes the `QS_PLUGINS` environment variable:

```json
[
  {"id": "bedrock_usage"},
  {"id": "trusted_advisor"},
  {"id": "sns_notifier"},
  {"id": "slack_notifier", "enabled": false, "settings": {"webhook_param": "/service-quota-agent/<stack>/slack-webhook"}},
  {"id": "module:my_pkg.webhook_notifier:WebhookNotifier", "settings": {"url_param": "/service-quota-agent/<stack>/webhook-url"}}
]
```

- The value replaces the default list, so include every plug-in you want enabled.
- A bare id names a built-in. `module:<python module>:<Class>` loads a class from the Lambda bundle.
- `"enabled": false` keeps the entry listed and unused.
- An entry that is not valid JSON, names an unknown id, cannot be imported or constructed, or fails its health
  check is skipped and shown with its error; nothing stops.

The command below keeps the three default plug-ins and adds `slack_notifier`. Deploy with your value, from the root of the solution (the folder that holds `package.json`):

```bash
npm run deploy -- -c stackName=<stack> --parameters Plugins='[{"id":"bedrock_usage"},{"id":"trusted_advisor"},{"id":"sns_notifier"},{"id":"slack_notifier","settings":{"webhook_param":"/service-quota-agent/<stack>/slack-webhook"}}]'
```

If you deployed the spoke demo, add the demo context as shown in the [implementation guide](IMPLEMENTATION_GUIDE.md), section 5.

Create the Slack webhook parameter as a SecureString first:

```bash
aws ssm put-parameter --name /service-quota-agent/<stack>/slack-webhook --type SecureString --value '<webhook url>'
```

Check the result in the UI (the plug-in status view) or with `GET /plugins`, which lists each plug-in's `id`,
`version`, `kind`, `enabled`, `healthy` and `error`. Health is re-checked at most once a minute. The
response never includes settings values or secrets.

A plug-in needs IAM permissions on the agent role. `required_iam` lists the statements. The stack grants the
ones the built-ins need; for your own plug-in add its statements to the agent role in your copy of the stack
before you enable it, and keep them as narrow as the example below.

## Write a plug-in: complete example

A notifier that posts a short message to any HTTPS webhook. The URL lives in an SSM SecureString; the plug-in
reads it once per container.

`source/lambda/services/quotaIntelligenceAgent/src/my_pkg/__init__.py` (empty) and
`source/lambda/services/quotaIntelligenceAgent/src/my_pkg/webhook_notifier.py`:

```python
"""Posts a summary of new quota findings to a generic HTTPS webhook."""

import json
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from src.plugins.base import KIND_NOTIFIER, Finding, NotifyResult, default_hub_client, sort_findings

TIMEOUT_SECONDS = 5
MAX_LISTED = 10


def post_json(url: str, body: bytes, timeout: float) -> int:
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https only, checked below
        return response.status


class WebhookNotifier:
    id = "webhook_notifier"
    name = "webhook_notifier"
    version = "1.0.0"
    kind = KIND_NOTIFIER

    def __init__(self, settings: Optional[Dict[str, Any]] = None,
                 clients: Callable[..., Any] = default_hub_client,
                 post: Callable[[str, bytes, float], int] = post_json):
        self._param = str((settings or {}).get("url_param") or "")
        self._clients = clients
        self._post = post
        self._url = ""
        self.required_iam = [
            {"Effect": "Allow", "Action": ["ssm:GetParameter"],
             "Resource": f"arn:aws:ssm:*:*:parameter{self._param}"},
            {"Effect": "Allow", "Action": ["kms:Decrypt"], "Resource": "*",
             "Condition": {"StringLike": {"kms:ViaService": "ssm.*.amazonaws.com"}}},
        ]

    def _webhook_url(self) -> str:
        if not self._url:
            if not self._param.startswith("/"):
                raise ValueError("settings.url_param must be an SSM parameter name starting with /")
            value = self._clients("ssm").get_parameter(Name=self._param, WithDecryption=True)["Parameter"]["Value"]
            if not value.startswith("https://"):
                raise ValueError("the webhook URL must start with https://")
            self._url = value
        return self._url

    def healthcheck(self) -> None:
        self._webhook_url()

    def notify(self, findings: List[Finding], summary: str) -> NotifyResult:
        if not findings:
            return NotifyResult(self.name, False, "no findings to send")
        lines = [f"{f.severity} {f.service_code} {f.quota_code} {f.utilization:.0f}% ({f.region})"
                 for f in sort_findings(findings)[:MAX_LISTED]]
        body = json.dumps({"text": "\n".join([summary, *lines])}).encode("utf-8")
        status = self._post(self._webhook_url(), body, TIMEOUT_SECONDS)
        return NotifyResult(self.name, 200 <= status < 300, f"HTTP {status}")
```

Enable it with `{"id": "module:my_pkg.webhook_notifier:WebhookNotifier", "settings": {"url_param": "/service-quota-agent/<stack>/webhook-url"}}`.

The Lambda bundle holds the contents of `src/` and nothing beside it, so a module outside `src/` is not deployed:
its entry is skipped and shown with an import error.

A **tool** plug-in returns Strands tools. The model reads the docstring to decide when to call the tool, so state
what it returns and when to use it:

```python
from strands import tool

from src.plugins.base import KIND_TOOL


class RunbookLinks:
    id = "runbook_links"
    name = "runbook_links"
    version = "1.0.0"
    kind = KIND_TOOL
    required_iam: list = []

    def __init__(self, settings=None):
        self._links = (settings or {}).get("links", {})

    def healthcheck(self) -> None:
        if not self._links:
            raise ValueError("settings.links is empty")

    def tools(self):
        @tool
        def runbook_link(service_code: str) -> str:
            """Return the internal runbook URL for requesting a quota increase for a service.

            Use this after recommending an increase, so the user knows the next step.

            Args:
                service_code: Service Quotas service code, for example ec2.

            Returns:
                The runbook URL, or a message saying none is configured.
            """
            return self._links.get(service_code, f"No runbook is configured for {service_code}.")
        return [runbook_link]
```

A **usage provider** fills a gap where Service Quotas has no usage metric. This one reports Elastic IP usage
(`L-0263D0A3`):

```python
from src.plugins.base import KIND_USAGE_PROVIDER, UsageSample


class ElasticIpUsage:
    id = "elastic_ip_usage"
    name = "elastic_ip_usage"
    version = "1.0.0"
    kind = KIND_USAGE_PROVIDER
    required_iam = [{"Effect": "Allow", "Action": ["ec2:DescribeAddresses"], "Resource": "*"}]

    def __init__(self, settings=None):
        pass

    def healthcheck(self) -> None:
        """Nothing to check locally."""

    def supports(self, service_code: str, quota: dict) -> bool:
        return service_code == "ec2" and quota.get("QuotaCode") == "L-0263D0A3"

    def get_usage(self, factory, *, account_id, region, service_code, quota):
        ec2 = factory.client("ec2", account_id=account_id, region=region)
        count = len(ec2.describe_addresses()["Addresses"])
        return UsageSample(value=float(count), unit="count", period_seconds=0, source=self.id)
```

Return `None` when you cannot compute a value; the pipeline then treats the quota as having no usage data.

## Test a plug-in

Plug-ins are plain classes; test them with a stub client and no AWS. Put the test under
`source/lambda/services/quotaIntelligenceAgent/tests/`: its `conftest.py` puts `src/` on the import path, so `my_pkg` and
`src.plugins.base` both resolve.

```python
from src.plugins.base import Finding
from my_pkg.webhook_notifier import WebhookNotifier


class StubSsm:
    def get_parameter(self, Name, WithDecryption):
        return {"Parameter": {"Value": "https://hooks.example.com/abc"}}


def test_posts_a_summary():
    sent = []
    notifier = WebhookNotifier({"url_param": "/x/webhook"}, clients=lambda service, **kw: StubSsm(),
                               post=lambda url, body, timeout: sent.append((url, body)) or 200)
    finding = Finding("WARN", "t", "s", "ACCOUNT_ID", "us-east-1", "ec2", "L-1", 85.0, "corr-1")
    assert notifier.notify([finding], "1 new finding").delivered
    assert sent[0][0] == "https://hooks.example.com/abc"
```

To see how the registry treats it, build one from a configuration list and read `status()`:

```python
from src.plugins.registry import PluginRegistry
registry = PluginRegistry.from_config([{"id": "module:my_pkg.webhook_notifier:WebhookNotifier",
                                        "settings": {"url_param": "/x/webhook"}}])
print(registry.status())   # healthy false, with the error, until the parameter exists
```

## Rules for plug-ins

- No secrets in settings. Put them in SSM SecureString parameters and name the parameter in settings.
- Never log a secret, a webhook URL or a token. The registry shortens errors to 300 characters; keep them free
  of values.
- Keep calls short. A plug-in runs inside the 29-second API limit and the scan's time budget.
- Ask for the narrowest IAM you can, scoped to resources, and list it in `required_iam`.
- A plug-in cannot widen access: tools and providers receive clients from the factory, which authorizes every
  account and Region for the caller.
