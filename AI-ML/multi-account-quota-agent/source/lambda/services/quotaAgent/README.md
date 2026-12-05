# Multi-Account Quota Agent: Lambda code

The Python code that runs in the agent, fleet scanner, organization sync and audit exporter Lambda functions. The CDK app in
`source/resources/` bundles `src/` with the pinned dependencies of `requirements.txt` (resolved versions for the
Lambda runtime are in `source/resources/bundling/constraints.txt`).

## Layout

| Package | Purpose |
|---|---|
| `src/accounts/` | Multi-account support: account registry, authorization and the AWS client factory. |
| `src/agent/` | Agent core. |
| `src/api/` | HTTP layer of the Lambda: responses, dependency wiring and route handlers. |
| `src/audit/` | Tamper-evident audit trail for Multi-Account Quota Agent: writer, reader, redaction and the S3 archive exporter. |
| `src/catalog/` | Service catalog: which AWS services Multi-Account Quota Agent scans by default and how they are presented. |
| `src/data/` | Data models. |
| `src/errors/` | Error handling and resilience components. |
| `src/fleet/` | Scheduled fleet scan: detect, predict, summarize and notify across accounts and Regions. |
| `src/integrations/` | Integration modules for external services. |
| `src/observability/` | Observability primitives: structured logging, metrics in CloudWatch Embedded Metric Format (EMF), tool timing. |
| `src/pipeline/` | Pipeline module for autonomous quota management. |
| `src/plugins/` | Plug-in framework: usage providers, tool plug-ins and notifiers. |
| `src/session/` | Per-user conversation storage. |
| `src/tools/` | Agent tools. All AWS access goes through accounts.factory.get_client_factory(). |
| `src/validation/` | Input validation and security components. |
| `src/workloads/` | Workloads: saved scopes of services, accounts and Regions with their own dashboards. |

Entry points: `src/lambda_handler.py` (`handler`, the API), `src/fleet/scanner.py` (`handler`, the scheduled scan),
`src/accounts/org_sync.py` (`handler`, the organization sync) and `src/audit/exporter.py` (`handler`, the audit archive).

## Tests

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
env -u AWS_PROFILE AWS_ACCESS_KEY_ID=testing AWS_SECRET_ACCESS_KEY=testing AWS_SESSION_TOKEN=testing \
  AWS_DEFAULT_REGION=us-east-1 AWS_REGION=us-east-1 python -m pytest
```

The suite uses fakes and `moto`; it makes no AWS or Bedrock calls. Markers `unit`, `integration` and `live` are
defined in `pyproject.toml`; tests marked `live` need real credentials and are excluded by default.

Design notes are in [../../../../docs/ARCHITECTURE.md](../../../../docs/ARCHITECTURE.md); the plug-in interfaces are in
`src/plugins/base.py` and documented in [../../../../docs/PLUGINS.md](../../../../docs/PLUGINS.md).
