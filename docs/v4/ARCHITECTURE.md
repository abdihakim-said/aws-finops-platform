# ARCHITECTURE: v4 Real-Time Design, Diagrams and Event Contracts

Status: planning. Read [PRD.md](PRD.md) first. Safety rules are in [SECURITY-DESIGN.md](SECURITY-DESIGN.md).

## 1. Overview

v4 has three layers:

1. **Ingestion.** Cloud and Kubernetes signals are normalised into one event shape and put on an event bus.
2. **Agents.** Async Python workers run scoped, read-only agents. The Policy and Risk Reviewer checks each proposed plan. The result is a `SignedPlan` holding the unchanged v3 plan and its digest.
3. **Human control.** The live control plane and Slack or Teams show the plan. A named person approves or rejects. After approval, the isolated apply worker runs the live re-check and applies only what still matches. Every step is audited.

The bus is either Redis Streams or NATS JetStream. Both give durable, ordered, at-least-once delivery with consumer groups. Contracts below are written so either works.

## 2. Diagram 1: System architecture

```mermaid
flowchart TB
  subgraph L1["Layer 1: Real-time ingestion"]
    AWS["AWS EventBridge and CloudTrail"]
    AZ["Azure Event Grid and Activity Log"]
    GCP["GCP Pub/Sub and Audit Logs"]
    K8S["On-prem Kubernetes: OpenCost and Prometheus"]
    NORM["Event Normaliser: NormalizedEvent v1, dedupe"]
    BUS[("Event Bus: Redis Streams or NATS JetStream")]
    AWS --> NORM
    AZ --> NORM
    GCP --> NORM
    K8S --> NORM
    NORM --> BUS
  end

  subgraph L2["Layer 2: Scoped read-only agents (async Python and FastAPI workers)"]
    AN["Anomaly and Spike agent"]
    WS["Waste and Right-Sizing agent"]
    TCO["On-Prem vs Cloud TCO agent"]
    POL["Policy and Risk Reviewer"]
    SIGN["SignedPlan JSON and SHA-256 digest"]
    AN --> POL
    WS --> POL
    TCO --> POL
    POL --> SIGN
  end

  subgraph L3["Layer 3: Human control and opt-in apply"]
    UI["Live Control Plane UI over SSE or WebSocket"]
    CHAT["Slack and Teams alerts"]
    HUM{"Named human approval"}
    RC["Live re-check"]
    EXE["Opt-in Apply Executor"]
    AUD[("Immutable Audit Log")]
    UI --> HUM
    CHAT --> UI
    HUM -- "approve" --> RC
    HUM -- "reject" --> AUD
    RC -- "unchanged" --> EXE
    RC -- "changed or unconfirmed" --> AUD
    EXE --> AUD
  end

  BUS --> AN
  BUS --> WS
  BUS --> TCO
  SIGN --> UI
  SIGN --> CHAT
```

## 3. Diagram 2: Real-time sequence

```mermaid
sequenceDiagram
  autonumber
  participant SRC as Cloud or on-prem source
  participant NORM as Event Normaliser
  participant BUS as Event Bus
  participant AGT as Read-only agent
  participant POL as Policy and Risk Reviewer
  participant API as FastAPI SSE API
  participant UI as Control Plane UI
  participant HUM as Named approver
  participant EXE as Apply Executor
  participant AUD as Audit Log

  SRC->>NORM: raw event
  NORM->>NORM: normalise, validate, dedupe
  NORM->>BUS: publish finops.events.normalized
  BUS->>AGT: dispatch to consumer group
  AGT->>SRC: read-only describe and metrics calls
  AGT->>AGT: build v3-compatible plan
  AGT->>POL: proposed plan and trace
  POL->>POL: policy checks, compute digest, lock plan
  POL->>BUS: publish finops.plans.ready
  BUS->>API: plan ready
  API-->>UI: SSE plan.ready
  UI->>HUM: show plan, trace, digest
  HUM->>API: approve with name and digest
  API->>EXE: queue approved plan
  EXE->>EXE: verify digest, expiry, approver
  EXE->>SRC: live re-check each action (read-only)
  alt resource unchanged and not protected
    EXE->>SRC: apply action
    EXE->>AUD: outcome applied
  else changed, protected or unconfirmed
    EXE->>AUD: outcome skipped with reason
  end
  EXE-->>API: apply report
  API-->>UI: SSE plan.applied or plan.skipped
```

