# Architecture and design

This document is the design for the whole platform: phases, models, providers, safety gates, and the optional AI reviewer. The animated walkthroughs live in [`docs/diagrams/`](diagrams/). The v4 planning pack is in [`docs/v4/`](v4/README.md). Nothing in v4 is built yet.

Static overview: [images/architecture.png](images/architecture.png)

## Phases

| Phase | What shipped | What stayed true |
|---|---|---|
| v1 | Twelve scheduled Lambdas that acted on their own | The idea of finding waste automatically |
| v2 | Plan, named approval, digest, live re-check, three AWS write actions | Nothing changes until a person approves that exact plan |
| v3 | Azure and Google Cloud providers, idle SageMaker / Azure ML / Vertex AI checks, optional `finops explain` | Same gate. AI never approves, applies, or bypasses a guardrail |

v3 keeps the v2 AWS CLI, Lambda handlers, Terraform module, and the original 33 moto tests. `finops scan` without `--cloud` stays on AWS.

## Safety pipeline

Every cloud follows the same path:

```
scan (read-only) -> plan.json + SHA-256 digest -> named human approval -> live re-check -> apply or skip
```

1. **Scan** only reads. It writes a plan and a 16-character digest of that plan.
2. **A named person** approves that digest. The plan expires after 7 days.
3. **Apply** refuses a digest mismatch, refuses a missing approver, and re-reads every resource.
4. If the live resource no longer matches the reason it was proposed, or the re-check cannot be completed, the action is **skipped**. It is never treated as probably safe.
5. Keep markers stay in place: `finops:keep=true` on AWS and Azure, `finops-keep=true` on Google Cloud.

`finops explain` sits beside this path. It can brief a reviewer. It cannot approve, apply, or skip the digest or the live re-check.

![Plan digest, human approval gate, explicit IAM Deny on finops:keep, and live re-check at apply](diagrams/09-approval-gate-live-recheck.gif)

![Multi-cloud engine: read-only scans on AWS, Azure and Google Cloud write one plan with a SHA-256 digest, a named person approves it, and apply re-checks live resources first](diagrams/10-multicloud-engine.gif)

## Models

Defined in `finops/model.py`.

### Action

A change the tool is allowed to make after approval.

| Field | Role |
|---|---|
| `type` | `modify_volume`, `delete_snapshot`, `release_address`, and the Azure / GCP equivalents |
| `region` | Region or location of the resource |
| `resource_id` | Cloud identifier |
| `params` | Extra apply inputs, such as gp3 IOPS |
| `id` | Stable action id. AWS keeps the v2 form `type:region:id`. Azure and GCP prefix the cloud so ids cannot collide |
| `cloud` | `aws` (default), `azure`, or `gcp` |

### Finding

Something worth a human's attention. If `action` is set, the finding is actionable. If `action` is `None`, the finding is report-only.

`monthly_saving_usd` is omitted (`None`) when a price cannot be stated honestly. Azure and Google Cloud follow that rule. An AWS snapshot saving is an upper bound and is left out of totals.

### Plan

| Field | Role |
|---|---|
| `account_id` | Account, subscription, or project |
| `regions` | Regions scanned |
| `findings` | Actionable and report-only findings |
| `plan_id` | Short id |
| `created_at` / `expires_at` | 7-day TTL |
| `notes` | Skipped checks, missing metrics, SDK hints |
| `cloud` | Defaults to `aws` |

The digest is SHA-256 of the plan JSON, first 16 hex characters. AWS plans omit `cloud: "aws"` when serialised, so a v2 plan keeps the same digest after a v3 upgrade.

### ApplyReport

The apply result: applied, skipped, previewed, or refused, with the reason for each skip.

## Provider layer

`finops/providers/base.py` defines the `Provider` protocol:

- `scan(regions, cfg, prices) -> Plan`
- `apply(plan, approved_by, expected_digest, only, preview) -> ApplyReport`

| Module | Role |
|---|---|
| `finops/providers/aws.py` | Wraps the existing AWS scan and apply path |
| `finops/providers/azure.py` | Azure checks, `MemoryAzureClient` for tests and demo, `LiveAzureClient` when the SDK is installed |
| `finops/providers/gcp.py` | GCP checks, `MemoryGcpClient` for tests and demo, `LiveGcpClient` when the SDK is installed |
| `finops/providers/__init__.py` | Registry used by the CLI |

Live clients import vendor SDKs only when used. If the extra is missing, the CLI prints `pip install 'aws-finops[azure]'` or `pip install 'aws-finops[gcp]'` and exits.

![Multi-cloud engine: one plan model, three clouds, mock clients for the offline demo](diagrams/10-multicloud-engine.gif)

## Checks

### AWS

