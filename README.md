# FinOps: find the waste, fix it only after approval

[![ci](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml)

An open-source tool that finds common waste on AWS, Azure and Google Cloud and turns it into a **plan**, like `terraform plan` for cost clean-up. Nothing changes until a named person approves that exact plan. At that point every action is re-checked against the live resource, so anything that changed since the scan is skipped.

Finding waste is easy. **Removing it safely is the hard part**: an automated clean-up that deletes the wrong snapshot or slows down a production disk costs more than the bill it saved. This tool is built around that problem.

[How it works](#how-it-works) · [Architecture](docs/ARCHITECTURE.md) · [Problems & Solutions](#problems-solutions-and-architecture) · [Try it offline](#try-it-without-a-cloud-account) · [Explain a plan](#explain-a-plan) · [Deploy with Terraform](#deploy-it-terraform)

![Demo: scan, preview, the world changes, apply skips what changed](docs/demo.gif)

## How it works

**The problem:** a scheduled script that deletes or resizes on its own can remove a snapshot that now backs an AMI, or convert a production disk without matching its gp2 baseline. The account also changes between the scan and the moment someone acts.

**The solution:** scan writes a plan and a SHA-256 digest. A named person approves that exact plan. Apply checks the digest, refuses anything tagged `finops:keep=true` in code and with an explicit IAM `Deny`, re-checks each resource against the live cloud, and skips anything that changed since the scan. Plans expire after 7 days. Optional `finops explain` can summarise a plan; it never approves or applies.

![Plan digest, human approval gate, explicit IAM Deny on finops:keep, and live re-check at apply](docs/diagrams/09-approval-gate-live-recheck.gif)

![v3 safety model across AWS, Azure and Google Cloud: scan, digest, named approval, live re-check](docs/diagrams/10-v3-safety-model.gif)

![Provider layer: one plan model for AWS, Azure and Google Cloud](docs/diagrams/11-multicloud-provider-layer.gif)

Full design for phases, models, providers and checks: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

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

## Problems, Solutions and Architecture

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

![Idle SageMaker endpoints report-only over a 14-day window, missing metrics treated as unknown](docs/diagrams/21-idle-sagemaker-endpoints.gif)

</details>

### Azure actionable fixes (applied only after approval)

Azure uses the same digest, named approval and live re-check. Keep marker: `finops:keep=true`.

<details open>
<summary><strong>12. Unattached Azure public IPs</strong> (action: release)</summary>

<a id="azure-unattached-public-ips"></a>

**The problem:** a public IP that is not associated with anything still bills. Releasing an address that sits on a NIC or a NAT gateway breaks traffic.

**The solution:** the scan proposes release only when the address has no IP configuration and no NAT gateway. Apply re-checks the live address.

**Safety guardrail:** addresses tagged `finops:keep` stay. A failed lookup skips the action.

![Azure unattached public IPs: NAT and keep-tagged addresses stay](docs/diagrams/12-azure-unattached-public-ips.gif)

</details>

<details open>
<summary><strong>13. Azure orphaned disk snapshots</strong> (action: delete)</summary>

<a id="azure-orphaned-snapshots"></a>

**The problem:** snapshots whose source disk is gone keep billing. Deleting a copy, an import, or an image source destroys a restore point.

**The solution:** the scan proposes deletion only when the snapshot is older than 30 days, the source disk is gone, and the snapshot is not a copy, an import, or an image source. Apply re-checks those conditions. If image listing fails, the action is skipped.

**Safety guardrail:** copies, imports, image sources, and `finops:keep` snapshots stay.

![Azure orphaned snapshots: copies, imports, and image sources stay](docs/diagrams/13-azure-orphaned-snapshots.gif)

</details>

### Azure report-only checks (human decides)

<details>
<summary><strong>14. Unattached Azure managed disks</strong> (report only, older than 7 days)</summary>

<a id="azure-unattached-disks"></a>

**The problem:** an unattached managed disk keeps billing. Deleting it loses the data.

**The solution:** the scan reports unattached disks older than 7 days. The plan says to snapshot first, then delete.

**Safety guardrail:** this finding is report-only.

![Azure unattached managed disks, report only](docs/diagrams/14-azure-unattached-disks.gif)

</details>

<details>
<summary><strong>15. Idle Azure load balancers</strong> (report only, 14-day window)</summary>

<a id="azure-idle-load-balancers"></a>

**The problem:** an idle load balancer still bills. Removing one can break a quiet path.

**The solution:** the scan reports load balancers with no traffic over 14 days. Missing metrics are treated as unknown, not idle.

**Safety guardrail:** this finding is report-only.

![Azure idle load balancers, report only](docs/diagrams/15-azure-idle-load-balancers.gif)

</details>

<details>
<summary><strong>16. Idle Azure ML compute and GPU VMs</strong> (report only, 14-day window)</summary>

<a id="azure-idle-ml-gpu"></a>

**The problem:** idle ML compute and GPU VMs bill while they sit unused. Stopping them breaks whoever still trains or serves a model.

**The solution:** the scan reports zero utilisation over 14 days. Missing metrics are unknown. If Azure ML listing fails, GPU VM findings are still reported.

**Safety guardrail:** this finding is report-only.

![Azure idle ML compute and GPU VMs, report only](docs/diagrams/16-azure-idle-ml-gpu.gif)

</details>

### Google Cloud actionable fixes (applied only after approval)

Google Cloud uses the same digest, named approval and live re-check. Keep marker: `finops-keep=true`.

<details open>
<summary><strong>17. Unused GCP static external IPs</strong> (action: release)</summary>

<a id="gcp-unused-static-ips"></a>

**The problem:** an unused static external IP bills. Releasing an internal reservation, or an address that is in use, breaks networking.

**The solution:** the scan proposes release only for unused `EXTERNAL` addresses. Apply re-checks the live address.

**Safety guardrail:** internal addresses and `finops-keep` labels stay.

![GCP unused static external IPs: internal addresses stay](docs/diagrams/17-gcp-unused-static-ips.gif)

</details>

<details open>
<summary><strong>18. GCP orphaned disk snapshots</strong> (action: delete)</summary>

<a id="gcp-orphaned-snapshots"></a>

**The problem:** snapshots whose source disk is gone keep billing. A disk in another region must not be treated as gone.

**The solution:** the scan looks up the source disk across the project. Deletion is proposed only when the disk is gone, the snapshot is older than 30 days, and it does not back an image.

**Safety guardrail:** image sources and `finops-keep` snapshots stay. A failed image listing skips the delete.

![GCP orphaned snapshots: project-wide disk lookup](docs/diagrams/18-gcp-orphaned-snapshots.gif)

</details>

### Google Cloud report-only checks (human decides)

<details>
<summary><strong>19. Unattached GCP persistent disks</strong> (report only, older than 7 days)</summary>

<a id="gcp-unattached-disks"></a>

**The problem:** an unattached persistent disk keeps billing. Deleting it loses the data.

**The solution:** the scan reports unattached disks older than 7 days, including regional disks in their own region.

**Safety guardrail:** this finding is report-only.

![GCP unattached persistent disks, report only](docs/diagrams/19-gcp-unattached-disks.gif)

</details>

<details>
<summary><strong>20. Idle GCP Cloud Load Balancers</strong> (report only, 14-day window)</summary>

<a id="gcp-idle-load-balancers"></a>

**The problem:** an idle HTTP or HTTPS load balancer still bills.

**The solution:** the scan reports HTTP/HTTPS forwarding rules with no traffic over 14 days. Empty metric series are unknown, not idle.

**Safety guardrail:** this finding is report-only.

![GCP idle Cloud Load Balancers, report only](docs/diagrams/20-gcp-idle-load-balancers.gif)

</details>

<details>
<summary><strong>22. Idle Vertex AI endpoints and GPU instances</strong> (report only, 14-day window)</summary>

<a id="gcp-idle-ai-gpu"></a>

**The problem:** idle Vertex AI endpoints and GPU instances bill while unused.

**The solution:** the scan reports no requests or GPU utilisation over 14 days. Metrics are queried by resource id. Missing metrics are unknown.

**Safety guardrail:** this finding is report-only.

![GCP idle Vertex AI and GPU instances, report only](docs/diagrams/22-gcp-idle-ai-gpu.gif)

</details>

## Try it without a cloud account

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python examples/demo.py              # AWS (moto) + Azure and GCP in-memory accounts
finops demo --cloud all              # same walkthrough from the CLI
pytest -q                            # 72 tests
```

The demo scans each cloud, previews the plan, changes the world under the plan's feet, shows apply skipping what changed, then runs `finops explain --offline`. No cloud credentials and no API keys.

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

![AI plan reviewer: digest check first, advisory only, never on the apply path](docs/diagrams/23-ai-plan-reviewer.gif)

## Run it against your account (read-only)

```bash
pip install .
finops --profile readonly scan --region eu-west-2 --region us-east-1     # writes plan.json, changes nothing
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

## Layout

```
finops/            checks.py · scan.py · apply.py · model.py · prices.py · handlers.py · cli.py · ai.py · demo.py
finops/providers/  base.py · aws.py · azure.py · gcp.py
tests/             moto-backed AWS tests, plus Azure, GCP, explain and demo coverage
terraform/         modules/finops (the AWS deployment) · examples/basic
examples/demo.py   offline multi-cloud walkthrough
docs/ARCHITECTURE.md  phases, models, providers, checks and safety gates
docs/diagrams/     animated walkthroughs of the safety model and each check
```

See [CONTRIBUTING.md](CONTRIBUTING.md) to add a check or a provider without weakening the approval gate.

## History

v3 (December 2026) adds Azure and Google Cloud providers, idle SageMaker / Azure ML / Vertex AI checks, and optional `finops explain`. The AWS CLI, Lambda handlers, Terraform module and the original 33 moto tests stay compatible.

v2 (September 2026) is a rewrite. v1 was a set of 12 scheduled Lambdas. A review found several stubs, hardcoded prices, and an S3 function that rewrote bucket lifecycle policies without a dry run. v2 keeps the idea and replaces the implementation with the plan and approval model above.

---

MIT licensed · [Abdihakim Said](https://abdihakim-said.github.io), HumanLayer AI Ltd