## 4. Diagram 3: Plan lifecycle

```mermaid
stateDiagram-v2
  [*] --> DETECTED
  DETECTED --> TRIAGING: agent picks up event
  TRIAGING --> PLAN_READY: plan built and policy passed
  TRIAGING --> REJECTED: policy failed
  PLAN_READY --> AWAITING_APPROVAL: pushed to UI and alerts
  AWAITING_APPROVAL --> RECHECKING: named approval with matching digest
  AWAITING_APPROVAL --> REJECTED: approver rejects or digest mismatch
  AWAITING_APPROVAL --> EXPIRED: past expires_at
  RECHECKING --> APPLIED: at least one action applied
  RECHECKING --> SKIPPED_DRIFT: every action skipped or preview only
  RECHECKING --> REJECTED: digest, account or expiry check failed
  APPLIED --> [*]
  SKIPPED_DRIFT --> [*]
  REJECTED --> [*]
  EXPIRED --> [*]
```

Outcome detail is kept per action, as in v3 (`applied`, `would_apply`, `skipped`, `failed`), and per plan in the audit log (`SKIPPED_PROTECTED`, `REJECTED_DIGEST_MISMATCH` and so on). See SECURITY-DESIGN.md section 6.

## 5. Sub-minute latency budgets

These are design targets, not measured results. The replay harness in TEST-PLAN.md measures them.

| Stage | Starts | Ends | Target |
|---|---|---|---|
| Ingest | Raw event received by the normaliser | `NormalizedEvent` published | < 5 s |
| Bus dispatch | Normalised event published | Agent worker receives it | < 2 s |
| Agent triage | Agent receives event | Proposed plan built | < 30 s |
| Policy and digest | Proposed plan handed to reviewer | `SignedPlan` stored and locked | < 3 s |
| SSE push | `SignedPlan` stored | `plan.ready` delivered to connected UI clients | < 1 s |
| **Event to human alert** | Raw event received | UI and Slack or Teams alert delivered | **< 60 s** |
| Approval to apply | Approval accepted | Apply report written | < 10 s |

Notes:

- The clock starts when the platform receives the event. Provider delivery delay (for example CloudTrail to EventBridge) is measured separately and reported, not hidden.
- Agent triage is capped at 30 s. If a read call is slow, the agent records a partial trace and the finding is marked unconfirmed rather than guessed.
- LLM calls, if enabled, run with their own timeout inside the triage budget. A timeout falls back to deterministic output.

## 6. JSON data contracts

All schemas use JSON Schema draft 2020-12. Timestamps are RFC 3339 in UTC. Unknown fields are rejected (`"additionalProperties": false`) unless stated.

### 6.1 `NormalizedEvent` v1

