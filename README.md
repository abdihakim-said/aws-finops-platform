# aws-finops-platform

Find cloud waste. Fix it only after a named person approves the plan.

[![CI](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Multi-cloud: AWS / Azure / GCP](https://img.shields.io/badge/multi--cloud-AWS%20%2F%20Azure%20%2F%20GCP-informational.svg)](#multi-cloud-engine)
[![Read-only by default](https://img.shields.io/badge/default-read--only-success.svg)](#how-it-works)
[![Tests](https://img.shields.io/badge/tests-pytest-blue.svg)](#try-it-without-a-cloud-account)

Cloud is expensive and hard to predict. Idle disks, forgotten public IPs and unused AI endpoints keep charging every month. Plenty of companies stay stuck on-prem, or stall a hybrid migration, because they don't trust their spend controls. They've heard the stories of runaway bills, so they hold back.

`aws-finops-platform` v3 is a read-only-by-default, human-approved guardrail for AWS, Azure and Google Cloud. It finds common waste and turns it into a **plan**, like `terraform plan` for cost clean-up. Nothing changes until a named person approves that exact plan. The path is:

**plan -> SHA-256 digest -> named approval -> live re-check -> opt-in apply**

At apply time every action is re-checked against the live resource, so anything that changed since the scan is skipped. Teams can cut live waste, or move off on-prem, without handing a script the keys to delete things on its own.

Finding waste is easy. **Removing it safely is the hard part**: an automated clean-up that deletes the wrong snapshot or slows down a production disk costs more than the bill it saved. This tool is built around that problem.

[How it works](#how-it-works) · [Docs hub](#documentation-and-roadmap-hub) · [Problems and solutions](#problems-solutions-and-architecture) · [Try it offline](#try-it-without-a-cloud-account) · [Explain a plan](#explain-a-plan) · [Scan and apply](#run-it-against-your-account-read-only) · [Terraform](#deploy-it-terraform) · [All diagrams](#animated-diagrams) · [Project structure](#project-structure)

![Demo: scan, preview, the world changes, apply skips what changed](docs/demo.gif)

## Documentation and roadmap hub

| Document | What it covers |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | v3 phases, models, provider layer, checks, and the optional AI reviewer |
| [SECURITY.md](SECURITY.md) | Read-only scan role, apply IAM, keep-tag deny, and how to report an issue |
| [CONTRIBUTING.md](CONTRIBUTING.md) | How to add a check or a provider without weakening the approval gate |
| [docs/v4/README.md](docs/v4/README.md) | v4 real-time planning pack. Planning only. Nothing in v4 is built yet |
| [docs/v4/PRD.md](docs/v4/PRD.md) | Why v4 exists, who it is for, and what it will not build |
| [docs/v4/ARCHITECTURE.md](docs/v4/ARCHITECTURE.md) | v4 layers, diagrams, latency budgets, and event contracts |
| [docs/v4/SECURITY-DESIGN.md](docs/v4/SECURITY-DESIGN.md) | v4 trust boundaries, safety invariants, and threat model |
| [docs/v4/TEST-PLAN.md](docs/v4/TEST-PLAN.md) | v4 test pyramid, race cases, replay harness, and Definition of Done |

## How it works

**The problem:** a scheduled script that deletes or resizes on its own can remove a snapshot that now backs an AMI, or convert a production disk without matching its gp2 baseline. The account also changes between the scan and the moment someone acts.

**The solution:** scan writes a plan and a SHA-256 digest. A named person approves that exact plan. Apply checks the digest, refuses anything tagged `finops:keep=true` in code and with an explicit IAM `Deny`, re-checks each resource against the live cloud, and skips anything that changed since the scan. Plans expire after 7 days. Optional `finops explain` can summarise a plan. It never approves or applies.

![Plan digest, human approval gate, explicit IAM Deny on finops:keep, and live re-check at apply](docs/diagrams/09-approval-gate-live-recheck.gif)

<sub>Static diagram: [docs/images/architecture.png](docs/images/architecture.png)</sub>

```mermaid
flowchart LR
  S[EventBridge<br/>weekly] --> SCAN[scan Lambda<br/>read-only role]
  SCAN --> PLAN[(S3: plans/&lt;id&gt;.json)]
  SCAN --> MAIL[SNS email<br/>plan + digest]
  MAIL --> P((Approver))
  P -- plan id + digest --> APPLY[apply Lambda<br/>3 write actions only]
  PLAN --> APPLY
  APPLY -->|re-check, then act| AWS[(EC2 / EBS)]
  APPLY --> RES[(S3: results/)]
```

The AWS Lambda path above is unchanged from v2. Azure and Google Cloud use the same plan, digest, approval and live re-check from the CLI.

## What it checks

### AWS

| Check | Result | Notes |
|---|---|---|
| [**gp2 volumes in use**](#ebs-gp2-to-gp3) | Action: convert to gp3 | Provisions IOPS and throughput to **match gp2's baseline** (3 IOPS/GB up to 16,000; 250 MiB/s over 170 GiB). A plain `gp3` switch makes large volumes slower. The saving is priced after the extra IOPS. |
| [**Orphaned snapshots**](#orphaned-ebs-snapshots) | Action: delete | Source volume gone, older than 30 days, and **not** backing an AMI, managed by AWS Backup or DLM, a copied snapshot, or tagged `finops:keep`. |
| [**Unattached Elastic IPs**](#unattached-elastic-ips) | Action: release | $3.65/month each since public IPv4 became chargeable. |
| [Unattached EBS volumes](#unattached-ebs-volumes) | Report only | Deleting loses data. Snapshot first, then delete. |
| [Idle load balancers](#idle-load-balancers) | Report only | ALB `RequestCount` / NLB `NewFlowCount` of zero over 14 days, on load balancers older than that window. |
| [Idle RDS instances](#idle-rds-instances) | Report only | Zero `DatabaseConnections` over 14 days. Missing metrics are treated as *unknown*, not idle. |
| [EC2 rightsizing](#ec2-rightsizing) | Report only | From **AWS Compute Optimizer**, not a home-grown CPU rule. Resizing needs a maintenance window. |
| [S3 stale multipart uploads](#s3-stale-multipart-uploads) | Report only | Billed but invisible in the console. The fix is an `AbortIncompleteMultipartUpload` lifecycle rule. |
| [Idle SageMaker endpoints](#idle-sagemaker-endpoints) | Report only | Zero `Invocations` over 14 days. Missing metrics are treated as *unknown*, not idle. |

Only the three safe, reversible-in-spirit AWS actions can be applied. Everything that loses data or affects availability is reported for a human to decide.

### Azure

| Check | Result | Notes |
|---|---|---|
| Unattached public IPs | Action: release | Not associated with anything, and not tagged `finops:keep`. Apply re-checks the live address. |
| Orphaned disk snapshots | Action: delete | Older than 30 days, source disk gone, and not backing an image. |
| Unattached managed disks | Report only | Older than 7 days. Snapshot first, then delete. |
| Idle load balancers | Report only | No traffic over 14 days. Missing metrics are treated as unknown. |
| Idle Azure ML compute / GPU VMs | Report only | Zero utilisation over 14 days. Missing metrics are treated as unknown. |

### Google Cloud

| Check | Result | Notes |
|---|---|---|
| Unused static external IPs | Action: release | Not in use, and not labelled `finops-keep`. Apply re-checks the live address. |
| Orphaned disk snapshots | Action: delete | Older than 30 days, source disk gone, and not backing an image. |
| Unattached persistent disks | Report only | Older than 7 days. Snapshot first, then delete. |
| Idle Cloud Load Balancers | Report only | No traffic over 14 days. Missing metrics are treated as unknown. |
| Idle Vertex AI endpoints / GPU instances | Report only | No requests or GPU utilisation over 14 days. Missing metrics are treated as unknown. |

Azure and Google Cloud savings are omitted unless a list price can be stated honestly. Snapshot deletes stay actionable only after the live re-check.

## Problems, solutions and architecture

### Animated diagrams

| # | Diagram | Shown in |
|---|---|---|
| 01 | Orphaned EBS snapshots | [Orphaned EBS snapshots](#orphaned-ebs-snapshots) |
| 02 | EBS gp2 to gp3 | [EBS gp2 to gp3](#ebs-gp2-to-gp3) |
| 03 | Unattached Elastic IPs | [Unattached Elastic IPs](#unattached-elastic-ips) |
| 04 | Unattached EBS volumes | [Unattached EBS volumes](#unattached-ebs-volumes) |
| 05 | Idle load balancers | [Idle load balancers](#idle-load-balancers) |
| 06 | Idle RDS instances | [Idle RDS instances](#idle-rds-instances) |
| 07 | EC2 rightsizing | [EC2 rightsizing](#ec2-rightsizing) |
| 08 | S3 stale multipart uploads | [S3 stale multipart uploads](#s3-stale-multipart-uploads) |
| 09 | Plan digest, approval gate and live re-check | [How it works](#how-it-works) |
| 10 | Multi-cloud engine | [Multi-cloud engine](#multi-cloud-engine) |
| 11 | Azure safe clean-up | [Azure safe clean-up](#azure-safe-clean-up) |
| 12 | Google Cloud safe clean-up | [Google Cloud safe clean-up](#gcp-safe-clean-up) |
| 13 | AI plan reviewer and idle AI/GPU endpoints | [AI plan reviewer and idle AI/GPU endpoints](#ai-plan-reviewer-idle-aigpu-endpoints) |

Each check below follows the same pattern: the billing trap, what the tool does, the safety guardrail, then the animated walkthrough.

### Actionable fixes (applied only after approval)

These three AWS actions can be applied after a named person approves the plan. Apply re-checks each resource first. Anything tagged `finops:keep` is left alone. Azure and Google Cloud use the same gate for their own safe actions.

<details open>
<summary><strong>01. Orphaned EBS snapshots</strong> (action: delete)</summary>

<a id="orphaned-ebs-snapshots"></a>

**The problem:** snapshots whose source volume is gone keep billing. Deleting the wrong snapshot can destroy an AMI, AWS Backup, or DLM restore point.

**The solution:** the scan proposes deletion only when the snapshot is completed, older than 30 days, and its source volume no longer exists. Apply re-checks those conditions, and skips the snapshot if the volume is back or the snapshot now backs an AMI.

**Safety guardrail:** AMI-backed snapshots, AWS Backup and DLM snapshots, copied snapshots, and anything tagged `finops:keep` stay untouched.

![Orphaned EBS snapshots cleanup: snapshots older than 30 days whose source volume is gone, leaving AMI-backed and finops:keep snapshots untouched](docs/diagrams/01-orphaned-ebs-snapshots.gif)

</details>

<details open>
<summary><strong>02. EBS gp2 to gp3</strong> (action: convert)</summary>

<a id="ebs-gp2-to-gp3"></a>

**The problem:** in-use `gp2` volumes cost more than `gp3`. A plain `gp3` switch gives 3,000 IOPS and 125 MiB/s, which is slower than `gp2` baseline on large volumes.

**The solution:** the scan converts in-use `gp2` volumes to `gp3` and sets IOPS and throughput to match `gp2` baseline: 3 IOPS/GB (100 to 16,000), and 250 MiB/s over 170 GiB. Volumes already modifying, unattached, or with no saving after the extra IOPS are skipped.

**Safety guardrail:** baseline IOPS and throughput are preserved. Volumes tagged `finops:keep` stay as they are. Apply skips a volume that is no longer `gp2`.

![EBS gp2 to gp3 volume migration preserving baseline IOPS and throughput, leaving finops:keep volumes untouched](docs/diagrams/02-ebs-gp2-to-gp3.gif)

</details>

<details open>
<summary><strong>03. Unattached Elastic IPs</strong> (action: release)</summary>

<a id="unattached-elastic-ips"></a>

**The problem:** an Elastic IP that is not associated with anything still bills $3.65/month.

**The solution:** the scan proposes release for addresses with no association. Apply re-checks the live address and skips it if it is associated again.

**Safety guardrail:** attached addresses, and addresses tagged `finops:keep`, stay in the account.

![Unattached Elastic IPs release, leaving attached addresses and finops:keep addresses untouched](docs/diagrams/03-unattached-elastic-ips.gif)

</details>

### Report-only checks (human decides)

These findings go into the plan for a person to decide. The apply role cannot delete volumes, stop databases, or remove load balancers.

<details>
<summary><strong>04. Unattached EBS volumes</strong> (report only, older than 7 days)</summary>

<a id="unattached-ebs-volumes"></a>

**The problem:** a volume in the `available` state keeps billing after the instance is gone. Deleting it loses the data on that disk.

**The solution:** the scan reports `available` volumes older than 7 days. The plan says to snapshot the volume first, then delete it.

**Safety guardrail:** this finding is report-only. The apply role cannot delete volumes. Volumes tagged `finops:keep` are omitted.

![Unattached EBS volumes report-only after 7 days: scan writes the plan and emails a human](docs/diagrams/04-unattached-ebs-volumes.gif)

</details>

<details>
<summary><strong>05. Idle load balancers</strong> (report only, 14-day window)</summary>

<a id="idle-load-balancers"></a>

**The problem:** an idle application or network load balancer still incurs hourly charges. Removing one can break a quiet but still needed path.

**The solution:** the scan reports ALBs with zero `RequestCount`, and NLBs with zero `NewFlowCount`, over 14 days. The load balancer must also be older than that window. Load balancers publish no traffic metrics when idle, so no data counts as idle.

**Safety guardrail:** this finding is report-only. The apply role cannot remove load balancers.

![Idle ALB and NLB load balancers report-only over a 14-day window](docs/diagrams/05-idle-load-balancers.gif)

</details>

<details>
<summary><strong>06. Idle RDS instances</strong> (report only, 14-day window)</summary>

<a id="idle-rds-instances"></a>

**The problem:** an idle RDS instance keeps billing. Stopping or deleting it breaks whoever still uses it. A month-end batch database can look idle mid-month.

**The solution:** the scan reports available instances older than the idle window with zero `DatabaseConnections` over 14 days. Missing metrics are treated as unknown, not idle. The plan says to confirm with the owner, take a final snapshot, then stop or delete.

**Safety guardrail:** this finding is report-only. The apply role cannot stop or delete databases.

![Idle RDS instances report-only over a 14-day window](docs/diagrams/06-idle-rds-databases.gif)

</details>

<details>
<summary><strong>07. EC2 rightsizing</strong> (report only)</summary>

<a id="ec2-rightsizing"></a>

**The problem:** over-provisioned EC2 instances waste spend. A home-grown CPU rule can recommend the wrong size.

**The solution:** the scan reports instances that AWS Compute Optimizer marks `OVER_PROVISIONED`, using the top-ranked recommendation. Resizing needs a stop and start in a maintenance window.

**Safety guardrail:** this finding is report-only. Compute Optimizer must be opted in, otherwise the plan notes that the check was skipped.

![EC2 rightsizing recommendations from AWS Compute Optimizer, report only](docs/diagrams/07-ec2-rightsizing.gif)

</details>

<details>
<summary><strong>08. S3 stale multipart uploads</strong> (report only, older than 7 days)</summary>

<a id="s3-stale-multipart-uploads"></a>

**The problem:** incomplete multipart uploads are billed but invisible in the S3 console.

**The solution:** the scan reports buckets that have incomplete uploads older than 7 days and no enabled `AbortIncompleteMultipartUpload` lifecycle rule. Adding that rule is the fix.

**Safety guardrail:** this finding is report-only. The tool does not rewrite bucket lifecycle policies.

![S3 stale multipart uploads older than 7 days, and the AbortIncompleteMultipartUpload lifecycle rule](docs/diagrams/08-s3-multipart-uploads.gif)

</details>

<details>
<summary><strong>09. Idle SageMaker endpoints</strong> (report only, 14-day window)</summary>

<a id="idle-sagemaker-endpoints"></a>

**The problem:** a SageMaker endpoint that receives no invocations still bills for the instances behind it. Deleting it breaks whoever still calls the model.

**The solution:** the scan reports `InService` endpoints older than the idle window with zero `Invocations` over 14 days. Missing metrics are treated as unknown, not idle.

**Safety guardrail:** this finding is report-only. The apply role cannot delete endpoints.

</details>

### v3: multi-cloud and AI review

The same pattern, applied to Azure, Google Cloud and the optional plan review.

<details open>
<summary><strong>10. Multi-cloud engine</strong> (AWS, Azure and Google Cloud)</summary>

<a id="multi-cloud-engine"></a>

**The problem:** a team on more than one cloud often ends up with a different clean-up script per provider. Each one has its own rules about what gets deleted, and some act without anyone signing off.

**The solution:** every provider writes the same kind of plan: a JSON file with a SHA-256 digest. A named person approves that exact plan, and apply re-checks each resource against the live cloud before it acts.

**Safety guardrail:** a scan only reads. Apply refuses a plan whose digest doesn't match what was approved. Resources tagged `finops:keep` (labelled `finops-keep` on Google Cloud) are left alone, and anything that changed since the scan is skipped.

![Multi-cloud engine: read-only scans on AWS, Azure and Google Cloud write one plan with a SHA-256 digest, a named person approves it, and apply re-checks live resources first](docs/diagrams/10-multicloud-engine.gif)

</details>

<details open>
<summary><strong>11. Azure safe clean-up</strong> (public IPs and snapshots after approval, disks report only)</summary>

<a id="azure-safe-clean-up"></a>

**The problem:** unattached managed disks, unattached public IPs and orphaned disk snapshots keep billing after the workload is gone. Deleting a disk loses its data, and deleting the wrong snapshot can remove an image's restore point.

**The solution:** a read-only scan writes a plan. It proposes releasing unattached public IPs and deleting orphaned snapshots older than 30 days whose source disk is gone. Unattached managed disks older than 7 days are reported, with the advice to snapshot first, then delete.

**Safety guardrail:** apply checks the digest, then re-checks each live resource and skips anything that changed or is tagged `finops:keep`. Disks, idle load balancers and idle Azure ML compute are report-only.

![Azure safe clean-up: unattached managed disks, unattached public IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](docs/diagrams/11-azure-safe-cleanup.gif)

</details>

<details open>
<summary><strong>12. Google Cloud safe clean-up</strong> (static IPs and snapshots after approval, disks report only)</summary>

<a id="gcp-safe-clean-up"></a>

**The problem:** unused static external IPs, unattached persistent disks and orphaned disk snapshots keep billing quietly. Releasing or deleting the wrong one can break something that still needs it.

**The solution:** a read-only scan through the Google Cloud APIs writes a plan. It proposes releasing unused static external IPs and deleting orphaned snapshots older than 30 days whose source disk is gone. Unattached persistent disks older than 7 days are reported, with the advice to snapshot first, then delete.

**Safety guardrail:** apply checks the digest, then re-checks each live resource and skips anything that changed or is labelled `finops-keep`. Disks, idle load balancers and idle Vertex AI endpoints are report-only.

![Google Cloud safe clean-up: unattached persistent disks, unused static external IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](docs/diagrams/12-gcp-safe-cleanup.gif)

</details>

<details open>
<summary><strong>13. AI plan reviewer and idle AI/GPU endpoints</strong> (advisory and report only)</summary>

<a id="ai-plan-reviewer-idle-aigpu-endpoints"></a>

**The problem:** idle SageMaker, Azure ML and Vertex AI endpoints, and idle GPU machines, keep billing while nobody uses them. And a long plan is hard to review, so an approver can miss the risky items.

**The solution:** the scan reports idle AI endpoints and GPU machines over the 14-day window, and treats missing metrics as unknown, not idle. Optional `finops explain` reads the plan, checks its digest, and writes a plain-English summary, risk flags and a priority-ranked action list. It works offline, or with any OpenAI-compatible endpoint or a local Ollama model.

**Safety guardrail:** idle AI and GPU findings are report-only. The review is advisory only. It has no write access, never approves a plan and never applies a change. A named person still approves the exact digest, and apply still re-checks live resources.

![AI plan reviewer and idle AI/GPU waste: idle SageMaker, Azure ML and Vertex AI endpoints go into the plan, optional read-only finops explain writes a plain-English risk summary, and a named person approves, with no AI write access](docs/diagrams/13-ai-plan-reviewer-gpu-waste.gif)

</details>

## Try it without a cloud account

A 30-second offline demo, no cloud credentials and no API keys:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
finops demo --cloud all
```

The same walkthrough also runs as:

```bash
python examples/demo.py              # AWS (moto) + Azure and GCP in-memory accounts
pytest -q                            # 72 tests
```

The demo scans each cloud, previews the plan, changes the world under the plan's feet, shows apply skipping what changed, then runs `finops explain --offline`.

Output of the AWS half, abridged:

```
Can be applied after approval: 4
  $    20.00/mo  gp2_volume        vol-73ee…   2000 GiB gp2 -> gp3 at 6000 IOPS / 250 MiB/s (same or better performance)
  $     3.65/mo  unattached_eip    eipalloc-…  Elastic IP 127.152.105.110 is not associated with anything
  $     0.16/mo  gp2_volume        vol-3af8…   8 GiB gp2 -> gp3 at 3000 IOPS / 125 MiB/s (same or better performance)
          n/a    orphaned_snapshot snap-c646…  Source volume no longer exists; not used by an AMI, AWS Backup or DLM;
                                               up to $25.00/month (snapshots are incremental)
Report only (needs a human): 2
  $    16.43/mo  idle_load_balancer forgotten-alb  application load balancer with no traffic in 14 days
  $    10.00/mo  unattached_volume  vol-f964…      100 GiB gp2 not attached to any instance. Snapshot it, then delete it

THE WORLD CHANGES: someone attaches the IP and tags the big disk finops:keep

APPLY as 'Jane Doe'
  skipped      modify_volume:us-east-1:vol-73ee…        volume is tagged finops:keep
  skipped      release_address:us-east-1:eipalloc-…     address is now associated
  applied      modify_volume:us-east-1:vol-3af8…
  applied      delete_snapshot:us-east-1:snap-c646…
```

## Explain a plan

```bash
finops explain plan.json --offline                         # no API key
finops explain plan.json --digest <digest> --offline       # refuse a tampered plan
OPENAI_API_KEY=... finops explain plan.json                # any OpenAI-compatible endpoint
finops explain plan.json --provider ollama                 # local Ollama at http://localhost:11434
```

The review verifies the plan digest, then writes a plain-English summary, risk flags (month-end batch databases, shared load balancers, large disk changes, large snapshot deletes) and a priority-ranked action list. **The review is advisory only.** It never approves a plan, never applies a change, and never replaces the named human approval or the live re-check.

## Run it against your account (read-only)

```bash
pip install .
finops --profile readonly scan --region eu-west-2 --region us-east-1     # writes plan.json, changes nothing
finops explain plan.json --offline                                       # optional advisory review
finops --profile ops apply plan.json --approved-by "Jane Doe" --preview  # re-check only
finops --profile ops apply plan.json --approved-by "Jane Doe"            # asks you to type the plan digest
```

`scan` needs only read permissions (the `ReadOnlyAccess` managed policy is enough). `apply --only <action-id>` applies a subset. `finops scan` without `--cloud` stays on AWS, so existing scripts keep working.

Azure and Google Cloud need their optional extras:

```bash
pip install '.[azure]'    # then: finops scan --cloud azure --region eastus
pip install '.[gcp]'      # then: finops scan --cloud gcp --region europe-west2
```

If the SDK is missing, the CLI prints the install hint and exits.

## Deploy it (Terraform)

```hcl
module "finops" {
  source             = "github.com/abdihakim-said/aws-finops-platform//terraform/modules/finops"
  regions            = ["eu-west-2", "us-east-1"]
  notification_email = "platform-team@example.com"
  enable_apply       = false   # report-only until the team trusts the plans
}
```

This creates:

- a weekly scan function
- a private, versioned, encrypted bucket for plans and results
- an SNS topic that emails each plan with its digest
- an apply function
- an alarm if a scan fails

**The two functions have separate IAM roles.** The scan role can only read. The apply role can only call `ModifyVolume`, `DeleteSnapshot` and `ReleaseAddress`, with an explicit `Deny` on anything tagged `finops:keep=true`. See [SECURITY.md](SECURITY.md).

To approve a plan from the email:

```bash
aws lambda invoke --function-name finops-apply --cli-binary-format raw-in-base64-out \
  --payload '{"plan_id":"<id>","plan_digest":"<digest>","approved_by":"Jane Doe"}' out.json
```

**Running cost:** well under $1/month for a weekly scan (Lambda, S3, SNS, CloudWatch). CloudWatch `GetMetricStatistics` calls are the main variable.

## Design decisions

- **Plan, approve, apply instead of a cron that deletes things.** The approver sees exactly what will change. The digest proves the plan they approved is the one that runs, and the 7-day expiry stops stale plans being applied.
- **Re-check at apply time.** The world moves between Monday's scan and Wednesday's approval. An action is skipped when its resource no longer matches the reason it was proposed, *or when the check can't be completed*, for example on throttling. It is never treated as "probably fine".
- **Report-only is a feature.** Deleting volumes, stopping databases and removing load balancers needs context the tool doesn't have, so it says what it found and why, and leaves the call to a person.
- **Honest numbers.** AWS savings use us-east-1 list prices and say so. A snapshot's saving is shown as an upper bound and excluded from totals, because the billed size of an incremental snapshot isn't exposed. Rightsizing comes from Compute Optimizer rather than a guess. Azure and Google Cloud omit a saving when a list price cannot be stated honestly.
- **AI never sits on the approval path.** `finops explain` can brief a reviewer. The digest, the named approver and the live re-check still decide what runs.

## Limitations

- AWS prices are us-east-1 list prices. Other regions and discounts (Savings Plans, EDP) differ; pass your own `Prices`.
- One account per AWS deployment. For an organisation, run it per account, or extend `scan()` to assume a role in each member account.
- Compute Optimizer must be opted in for rightsizing findings; otherwise the plan notes that the check was skipped.
- Idle checks use a fixed window (14 days by default). Month-end batch systems may look idle mid-month, which is one reason those findings are report-only.
- Live Azure and Google Cloud scans need the optional extras and the usual cloud credentials. The test suite and `finops demo` do not.
- v4 real-time agents, the web control plane, and on-prem Kubernetes cost views are specified in [docs/v4/](docs/v4/README.md). They are not implemented in this release.

## Project structure

```
aws-finops-platform/
├── finops/                 scan, plan, approve, apply, explain, demo
│   ├── checks.py           AWS read-only checks
│   ├── scan.py             AWS plan writer
│   ├── apply.py            digest check, live re-check, opt-in apply
│   ├── ai.py               optional advisory plan reviewer
│   ├── cli.py              finops scan | apply | explain | demo
│   ├── demo.py             offline multi-cloud walkthrough
│   └── providers/          aws.py · azure.py · gcp.py · base.py
├── terraform/              AWS Lambda deployment
│   ├── modules/finops/     scan role, apply role, bucket, SNS, schedule
│   └── examples/basic/     sample module call
├── tests/                  moto AWS tests, plus Azure, GCP, explain, demo
├── examples/
│   └── demo.py             python examples/demo.py
├── docs/
│   ├── ARCHITECTURE.md     v3 design
│   ├── demo.gif            offline demo recording
│   ├── diagrams/           01 to 13 dark-glow walkthrough GIFs
│   ├── images/             static architecture.png
│   └── v4/                 real-time planning specs (not built yet)
│       ├── README.md
│       ├── PRD.md
│       ├── ARCHITECTURE.md
│       ├── SECURITY-DESIGN.md
│       └── TEST-PLAN.md
├── CONTRIBUTING.md
├── SECURITY.md
└── README.md
```

See [CONTRIBUTING.md](CONTRIBUTING.md) to add a check or a provider without weakening the approval gate. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design behind the checks.

## History

v3 (December 2026) adds Azure and Google Cloud providers, idle SageMaker / Azure ML / Vertex AI checks, and optional `finops explain`. The AWS CLI, Lambda handlers, Terraform module and the original 33 moto tests stay compatible.

v2 (September 2026) is a rewrite. v1 was a set of 12 scheduled Lambdas. A review found several stubs, hardcoded prices, and an S3 function that rewrote bucket lifecycle policies without a dry run. v2 keeps the idea and replaces the implementation with the plan and approval model above.

---

MIT licensed · [Abdihakim Said](https://abdihakim-said.github.io), HumanLayer AI Ltd
