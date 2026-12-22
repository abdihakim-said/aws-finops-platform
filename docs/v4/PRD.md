# PRD: v4 Real-Time Agent-Driven FinOps Control Plane

Status: planning. Companion docs: [README.md](README.md), [ARCHITECTURE.md](ARCHITECTURE.md), [SECURITY-DESIGN.md](SECURITY-DESIGN.md), [TEST-PLAN.md](TEST-PLAN.md).

## 1. Problem statement

**Cloud is expensive and unpredictable.** Idle disks, forgotten public IPs, unused AI and GPU endpoints and sudden traffic or job spikes all keep charging. Teams that have seen, or heard of, a runaway bill often decide the safer option is to stay where they are.

**Why companies stay stuck on-prem.** Many on-prem and hybrid teams know what their hardware costs because it's already bought. A cloud bill moves every month and depends on usage they can't see in real time. Without a clear view of what a workload would cost in the cloud, and without guardrails that catch waste on Day 1, a migration feels like handing over a blank cheque. So migrations stall, or run half-way and leave duplicate spend on both sides.

**Why nightly or weekly batch cost scripts miss spikes.** A batch job looks at yesterday, or last week. A GPU endpoint left running on Monday morning, or a forgotten fleet of public IPs, keeps charging until the next run. Provider cost data itself lags by hours. So the first time many teams see a spike is on the invoice, when the money is already spent.

**Why fully autonomous auto-delete bots are unacceptable in production.** Removing waste safely is harder than finding it. A bot that deletes on its own can remove a snapshot that now backs an AMI, release an address that was just attached, or stop a database that only looks idle mid-month. The account also changes between detection and action. One wrong delete costs more than the waste it saved, and it destroys trust in the tool. v3 solved this with plan, digest, named approval and live re-check. v4 keeps that and makes detection fast.

## 2. Goals

1. Detect cost-relevant changes within a minute of the event reaching the platform (design target, see ARCHITECTURE.md section 4).
2. Let read-only agents investigate and explain findings, with zero ability to change infrastructure.
3. Give on-prem and hybrid teams a cost readiness view before and during a migration.
4. Give approvers a live, clear view of each plan, its agent trace and its risks, and a one-click Approve or Reject that still needs their name and the plan digest.
5. Keep every v3 safety guarantee and every v3 command working.

## 3. Target personas

| Persona | Situation | What they need from v4 | Success looks like |
|---|---|---|---|
| **Platform / SRE Lead** | Runs AWS, Azure or GCP estates, often on call | Fast alerts on spend spikes and new waste, plans they can trust, no surprise changes | Hears about a spike in minutes, approves safe fixes in one place, nothing changes without approval |
| **Hybrid / On-Prem Migration Architect** | Plans or runs a move from on-prem or Kubernetes to cloud | A like-for-like cost view from OpenCost and Prometheus, right-sizing advice, Day-1 guardrails switched on before workloads land | Can show a cost comparison with stated assumptions, and lands workloads with keep tags, budgets and report-only scans already in place |
| **FinOps / Engineering Manager** | Owns the budget and reports to leadership | A clear audit trail, named approvals, honest savings figures, trend of waste found and removed | Can answer who approved what, when, and what was skipped and why |

## 4. Functional requirements

IDs are stable. Tests in TEST-PLAN.md refer to them.

### 4.1 Real-time ingestion

| ID | Requirement | Phase |
|---|---|---|
| FR-ING-1 | Accept AWS events from EventBridge, including CloudTrail API calls delivered through EventBridge, such as `RunInstances`, `CreateVolume`, `AllocateAddress` and `CreateEndpoint`. | v4.0 |
| FR-ING-2 | Accept Azure Activity Log events delivered through Event Grid. | v4.0 |
| FR-ING-3 | Accept Google Cloud Audit Log events delivered through Pub/Sub. | v4.0 |
| FR-ING-4 | Accept on-prem and Kubernetes cost and usage signals from OpenCost and Prometheus, polled or pushed through Alertmanager webhooks. | v4.2 (contract defined in v4.0) |
| FR-ING-5 | Normalise every source into one `NormalizedEvent` v1 shape (ARCHITECTURE.md section 5.1). | v4.0 |
| FR-ING-6 | Drop duplicate deliveries using a stable deduplication key, and keep processing idempotent. | v4.0 |
| FR-ING-7 | Treat all event content, including tags, names and annotations, as untrusted data. | v4.0 |
| FR-ING-8 | Keep the v3 scheduled scan as a safety net, so missed events are still found on the next scan. | v4.0 |