Schema:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://finops.local/schemas/normalized-event.v1.json",
  "title": "NormalizedEvent v1",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "event_id", "dedupe_key", "provider", "source", "event_type", "account_scope", "region", "resource", "occurred_at", "received_at", "raw_ref"],
  "properties": {
    "schema_version": { "const": "finops.normalized_event.v1" },
    "event_id": { "type": "string", "minLength": 1, "description": "Unique id assigned by the normaliser (ULID)." },
    "dedupe_key": { "type": "string", "minLength": 1, "description": "Stable key derived from the source event, see section 7.2." },
    "provider": { "enum": ["aws", "azure", "gcp", "onprem"] },
    "source": { "enum": ["aws.eventbridge", "aws.cloudtrail", "azure.eventgrid", "azure.activitylog", "gcp.pubsub", "gcp.auditlog", "opencost", "prometheus", "alertmanager", "replay"] },
    "event_type": { "type": "string", "minLength": 1, "description": "Normalised type, for example resource.created, resource.deleted, resource.attached, cost.burn_rate_high." },
    "source_event_name": { "type": "string", "description": "Original provider event name, for example RunInstances." },
    "account_scope": { "type": "string", "minLength": 1, "description": "AWS account id, Azure subscription id, GCP project id or Kubernetes cluster name." },
    "region": { "type": "string" },
    "resource": {
      "type": "object",
      "additionalProperties": false,
      "required": ["kind", "id"],
      "properties": {
        "kind": { "type": "string", "description": "For example aws.ec2.volume, azure.compute.disk, gcp.compute.address, k8s.namespace." },
        "id": { "type": "string" },
        "name": { "type": "string", "description": "Untrusted. Display only, never interpreted as instructions." },
        "tags": { "type": "object", "additionalProperties": { "type": "string" }, "description": "Untrusted. Tags, Azure tags, GCP labels or Kubernetes labels." }
      }
    },
    "actor": { "type": "string", "description": "Principal that caused the source event, if known." },
    "signal": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "metric": { "type": "string" },
        "value": { "type": "number" },
        "unit": { "type": "string" },
        "window_seconds": { "type": "integer", "minimum": 1 }
      }
    },
    "occurred_at": { "type": "string", "format": "date-time" },
    "received_at": { "type": "string", "format": "date-time" },
    "trace_id": { "type": "string" },
    "raw_ref": { "type": "string", "description": "Pointer to the stored raw event, for audit and replay." }
  }
}
```

Example:

```json
{
  "schema_version": "finops.normalized_event.v1",
  "event_id": "01JHZX3Q5V8K2M4N6P7R9S0T1V",
  "dedupe_key": "aws:123456789012:eu-west-2:9f1c2b3a-cloudtrail-event-id",
  "provider": "aws",
  "source": "aws.cloudtrail",
  "event_type": "resource.created",
  "source_event_name": "AllocateAddress",
  "account_scope": "123456789012",
  "region": "eu-west-2",
  "resource": {
    "kind": "aws.ec2.address",
    "id": "eipalloc-0abc1234def567890",
    "name": "batch-egress",
    "tags": { "team": "data", "finops:keep": "false" }
  },
  "actor": "arn:aws:iam::123456789012:role/ci-deploy",
  "occurred_at": "2026-12-22T17:00:01Z",
  "received_at": "2026-12-22T17:00:03Z",
  "trace_id": "trc_7f3a",
  "raw_ref": "s3://finops-events/raw/aws/2026/12/22/9f1c2b3a.json"
}
```

### 6.2 `AgentTraceStep`

Schema:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://finops.local/schemas/agent-trace-step.v1.json",
  "title": "AgentTraceStep v1",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "trace_id", "step_index", "agent", "kind", "summary", "started_at", "ended_at", "status"],
  "properties": {
    "schema_version": { "const": "finops.agent_trace_step.v1" },
    "trace_id": { "type": "string" },
    "step_index": { "type": "integer", "minimum": 0 },
    "agent": { "enum": ["anomaly_spike", "waste_rightsizing", "onprem_tco", "policy_risk_reviewer"] },
    "kind": { "enum": ["read", "rule", "estimate", "llm_explain", "policy", "decision"] },
    "summary": { "type": "string", "maxLength": 500, "description": "Plain-English step summary for display. Untrusted strings are escaped." },
    "inputs": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["ref"],
        "properties": {
          "ref": { "type": "string", "description": "Event id, resource id or stored object pointer." },
          "operation": { "type": "string", "description": "Read-only API call, for example ec2:DescribeAddresses." }
        }
      }
    },
    "outputs": { "type": "object", "description": "Structured result, for example finding ids or estimated monthly cost." },
    "llm_used": { "type": "boolean", "default": false },
    "started_at": { "type": "string", "format": "date-time" },
    "ended_at": { "type": "string", "format": "date-time" },
    "status": { "enum": ["ok", "partial", "timeout", "error", "fallback"] }
  }
}
```

Example:

```json
{
  "schema_version": "finops.agent_trace_step.v1",
  "trace_id": "trc_7f3a",
  "step_index": 2,
  "agent": "waste_rightsizing",
  "kind": "read",
  "summary": "Checked whether the new Elastic IP is associated with anything.",
  "inputs": [{ "ref": "eipalloc-0abc1234def567890", "operation": "ec2:DescribeAddresses" }],
  "outputs": { "associated": false, "kept": false },
  "llm_used": false,
  "started_at": "2026-12-22T17:00:05Z",
  "ended_at": "2026-12-22T17:00:06Z",
  "status": "ok"
}
```

