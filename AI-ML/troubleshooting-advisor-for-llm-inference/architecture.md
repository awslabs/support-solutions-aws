# Architecture

## Hub and spokes

```mermaid
flowchart LR
  subgraph S1["Spoke: account A, Region 1 (and every other account and Region)"]
    REC["Reconciler Lambda<br/>discovery + alarms"] --> AL["CloudWatch alarms<br/>per model + one composite per workload"]
    AL --> RULE["Rule: forward alarm events"]
    RD["Read-only role<br/>&lt;prefix&gt;-reader-&lt;Region&gt;"]
  end
  REC -->|"inventory event"| BUS
  RULE --> BUS["Hub event bus<br/>&lt;prefix&gt;-hub"]
  subgraph HUB["Hub: one account and Region"]
    BUS --> H["Incident handler"]
    H -->|"assume role, read metrics"| RD
    H --> DB[("DynamoDB: incidents + fleet")]
    H --> S3[("S3: reports")]
    H --> SES["SES: email"]
    MCP["MCP server / CLI"] --> DB
  end
```

* A **spoke** is one stack per account and Region (`<prefix>-spoke`). It owns every alarm and knows nothing about incidents or email.
* The **hub** (`<prefix>`) owns incidents, reports, email and the fleet view. It has no alarms of its own.
* In the default `both` mode they are two stacks in one account and Region, connected by the same event bus as any other spoke, so a single-account deployment is just a hub with one local spoke.
* Alarms cannot span Regions or accounts, so each account and Region needs its spoke. Events can, so spokes need no network path to the hub, only permission to send events to one bus.

## Components

| Component | Service | Role |
|---|---|---|
| Discovery and reconciliation (spoke) | AWS Lambda, every `discovery_minutes` and once per deployment | Lists models with traffic and tagged inference profiles, creates, updates and deletes the alarms it owns, reports an inventory |
| Detection (spoke) | Amazon CloudWatch alarms | Throttles, server errors, latency anomaly band, optional guardrail block rate, per model or profile id; one composite alarm per workload |
| Forwarding (spoke) | Amazon EventBridge rule with a dead-letter queue | Sends alarm state changes to the hub bus |
| Read access (spoke) | IAM role `<prefix>-reader-<Region>` | Read-only metrics and quotas for the hub's diagnosis, assumable only by the hub's handler and MCP roles |
| Event bus (hub) | Amazon EventBridge | Receives alarm events and inventories; accepts only the accounts or organization you name |
| Incident handler (hub) | AWS Lambda (Python, arm64, no third-party dependencies) | Diagnoses, opens/updates/closes incidents, renders and sends reports, records workload state and inventories |
| State (hub) | Amazon DynamoDB | One record per incident; a pointer per watched model per account and Region; the fleet view (inventories and workload states) |
| Reports (hub) | Amazon S3 | Rendered HTML, text, and JSON for each stage (open, update, recovery) |
| Email (hub) | Amazon SES | Incident, update, and recovery emails, one message per recipient |
| Configuration (hub) | AWS Systems Manager Parameter Store | `/<prefix>/config` (written by the stack) and `/<prefix>/notifications/recipients` |
| Dashboards | Amazon CloudWatch | `<prefix>-overview`, `<prefix>-investigation` use search expressions, so new models appear by themselves |
| MCP server | Local process, or Amazon Bedrock AgentCore Runtime | Read-only tools over the same data, including the fleet; `ask_tal` uses Amazon Bedrock Converse with those tools |

## Workload discovery