### 4.2 Scoped read-only agents

All agents are read-only. None holds write credentials. None can approve or apply. Deterministic rules decide what goes in a plan. An LLM, if configured, only adds explanation.

| ID | Agent | Does | Output | Phase |
|---|---|---|---|---|
| FR-AGT-1 | **Anomaly and Spike** | Reacts to creation and scaling events and burn-rate signals. Works out what changed, when, and the estimated cost rate, using the same honest pricing rules as v3. | Trace plus findings, report-only unless a v3 actionable check applies | v4.0 |
| FR-AGT-2 | **Waste and Right-Sizing** | Runs the existing v3 checks for the affected scope: orphaned snapshots, unattached addresses, gp2 to gp3, unattached disks, idle load balancers, idle databases, idle AI and GPU endpoints, rightsizing. | A v3-compatible plan | v4.0 |
| FR-AGT-3 | **On-Prem vs Cloud TCO** | Compares on-prem or Kubernetes workload cost from OpenCost and Prometheus with estimated cloud cost for a right-sized target, listing every assumption. | Report-only readiness findings and a TCO note | v4.2 |
| FR-AGT-4 | **Policy and Risk Reviewer** | Checks each proposed plan against policy: keep markers, report-only rules, action allow-list, expiry, scope. Adds risk flags in the style of `finops explain`. | Policy result attached to the plan, advisory risk flags | v4.0 |

| ID | Requirement | Phase |
|---|---|---|
| FR-AGT-5 | Every agent step is recorded as an `AgentTraceStep` so a person can see what was read and why a finding was raised. | v4.0 |
| FR-AGT-6 | If an LLM is configured and fails or times out, the agent falls back to deterministic output. Plans and digests never depend on the LLM. | v4.0 |
| FR-AGT-7 | Plans that fail policy are not offered for approval. The failure is shown and audited. | v4.0 |

### 4.3 Live control-plane UI

| ID | Requirement | Phase |
|---|---|---|
| FR-UI-1 | FastAPI serves a live stream over Server-Sent Events, with WebSocket as an optional alternative carrying the same payloads. | v4.0 (API), v4.1 (UI) |
| FR-UI-2 | Live feed of ingested events, agent traces and plan state changes. | v4.1 |
| FR-UI-3 | Plan detail shows findings split into actionable and report-only, estimated savings with v3's honesty rules, the digest, expiry and policy result. | v4.1 |
| FR-UI-4 | Agent investigation trace shown step by step for each plan. | v4.1 |
| FR-UI-5 | One-click Approve or Reject. Approve requires the approver's name and shows the digest being approved. The server checks the digest, expiry and policy before queueing apply. | v4.1 |
| FR-UI-6 | After approval, the UI shows the live re-check result per action: applied, skipped with reason, or failed. | v4.1 |
| FR-UI-7 | Apply stays opt-in. If apply is disabled in deployment, Approve records the approval and runs a preview re-check only. | v4.1 |
| FR-UI-8 | The UI is read-only for anyone not signed in as an approver. Authentication and roles are defined in SECURITY-DESIGN.md. | v4.1 |

### 4.4 Notifications

| ID | Requirement | Phase |
|---|---|---|
| FR-NOT-1 | Send Slack and Microsoft Teams alerts when a plan is ready, including plan id, digest, provider, counts of actionable and report-only findings and a link to the plan in the UI. | v4.1 |
| FR-NOT-2 | Notifications never approve or apply. Approval links open the UI, where the named approval happens. | v4.1 |
| FR-NOT-3 | Group repeated alerts for the same resource within a configurable window, to avoid alert fatigue. | v4.1 |
| FR-NOT-4 | Keep the v3 SNS email path working. | v4.0 |

### 4.5 On-prem and migration guardrails

| ID | Requirement | Phase |
|---|---|---|
| FR-MIG-1 | Read Kubernetes allocation data from OpenCost and usage from Prometheus, with read-only credentials. | v4.2 |
| FR-MIG-2 | Show on-prem cost against estimated cloud cost per namespace or workload, with assumptions listed and no figure shown when it can't be stated honestly. | v4.2 |
| FR-MIG-3 | Day-1 guardrails for a landing zone: keep labels honoured, report-only first scan, budget alerts and event ingestion switched on before workloads arrive. | v4.2 |
| FR-MIG-4 | Honour `finops-keep=true` as a Kubernetes label, checked at detection and at live re-check. | v4.2 |

## 5. Non-goals