### 6.3 `SignedPlan` v4

Design points, taken from the v3 code on branch `cursor/v3-multicloud-ai-d742`:

- The v3 plan JSON holds `plan_id`, `account_id`, `regions`, `findings`, `created_at`, `expires_at`, `notes` and `cloud`. `cloud` is left out when it is `aws`, so AWS plans stay identical to v2.
- Each finding holds `check`, `region`, `resource_id`, `summary`, `monthly_saving_usd`, `action`, `detail` and `cloud`. An `action` holds `type`, `region`, `resource_id`, `params`, `id` and `cloud`.
- The v3 digest is `sha256(canonical_json)[:16]`, where canonical JSON is `json.dumps(..., indent=2, sort_keys=True)`. It's 16 hex characters, not the full 64. v4 keeps this rule so v3 apply still accepts v4 plans.
- v3 `Plan.from_json` fails on unknown top-level fields. So every v4 field lives in the outer envelope, and `plan` is the untouched v3 document.
- v3 has no `actionable` or `report_only` fields. They're derived: a finding is actionable if it has an `action`. v4 lists them in the envelope as finding references.

Schema:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://finops.local/schemas/signed-plan.v4.json",
  "title": "SignedPlan v4",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "plan_id", "digest_sha256", "digest_algorithm", "provider", "plan", "findings", "actionable", "report_only", "trigger", "policy", "state", "created_at", "expires_at"],
  "properties": {
    "schema_version": { "const": "finops.signed_plan.v4" },
    "plan_id": { "type": "string", "description": "Same value as plan.plan_id." },
    "digest_sha256": { "type": "string", "pattern": "^[0-9a-f]{16}$", "description": "v3 digest: first 16 hex characters of SHA-256 over the canonical v3 plan JSON." },
    "digest_full_sha256": { "type": "string", "pattern": "^[0-9a-f]{64}$", "description": "Optional full SHA-256 of the same canonical JSON, for audit only." },
    "digest_algorithm": { "const": "sha256-canonical-json-hex16-v3" },
    "provider": { "enum": ["aws", "azure", "gcp", "onprem"] },
    "plan": { "type": "object", "description": "Unchanged v3 plan JSON. Must load with v3 Plan.from_json." },
    "findings": { "type": "array", "description": "Copy of plan.findings for readers that don't parse the v3 document.", "items": { "type": "object" } },
    "actionable": { "type": "array", "items": { "type": "string" }, "description": "Action ids (action.id) that may run after approval and live re-check." },
    "report_only": { "type": "array", "items": { "type": "string" }, "description": "Finding references for findings without an action, as check:region:resource_id." },
    "trigger": {
      "type": "object",
      "additionalProperties": false,
      "required": ["kind"],
      "properties": {
        "kind": { "enum": ["event", "schedule", "manual", "replay"] },
        "event_ids": { "type": "array", "items": { "type": "string" } },
        "trace_id": { "type": "string" }
      }
    },
    "agents": { "type": "array", "items": { "enum": ["anomaly_spike", "waste_rightsizing", "onprem_tco", "policy_risk_reviewer"] } },
    "policy": {
      "type": "object",
      "additionalProperties": false,
      "required": ["result", "checked_at"],
      "properties": {
        "result": { "enum": ["pass", "fail"] },
        "violations": { "type": "array", "items": { "type": "string" } },
        "risk_flags": { "type": "array", "items": { "type": "string" }, "description": "Advisory only." },
        "checked_at": { "type": "string", "format": "date-time" }
      }
    },
    "explanation": { "type": "string", "description": "Optional advisory text from finops explain or an agent LLM step." },
    "state": { "enum": ["PLAN_READY", "AWAITING_APPROVAL", "RECHECKING", "APPLIED", "SKIPPED_DRIFT", "REJECTED", "EXPIRED"] },
    "created_at": { "type": "string", "format": "date-time" },
    "expires_at": { "type": "string", "format": "date-time", "description": "Never later than created_at plus 7 days." },
    "locked_at": { "type": "string", "format": "date-time", "description": "When the digest was computed and the plan stored as immutable." }
  }
}
```

"Signed" here means locked by digest, as in v3: the approver supplies the digest, and apply recomputes it. v4.0 doesn't add a cryptographic signature. If one is added later, it covers the same canonical JSON and doesn't change the v3 digest.

Example (AWS):

```json
{
  "schema_version": "finops.signed_plan.v4",
  "plan_id": "3f9a1c2b7d4e",
  "digest_sha256": "23f93e795a70dfee",
  "digest_algorithm": "sha256-canonical-json-hex16-v3",
  "provider": "aws",
  "plan": {
    "account_id": "123456789012",
    "created_at": "2026-12-22T17:00:20+00:00",
    "expires_at": "2026-12-29T17:00:20+00:00",
    "findings": [
      {
        "action": {
          "id": "release_address:eu-west-2:eipalloc-0abc1234def567890",
          "params": {},
          "region": "eu-west-2",
          "resource_id": "eipalloc-0abc1234def567890",
          "type": "release_address"
        },
        "check": "unattached_eip",
        "detail": {},
        "monthly_saving_usd": 3.65,
        "region": "eu-west-2",
        "resource_id": "eipalloc-0abc1234def567890",
        "summary": "Elastic IP is not associated with anything"
      },
      {
        "action": null,
        "check": "idle_sagemaker_endpoint",
        "detail": {},
        "monthly_saving_usd": null,
        "region": "eu-west-2",
        "resource_id": "scoring-endpoint",
        "summary": "Zero invocations over 14 days"
      }
    ],
    "notes": [],
    "plan_id": "3f9a1c2b7d4e",
    "regions": [
      "eu-west-2"
    ]
  },
  "findings": [
    {
      "action": {
        "id": "release_address:eu-west-2:eipalloc-0abc1234def567890",
        "params": {},
        "region": "eu-west-2",
        "resource_id": "eipalloc-0abc1234def567890",
        "type": "release_address"
      },
      "check": "unattached_eip",
      "detail": {},
      "monthly_saving_usd": 3.65,
      "region": "eu-west-2",
      "resource_id": "eipalloc-0abc1234def567890",
      "summary": "Elastic IP is not associated with anything"
    },
    {
      "action": null,
      "check": "idle_sagemaker_endpoint",
      "detail": {},
      "monthly_saving_usd": null,
      "region": "eu-west-2",
      "resource_id": "scoring-endpoint",
      "summary": "Zero invocations over 14 days"
    }
  ],
  "actionable": [
    "release_address:eu-west-2:eipalloc-0abc1234def567890"
  ],
  "report_only": [
    "idle_sagemaker_endpoint:eu-west-2:scoring-endpoint"
  ],
  "trigger": {
    "kind": "event",
    "event_ids": [
      "01JHZX3Q5V8K2M4N6P7R9S0T1V"
    ],
    "trace_id": "trc_7f3a"
  },
  "agents": [
    "anomaly_spike",
    "waste_rightsizing",
    "policy_risk_reviewer"
  ],
  "policy": {
    "result": "pass",
    "violations": [],
    "risk_flags": [],
    "checked_at": "2026-12-22T17:00:21Z"
  },
  "state": "AWAITING_APPROVAL",
  "created_at": "2026-12-22T17:00:20Z",
  "expires_at": "2026-12-29T17:00:20Z",
  "locked_at": "2026-12-22T17:00:21Z"
}
```

The example follows real v3 output: the cloud field is left out inside the AWS plan. The envelope findings array repeats plan.findings. The digest shown is the real v3 digest of the inner plan, checked by loading it with the v3 code.

For Azure and GCP, the inner plan keeps `"cloud": "azure"` or `"cloud": "gcp"`, and action ids are prefixed, for example `azure:release_address:...`.

For `onprem` in v4.2, TCO findings are report-only, so `actionable` is empty. The inner plan uses `"cloud": "onprem"` only if the v3 model is extended to accept it. Until then, on-prem reports are stored as a separate report document that reuses the same envelope fields.

### 6.4 `SSEEvent` payloads

Framing follows the SSE standard. `id` is a monotonic stream id so clients can resume with `Last-Event-ID`. `event` is the type. `data` is one JSON object.

```text
id: 1042
event: plan.ready
data: {"schema_version":"finops.sse.v1","type":"plan.ready","at":"2026-12-22T17:00:21Z","plan_id":"3f9a1c2b7d4e"}