| Check | Result | Guardrail |
|---|---|---|
| gp2 volumes in use | Convert to gp3 with baseline IOPS and throughput | Skip `finops:keep`, skip if no longer gp2 |
| Orphaned snapshots | Delete | Skip AMI, Backup, DLM, copies, keep tag; re-check live |
| Unattached Elastic IPs | Release | Skip associated or keep-tagged addresses |
| Unattached volumes | Report only | Apply role cannot delete volumes |
| Idle load balancers | Report only | 14-day window |
| Idle RDS | Report only | Missing metrics are unknown |
| EC2 rightsizing | Report only | Compute Optimizer, not a home-grown CPU rule |
| S3 stale multipart uploads | Report only | Tool does not rewrite lifecycle rules |
| Idle SageMaker endpoints | Report only | Zero `Invocations` over 14 days; missing metrics are unknown |

Walkthroughs for the original AWS checks:

![Orphaned EBS snapshots cleanup: snapshots older than 30 days whose source volume is gone, leaving AMI-backed and finops:keep snapshots untouched](diagrams/01-orphaned-ebs-snapshots.gif)

![EBS gp2 to gp3 volume migration preserving baseline IOPS and throughput, leaving finops:keep volumes untouched](diagrams/02-ebs-gp2-to-gp3.gif)

![Unattached Elastic IPs release, leaving attached addresses and finops:keep addresses untouched](diagrams/03-unattached-elastic-ips.gif)

![Unattached EBS volumes report-only after 7 days: scan writes the plan and emails a human](diagrams/04-unattached-ebs-volumes.gif)

![Idle ALB and NLB load balancers report-only over a 14-day window](diagrams/05-idle-load-balancers.gif)

![Idle RDS instances report-only over a 14-day window](diagrams/06-idle-rds-databases.gif)

![EC2 rightsizing recommendations from AWS Compute Optimizer, report only](diagrams/07-ec2-rightsizing.gif)

![S3 stale multipart uploads older than 7 days, and the AbortIncompleteMultipartUpload lifecycle rule](diagrams/08-s3-multipart-uploads.gif)

Idle SageMaker endpoints are report-only. The v3 walkthrough covers them with the other idle AI and GPU findings:

![AI plan reviewer and idle AI/GPU waste: idle SageMaker, Azure ML and Vertex AI endpoints go into the plan, optional read-only finops explain writes a plain-English risk summary, and a named person approves, with no AI write access](diagrams/13-ai-plan-reviewer-gpu-waste.gif)

### Azure

| Check | Result | Guardrail |
|---|---|---|
| Unattached public IPs | Release | Skip NAT-associated, IP-configured, or `finops:keep` addresses |
| Orphaned snapshots | Delete | Older than 30 days, source disk gone, not a copy or import, not backing an image |
| Unattached managed disks | Report only | Older than 7 days |
| Idle load balancers | Report only | Empty metrics are unknown |
| Idle Azure ML compute / GPU VMs | Report only | ML listing failure does not hide GPU VM findings |

![Azure safe clean-up: unattached managed disks, unattached public IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](diagrams/11-azure-safe-cleanup.gif)

### Google Cloud

| Check | Result | Guardrail |
|---|---|---|
| Unused static external IPs | Release | Internal reservations are left alone; `finops-keep` is honoured |
| Orphaned snapshots | Delete | Source disk looked up project-wide; copies and image sources stay |
| Unattached persistent disks | Report only | Older than 7 days; regional disks stay in their region |
| Idle Cloud Load Balancers | Report only | HTTP/HTTPS forwarding rules; empty metrics are unknown |
| Idle Vertex AI endpoints / GPU instances | Report only | Metrics queried by numeric instance id |

![Google Cloud safe clean-up: unattached persistent disks, unused static external IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](diagrams/12-gcp-safe-cleanup.gif)

## Optional AI plan reviewer

`finops/ai.py` and `finops explain plan.json`:

1. Load the plan and verify the SHA-256 digest. A mismatch is refused.
2. Review with an OpenAI-compatible endpoint, local Ollama, or `--offline` heuristics.
3. Return an executive summary, risk flags, and a priority-ranked action list.
4. Print the advisory disclaimer. The review never writes an approval.

No vendor SDK is required. The client uses the Python standard library.

![AI plan reviewer: digest check first, advisory only, never on the apply path](diagrams/13-ai-plan-reviewer-gpu-waste.gif)

## Offline demo and tests

- `examples/demo.py` and `finops demo --cloud all|aws|azure|gcp` use moto for AWS and in-memory Azure / GCP accounts.
- The full test suite needs no cloud credentials and no paid API keys.
- Live Azure and GCP scans need the optional extras and the usual cloud credentials.

## What this design refuses

- A cron that deletes or resizes on its own
- Treating a failed lookup or a missing metric as idle, except AWS load balancers that publish nothing when idle
- Letting the AI reviewer approve or apply
- Breaking v2 AWS plan digests, CLI flags, Lambda handlers, or Terraform

## Related documents

- [README.md](../README.md): quick start, check showcase, and the 13-diagram index
- [SECURITY.md](../SECURITY.md): IAM split, keep-tag deny, and reporting
- [CONTRIBUTING.md](../CONTRIBUTING.md): how to add a check or a provider
- [docs/v4/README.md](v4/README.md): v4 real-time planning pack
