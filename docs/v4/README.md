# FinOps Control Plane v4: Real-Time Agent-Driven Specification Pack

Status: planning only. Nothing in this pack is built yet. No v4 code exists in `abdihakim-said/aws-finops-platform` today.

## What this pack is

This pack specifies **v4 of `aws-finops-platform`**: a real-time, agent-driven FinOps control plane for AWS, Azure, Google Cloud and on-prem Kubernetes.

The problem it answers is simple. Cloud is expensive and hard to predict, so a lot of companies stay stuck on-prem, or stall a hybrid migration, because they don't trust their spend controls. v3 finds waste safely, but it runs on a schedule (weekly on AWS). By the time a weekly scan runs, a spend spike may already have burned through a budget. v4 keeps the v3 safety model and adds:

- sub-minute detection from live cloud and Kubernetes events,
- four scoped, read-only FinOps agents that investigate and propose, but never change anything,
- on-prem and Kubernetes cost readiness through OpenCost and Prometheus,
- a live web control plane where a named person approves or rejects each plan, with a live re-check before any change.

## Reading order

1. [PRD.md](PRD.md): why, for whom, what, and what we won't build.
2. [ARCHITECTURE.md](ARCHITECTURE.md): the three layers, diagrams, latency budgets, JSON contracts and bus topics.
3. [SECURITY-DESIGN.md](SECURITY-DESIGN.md): trust boundaries, safety invariants, least-privilege permissions and the threat model.
4. [TEST-PLAN.md](TEST-PLAN.md): test pyramid, race conditions, the replay harness and the Definition of Done.

## How v4 builds on v3 without breaking the safety contract

v3's contract is: **scan (read-only) -> plan -> SHA-256 digest -> named approval -> live re-check -> opt-in apply**, with `finops:keep=true` (GCP label `finops-keep`) as a hard deny, report-only findings for high-risk resources, and `finops explain` as advisory only.

v4 keeps every part of that. It only changes how a plan gets started and where a person approves it.

| v3 today | v4 change | Safety contract |
|---|---|---|
| Weekly or manual scan starts a plan | A live event starts the same read-only checks for the affected scope | Unchanged: checks stay read-only |
| Plan JSON with `plan_id`, findings and actions | `SignedPlan` v4 wraps the unchanged v3 plan JSON | Unchanged: same canonical JSON, same digest |
| Digest is the first 16 hex characters of SHA-256 over the canonical plan JSON | Same digest rule, carried in `digest_sha256` | Unchanged |
| Named approver supplies the digest | Same, from the CLI, Lambda or the web UI | Unchanged: a name and the exact digest are required |
| Live re-check per action, skip on change or failed check | Same re-check, run right after approval | Unchanged: never assume safe |
| `finops:keep=true` checked in code and by IAM `Deny` | Also checked as a Kubernetes label in v4.2 | Unchanged, extended |
| `finops explain` advisory, optional LLM | Agents may use an LLM the same way: advisory, read-only | Unchanged: no AI on the approval path |
| AWS Lambda path, CLI for Azure and GCP | FastAPI API and event workers sit beside them | Unchanged: v2 and v3 commands keep working |

Compatibility rule: the inner plan inside a v4 `SignedPlan` must load with the v3 `Plan.from_json`. v3 rejects unknown top-level fields, so all v4 fields live in the outer envelope, never inside the v3 plan.

## Quick reference

| File | Covers | Key diagrams |
|---|---|---|
| [PRD.md](PRD.md) | Problem, personas, functional requirements, non-goals, phased scope and acceptance criteria | User journey: on-prem to right-sized cloud with Day-1 guardrails |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Three-layer design, latency budgets, `NormalizedEvent`, `AgentTraceStep`, `SignedPlan`, `SSEEvent`, topics, consumer groups, idempotency | System architecture, real-time sequence, plan lifecycle |
| [SECURITY-DESIGN.md](SECURITY-DESIGN.md) | Trust boundaries, five safety invariants, IAM and RBAC matrix, STRIDE threat model, audit log schema | Trust boundaries |
| [TEST-PLAN.md](TEST-PLAN.md) | Test pyramid, race and failure scenarios, `finops replay` harness, Definition of Done for v4.0 to v4.2 | Test pyramid |

## Terms used across the pack

- **Provider**: `aws`, `azure`, `gcp` or `onprem` (Kubernetes with OpenCost and Prometheus).
- **Plan**: the v3 plan document listing findings and proposed actions.
- **Digest**: the v3 plan fingerprint, the first 16 hex characters of the SHA-256 of the canonical plan JSON.
- **Agent**: a scoped worker that reads cloud or cluster state, investigates a finding and proposes a plan. It holds no write credentials.
- **Live re-check**: reading each planned resource again right before applying, and skipping it if it changed or can't be confirmed.
- **Design target**: a latency or behaviour goal for v4. It isn't a measured result until the replay harness in TEST-PLAN.md proves it.