```

Common envelope for every `data` object: `schema_version` (`finops.sse.v1`), `type`, `at`, and optionally `trace_id`.

| Type | Sent when | Extra fields in `data` |
|---|---|---|
| `event.ingested` | A normalised event is accepted | `event_id`, `provider`, `event_type`, `account_scope`, `region`, `resource` (`kind`, `id`) |
| `agent.trace` | An agent finishes a step | `trace_id`, `step` (an `AgentTraceStep`) |
| `plan.ready` | A plan passes policy and is locked | `plan_id`, `digest_sha256`, `provider`, `actionable_count`, `report_only_count`, `estimated_monthly_saving_usd`, `expires_at`, `state` |
| `plan.recheck` | Live re-check finishes for an action | `plan_id`, `action_id`, `result` (`unchanged`, `changed`, `protected`, `unconfirmed`), `reason` |
| `plan.applied` | An action was applied | `plan_id`, `action_id`, `approved_by`, `provider_request_id` |
| `plan.skipped` | An action was skipped, or the plan ended in `SKIPPED_DRIFT` | `plan_id`, `action_id` (optional for plan level), `reason`, `outcome` (`SKIPPED_DRIFT`, `SKIPPED_PROTECTED`, `SKIPPED_UNCONFIRMED`, `PREVIEW_ONLY`) |

Examples:

```json
{ "schema_version": "finops.sse.v1", "type": "event.ingested", "at": "2026-12-22T17:00:03Z", "trace_id": "trc_7f3a", "event_id": "01JHZX3Q5V8K2M4N6P7R9S0T1V", "provider": "aws", "event_type": "resource.created", "account_scope": "123456789012", "region": "eu-west-2", "resource": { "kind": "aws.ec2.address", "id": "eipalloc-0abc1234def567890" } }
```

```json
{ "schema_version": "finops.sse.v1", "type": "agent.trace", "at": "2026-12-22T17:00:06Z", "trace_id": "trc_7f3a", "step": { "schema_version": "finops.agent_trace_step.v1", "trace_id": "trc_7f3a", "step_index": 2, "agent": "waste_rightsizing", "kind": "read", "summary": "Checked whether the new Elastic IP is associated with anything.", "inputs": [{ "ref": "eipalloc-0abc1234def567890", "operation": "ec2:DescribeAddresses" }], "outputs": { "associated": false, "kept": false }, "llm_used": false, "started_at": "2026-12-22T17:00:05Z", "ended_at": "2026-12-22T17:00:06Z", "status": "ok" } }
```

```json
{ "schema_version": "finops.sse.v1", "type": "plan.ready", "at": "2026-12-22T17:00:21Z", "trace_id": "trc_7f3a", "plan_id": "3f9a1c2b7d4e", "digest_sha256": "23f93e795a70dfee", "provider": "aws", "actionable_count": 1, "report_only_count": 1, "estimated_monthly_saving_usd": 3.65, "expires_at": "2026-12-29T17:00:20Z", "state": "AWAITING_APPROVAL" }
```

```json
{ "schema_version": "finops.sse.v1", "type": "plan.recheck", "at": "2026-12-22T17:05:02Z", "plan_id": "3f9a1c2b7d4e", "action_id": "release_address:eu-west-2:eipalloc-0abc1234def567890", "result": "changed", "reason": "address is now associated" }
```

```json
{ "schema_version": "finops.sse.v1", "type": "plan.applied", "at": "2026-12-22T17:05:03Z", "plan_id": "3f9a1c2b7d4e", "action_id": "modify_volume:eu-west-2:vol-0123", "approved_by": "Jane Doe", "provider_request_id": "req-7c1e" }
```

```json
{ "schema_version": "finops.sse.v1", "type": "plan.skipped", "at": "2026-12-22T17:05:03Z", "plan_id": "3f9a1c2b7d4e", "action_id": "release_address:eu-west-2:eipalloc-0abc1234def567890", "reason": "address is now associated", "outcome": "SKIPPED_DRIFT" }
```

## 7. Event bus topics and consumer groups

### 7.1 Topics

Redis Streams uses the names as stream keys. NATS JetStream uses them as subjects, with `>` for wildcards.

| Topic | Publisher | Consumers (group) | Payload | Retention |
|---|---|---|---|---|
| `finops.events.raw` | Source adapters (EventBridge, Event Grid, Pub/Sub, Alertmanager, replay) | `normalisers` | Provider-native event plus source metadata | 7 days |
| `finops.events.normalized` | Event Normaliser | `agents.anomaly`, `agents.waste`, `agents.tco`, `api.stream` | `NormalizedEvent` v1 | 7 days |
| `finops.agents.trace` | Agent workers | `api.stream`, `audit.writer` | `AgentTraceStep` | 7 days |
| `finops.plans.proposed` | Anomaly, Waste and TCO agents | `policy.reviewer` | Proposed v3 plan JSON plus trace id | 7 days |
| `finops.plans.ready` | Policy and Risk Reviewer | `api.stream`, `notify.slack`, `notify.teams`, `notify.sns`, `audit.writer` | `SignedPlan` v4 | 30 days |
| `finops.approvals` | API approval endpoint | `apply.executor`, `audit.writer` | Approval or rejection record: plan id, digest, approver name, decision, time, nonce | 30 days |
| `finops.audit.log` | All components through the audit writer | `audit.archive` | Audit record (SECURITY-DESIGN.md section 6) | Append-only, archived to write-once storage |

Each consumer group tracks its own position, so a slow notifier never blocks agents.

### 7.2 Idempotency and deduplication

Delivery is at-least-once, so every consumer must be idempotent.

| Key | Built from | Used for |
|---|---|---|
| Raw dedupe key | AWS: `aws:<account>:<region>:<CloudTrail eventID or EventBridge id>`. Azure: `azure:<subscription>:<eventDataId>`. GCP: `gcp:<project>:<insertId>`. OpenCost or Prometheus: `onprem:<cluster>:<kind>:<id>:<window_start>`. | Dropping duplicate source deliveries in the normaliser |
| `dedupe_key` | The raw dedupe key above, stored on `NormalizedEvent` | Consumer-side dedupe with a TTL of at least 24 hours |
| Investigation key | `<provider>:<account_scope>:<region>:<resource.kind>:<resource.id>:<event_type>` plus a coalescing window (default 5 minutes) | Merging bursts about the same resource into one investigation |
| Plan key | `<investigation key>:<check set version>` | Not creating a second open plan for the same resource and checks |
| Approval nonce | Random value issued with the plan view, single use | Stopping replayed approvals (SECURITY-DESIGN.md section 5) |
| Apply key | `<plan_id>:<digest_sha256>:<action_id>` | Making sure an approved action runs at most once |

Rules:

- A consumer acknowledges a message only after its output is written. On restart it may see the message again and must produce the same result.
- Dedupe state lives in the bus backend (Redis keys with TTL, or JetStream duplicate windows plus a consumer-side store).
- The scheduled v3 scan stays on, so an event lost before it reached the bus is still found later.

## 8. Components and deployment

| Component | Runtime | Credentials |
|---|---|---|
| Source adapters and Event Normaliser | Async Python | Read raw events from the queue or webhook only |
| Agent workers | Async Python | Read-only cloud and cluster credentials |
| Policy and Risk Reviewer | Async Python | None to cloud. Reads and writes plan storage |
| FastAPI API and SSE stream | FastAPI | Read plans, write approvals |
| Apply Executor | Separate worker, or the v3 apply Lambda on AWS | Scoped write credentials, opt-in |
| Web UI | Static app served by FastAPI or beside it | Through the API only |

The v3 AWS Lambda and SNS path keeps running. v4 can publish to the same SNS topic.
