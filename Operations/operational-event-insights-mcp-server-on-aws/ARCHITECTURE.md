# Architecture

Operational Event Insights MCP Server on AWS is a local process. An MCP client (Claude Desktop, Kiro, Amazon Q CLI, ...) launches it and speaks MCP over stdio; the server calls the AWS Health API with your own credentials. Nothing is deployed to AWS.

## Components

```mermaid
flowchart TB
    subgraph Client["MCP client"]
        LLM["AI assistant"]
    end

    subgraph Server["operational-event-insights-mcp-server"]
        direction TB
        Tools["server.py<br/>18 read-only tools<br/>(ToolAnnotations: readOnlyHint)"]
        Fmt["formatters.py<br/>service-name resolution<br/>markdown + partial-result footer"]
        Cli["client.py<br/>HealthClient"]
        Cache[("in-memory cache<br/>descriptions · accounts · services")]
        Sem{{"concurrency limit<br/>(default 5)"}}
        Tools --> Fmt
        Tools --> Cli
        Fmt --> Cli
        Cli --- Cache
        Cli --> Sem
    end

    LLM <-->|"MCP · stdio"| Tools
    Sem -->|"boto3 (SigV4)"| Global["global.health.amazonaws.com"]
    Global -.-> Active["us-east-1 (active)"]
    Global -.-> Passive["us-east-2 (passive)"]
```

| Module | Responsibility |
|---|---|
| `server.py` | Defines the 18 MCP tools, validates input, turns failures into MCP errors |
| `client.py` | Health API access: paging (100 per page), batching, concurrency limit, caching, partial-result bookkeeping |
| `formatters.py` | Service-name resolution, markdown for events and entities, the "partial results" footer |
| `consts.py` | The few service-name aliases that cannot be derived (`Step Functions` → `STATES`) |
| `config.py` | Environment-variable settings |

## Request flow: "Is my instance affected?"

`find_events_for_resources` is the most involved tool. The Health API's `entityValues` filter on `DescribeEvents` is not an exact match and its `tags` filter is ignored, so matching goes through `DescribeAffectedEntities` and is re-checked on the server.

```mermaid
sequenceDiagram
    participant A as Assistant
    participant S as server.py
    participant C as HealthClient
    participant H as AWS Health API

    A->>S: find_events_for_resources(["i-0abc..."])
    S->>C: paginate(describe_events, open + upcoming)
    C->>H: DescribeEvents (100 per page)
    H-->>C: events (with lastUpdatedTime)
    S->>C: find_entities_for_values(event ARNs, values)
    par batches of 10 ARNs, up to 5 in flight
        C->>H: DescribeAffectedEntities
    end
    H-->>C: entities
    Note over C: Drop entities that do not match the requested<br/>values (PUBLIC events return a placeholder "UNKNOWN")
    S->>C: get_event_descriptions_batched(matches, lastUpdatedTime)
    alt cached for this lastUpdatedTime
        C-->>S: cached description
    else new or updated
        C->>H: DescribeEventDetails (10 per call)
        H-->>C: descriptions
    end
    S-->>A: markdown (+ "partial results" footer if any lookup failed)
```

## Failure handling

```mermaid
flowchart TD
    Call["Health API call"] --> OK{"succeeded?"}
    OK -->|yes| Use["use result"]
    OK -->|no| Opt{"caller opted in to<br/>partial results?"}
    Opt -->|no| Raise["raise → MCP tool error<br/>(isError = true)"]
    Opt -->|yes| Warn["record warning,<br/>do not cache the failure"]
    Warn --> Rest["return the rest of the answer<br/>with a partial-results footer"]
```

- Lookups raise by default. A tool passes a `warnings` list only when it can still give a useful answer without that lookup (for example one event's affected accounts inside a long listing).
- A failed lookup is never cached as an empty result.
- `find_events_for_resources` raises when nothing matched but some events could not be checked: "no event affects it" would otherwise be a guess.

## Design decisions

| Decision | Why |
|---|---|
| Cache descriptions per **(event ARN, lastUpdatedTime)** | AWS rewrites an event's description while it is open; keying on the ARN alone could show an old update. An ARN with no known `lastUpdatedTime` is always fetched fresh. |
| Service names resolved against the **live** `DescribeEventTypes` list | A static list rejected real services and accepted codes AWS does not use. A cheap per-name probe avoids waiting for the full scan on a cold start. |
| **Page size 100** on every paginated call | The API's default of 10 turned one scan into ~275 sequential requests. |
| **Server-side** account filtering (`awsAccountIds`) | One filtered call instead of one lookup per event. It includes `PUBLIC` events, which apply to every account. |
| **Global endpoint** with no region setting | The SDK's `us-east-1` resolves to `global.health.amazonaws.com`, which follows AWS's active/passive DNS failover. See [Regions and availability](README.md#regions-and-availability) for what is and is not verified. |
| Errors as **MCP tool errors** | Clients and agents can tell a failure from a result. |
| Only `Describe*` operations | Keeps the server read-only; the two mutating org operations are not exposed. |