Each reconciliation run builds the desired set of alarms from three sources (see [DEPLOYMENT.md](DEPLOYMENT.md#workloads-tags-and-auto-discovery)): models with `AWS/Bedrock` metrics, tagged application inference profiles, and `model_ids`. It compares that with the alarms that carry its marker (`"managed": "spoke"`, with a fingerprint of the settings) and creates, updates or deletes the difference. Order matters: metric alarms first, then composites; composites are deleted before the alarms they use, one per request, because CloudWatch allows only one composite delete per call. Alarms it did not create are never modified or deleted.

## Incident flow

```mermaid
sequenceDiagram
  participant CW as CloudWatch alarm (spoke)
  participant EB as Hub event bus
  participant H as Incident handler
  participant M as CloudWatch metrics / Service Quotas (spoke account and Region)
  participant D as DynamoDB + S3
  participant U as Recipients (SES)
  CW->>EB: state change to ALARM (forwarded by the spoke)
  EB->>H: event (retries, then dead-letter queue); the account and Region are stamped by EventBridge
  H->>M: assume the reader role; last 5 min + 3 h baseline, per-minute quotas
  H->>H: classify (rules), attach advisory plan
  H->>D: open incident (or join the open one), store report
  H->>U: incident email (update email only if the diagnosis changed)
  CW->>EB: state change to OK (last alarm)
  EB->>H: event
  H->>M: fresh diagnosis
  H->>D: close incident, store recovery report
  H->>U: recovery email with duration
```

An incident is keyed by model, account and Region, so the same model failing in two accounts opens two incidents and recovers independently. Composite alarm events only update the workload's state in the fleet view; they never open an incident. A workload inventory is accepted only when the account it names is the account EventBridge says sent it.

## Diagnosis

The complete scenario list, thresholds, confidence values, quota matching and lifecycle are in [docs/DETECTION.md](docs/DETECTION.md); this is the summary.

The classifier compares the **current window** (last 5 minutes, rates computed over the minutes that had traffic, so bursty traffic is not diluted) with a **baseline** (the median of active minutes in the 3 hours before it, leaving a 2-minute gap; a median keeps an earlier incident from redefining "normal"). Rules run in this order, and each returns evidence, what it ruled out, and a confidence:

1. Guardrail blocking legitimate traffic: block rate high and at least 3x baseline, errors quiet.
2. Capacity or availability: 5xx at least 5% of attempts.
3. Throttling, then request-rate vs token-rate: by quota utilisation when the quota could be matched (request rate or token usage at 80% or more of its quota), otherwise by how traffic shape changed versus baseline, with lower confidence and a caveat.
4. Cold starts: needs an explicit signal, slow with few errors.
5. Latency regression: p95 at least 2x baseline and at least 500 ms higher, errors quiet.

Recency check: the 5-minute window can still contain a failure that has already stopped. If throttling (or capacity errors) is present in the window but nearly absent from the last 2 minutes, while the last 2 minutes show the other kind, the advisor diagnoses the last 2 minutes instead and says so in a caveat. A failure that is still going, or two that are both active, are not affected.

If nothing matches and errors are low the result is `HEALTHY`. If an alarm fired but the result is `HEALTHY`, the email says so plainly ("Alarm raised, but the latest window looks normal") instead of claiming an incident.

## Design decisions

* **Read-only toward your workloads.** Its side effects are sending email and, in each monitored account and Region, creating and managing its own prefixed CloudWatch alarms and the EventBridge rules that forward alarm events (the spoke). It never changes your own resources. Remediation is advice with placeholders, never executed.
* **Source-only Lambda.** The handler has no dependencies beyond the AWS SDK that Lambda provides, so there is no build step and nothing to vet.
* **Configuration by discovery.** The hub stack writes one SSM parameter; the handler, CLI, and MCP server all read it, so nothing is copied between components.
* **Coverage by default, naming by tag.** Nothing is watched only because someone listed it, and nothing is lost because someone forgot to. Tags add names, owners and opt-outs.
* **Spokes only forward and the hub pulls.** The spoke needs no hub credentials, only permission to put events on one bus. The hub reads the spoke's metrics through a read-only role that names the hub's handler as the only assumer.
* **A spoke can be installed without CDK.** The same stack synthesizes to a template with no assets; only the code location is a parameter (`scripts/package_spoke.py`).
* **Recipients are not an MCP tool.** A tool caller can re-send a stored report to registered recipients, but cannot add a new address.
* **Email failure never loses an incident.** Delivery errors are logged and recorded, and the incident is stored first.
* **Pluggable metrics.** Adapters turn a metric source into a normalised series; the classifier only sees summaries.