- **No autonomous infrastructure mutation without human approval.** No agent, schedule or policy can apply a change on its own.
- **No billing-account takeover.** v4 doesn't change billing accounts, payment methods, commitments, Savings Plans, reserved instances or organisation billing settings.
- **No SaaS multi-tenant billing platform in v4.0.** v4 runs in the customer's own environment, like v3.
- No automatic deletion of disks, databases, load balancers or AI and GPU endpoints. These stay report-only, as in v3.
- No replacing the v3 CLI, Lambda handlers or Terraform module.
- No commitment purchasing recommendations in v4.

## 6. Phased scope and acceptance criteria

### v4.0: Event bus, read-only agents and FastAPI SSE API

Scope: FR-ING-1, 2, 3, 5, 6, 7, 8; FR-AGT-1, 2, 4, 5, 6, 7; FR-UI-1; FR-NOT-4.

Acceptance criteria:

1. Synthetic AWS, Azure and GCP events fed to the local bus produce a `NormalizedEvent` that validates against the v1 schema.
2. A duplicate event delivered twice produces one normalised event and one plan.
3. The Waste and Right-Sizing agent produces a plan whose inner JSON loads with v3 `Plan.from_json` and whose digest matches v3 `Plan.digest()`.
4. The Policy and Risk Reviewer blocks plans with a keep-marked actionable resource or a non-allow-listed action.
5. `GET /v1/stream` emits `event.ingested`, `agent.trace` and `plan.ready` in order for a replayed scenario.
6. Replay scenario `burn-rate-spike` reaches `plan.ready` within 60 seconds of ingestion, measured by the harness, with no cloud credentials.
7. All 72 v3 tests still pass, and v3 CLI commands behave as before.
8. Agent workers run with read-only credentials only, shown by the permission tests in TEST-PLAN.md.

### v4.1: Modern web control plane and Slack/Teams

Scope: FR-UI-2 to FR-UI-8; FR-NOT-1 to FR-NOT-3.

Acceptance criteria:

1. The live feed updates without a page refresh when events, traces and plans arrive.
2. Approve without a name is refused. Approve with a digest that doesn't match is refused and audited as `REJECTED_DIGEST_MISMATCH`.
3. After approval, each action shows applied, skipped with reason, or failed, matching the v3 apply report.
4. A resource that changed after planning shows as skipped, and the plan ends in `SKIPPED_DRIFT` if no action applied.
5. With apply disabled, Approve produces a preview only and changes nothing.
6. Slack and Teams messages contain plan id, digest and a link, and no button or link can approve or apply.
7. Reject moves the plan to `REJECTED` and writes an audit record.

### v4.2: On-prem / OpenCost TCO and Day-1 migration guardrails

Scope: FR-ING-4; FR-AGT-3; FR-MIG-1 to FR-MIG-4.

Acceptance criteria:

1. OpenCost and Prometheus fixtures produce on-prem events that validate against `NormalizedEvent` v1.
2. The TCO agent produces a per-namespace comparison with listed assumptions, and marks figures unknown rather than guessing.
3. All TCO findings are report-only.
4. A Kubernetes resource labelled `finops-keep=true` is never proposed for action, and is skipped at re-check if labelled after planning.
5. The Day-1 guardrail checklist can be run against a target account or subscription in report-only mode and reports what is missing.

## 7. User journey: on-prem to right-sized cloud

```mermaid
flowchart LR
  A["On-prem or hybrid estate"] --> B["Connect OpenCost and Prometheus (read-only)"]
  B --> C["On-prem vs Cloud TCO agent: cost readiness view"]
  C --> D{"Ready to migrate?"}
  D -- "not yet" --> E["Right-size on-prem workloads, review again"]
  E --> C
  D -- "yes" --> F["Day-1 guardrails: keep labels, budgets, report-only first scan, event ingestion"]
  F --> G["Land right-sized workloads in AWS, Azure or GCP"]
  G --> H["Real-time events to read-only agents"]
  H --> I["Plan, digest and policy review"]
  I --> J{"Named human approval"}
  J -- "reject" --> K["Rejected and audited"]
  J -- "approve" --> L["Live re-check, then opt-in apply"]
  L --> M["Right-sized cloud with audit trail"]
  M --> H
```

## 8. Open questions

1. Which event bus first: Redis Streams or NATS JetStream? The contracts in ARCHITECTURE.md work for both.
2. Should real-time spike plans expire sooner than the v3 default of 7 days? Proposal: configurable, never longer than 7 days.
3. Which identity provider signs in approvers to the web UI?
