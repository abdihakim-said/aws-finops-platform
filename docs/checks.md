# Checks in detail

Every check `aws-finops-platform` runs, the billing trap behind it, what the tool does, the safety guardrail, and an animated walkthrough. The [README](../README.md) has the short version.

## Summary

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

## Problems, solutions and walkthroughs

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
| 09 | Plan digest, approval gate and live re-check | [README: how it works](../README.md#how-it-works) |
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

![Orphaned EBS snapshots cleanup: snapshots older than 30 days whose source volume is gone, leaving AMI-backed and finops:keep snapshots untouched](diagrams/01-orphaned-ebs-snapshots.gif)

</details>

<details open>
<summary><strong>02. EBS gp2 to gp3</strong> (action: convert)</summary>

<a id="ebs-gp2-to-gp3"></a>

**The problem:** in-use `gp2` volumes cost more than `gp3`. A plain `gp3` switch gives 3,000 IOPS and 125 MiB/s, which is slower than `gp2` baseline on large volumes.

**The solution:** the scan converts in-use `gp2` volumes to `gp3` and sets IOPS and throughput to match `gp2` baseline: 3 IOPS/GB (100 to 16,000), and 250 MiB/s over 170 GiB. Volumes already modifying, unattached, or with no saving after the extra IOPS are skipped.

**Safety guardrail:** baseline IOPS and throughput are preserved. Volumes tagged `finops:keep` stay as they are. Apply skips a volume that is no longer `gp2`.

![EBS gp2 to gp3 volume migration preserving baseline IOPS and throughput, leaving finops:keep volumes untouched](diagrams/02-ebs-gp2-to-gp3.gif)

</details>

<details open>
<summary><strong>03. Unattached Elastic IPs</strong> (action: release)</summary>

<a id="unattached-elastic-ips"></a>

**The problem:** an Elastic IP that is not associated with anything still bills $3.65/month.

**The solution:** the scan proposes release for addresses with no association. Apply re-checks the live address and skips it if it is associated again.

**Safety guardrail:** attached addresses, and addresses tagged `finops:keep`, stay in the account.

![Unattached Elastic IPs release, leaving attached addresses and finops:keep addresses untouched](diagrams/03-unattached-elastic-ips.gif)

</details>

### Report-only checks (human decides)

These findings go into the plan for a person to decide. The apply role cannot delete volumes, stop databases, or remove load balancers.

<details>
<summary><strong>04. Unattached EBS volumes</strong> (report only, older than 7 days)</summary>

<a id="unattached-ebs-volumes"></a>

**The problem:** a volume in the `available` state keeps billing after the instance is gone. Deleting it loses the data on that disk.

**The solution:** the scan reports `available` volumes older than 7 days. The plan says to snapshot the volume first, then delete it.

**Safety guardrail:** this finding is report-only. The apply role cannot delete volumes. Volumes tagged `finops:keep` are omitted.

![Unattached EBS volumes report-only after 7 days: scan writes the plan and emails a human](diagrams/04-unattached-ebs-volumes.gif)

</details>

<details>
<summary><strong>05. Idle load balancers</strong> (report only, 14-day window)</summary>

<a id="idle-load-balancers"></a>

**The problem:** an idle application or network load balancer still incurs hourly charges. Removing one can break a quiet but still needed path.

**The solution:** the scan reports ALBs with zero `RequestCount`, and NLBs with zero `NewFlowCount`, over 14 days. The load balancer must also be older than that window. Load balancers publish no traffic metrics when idle, so no data counts as idle.

**Safety guardrail:** this finding is report-only. The apply role cannot remove load balancers.

![Idle ALB and NLB load balancers report-only over a 14-day window](diagrams/05-idle-load-balancers.gif)

</details>

<details>
<summary><strong>06. Idle RDS instances</strong> (report only, 14-day window)</summary>

<a id="idle-rds-instances"></a>

**The problem:** an idle RDS instance keeps billing. Stopping or deleting it breaks whoever still uses it. A month-end batch database can look idle mid-month.

**The solution:** the scan reports available instances older than the idle window with zero `DatabaseConnections` over 14 days. Missing metrics are treated as unknown, not idle. The plan says to confirm with the owner, take a final snapshot, then stop or delete.

**Safety guardrail:** this finding is report-only. The apply role cannot stop or delete databases.

![Idle RDS instances report-only over a 14-day window](diagrams/06-idle-rds-databases.gif)

</details>

<details>
<summary><strong>07. EC2 rightsizing</strong> (report only)</summary>

<a id="ec2-rightsizing"></a>

**The problem:** over-provisioned EC2 instances waste spend. A home-grown CPU rule can recommend the wrong size.

**The solution:** the scan reports instances that AWS Compute Optimizer marks `OVER_PROVISIONED`, using the top-ranked recommendation. Resizing needs a stop and start in a maintenance window.

**Safety guardrail:** this finding is report-only. Compute Optimizer must be opted in, otherwise the plan notes that the check was skipped.

![EC2 rightsizing recommendations from AWS Compute Optimizer, report only](diagrams/07-ec2-rightsizing.gif)

</details>

<details>
<summary><strong>08. S3 stale multipart uploads</strong> (report only, older than 7 days)</summary>

<a id="s3-stale-multipart-uploads"></a>

**The problem:** incomplete multipart uploads are billed but invisible in the S3 console.

**The solution:** the scan reports buckets that have incomplete uploads older than 7 days and no enabled `AbortIncompleteMultipartUpload` lifecycle rule. Adding that rule is the fix.

**Safety guardrail:** this finding is report-only. The tool does not rewrite bucket lifecycle policies.

![S3 stale multipart uploads older than 7 days, and the AbortIncompleteMultipartUpload lifecycle rule](diagrams/08-s3-multipart-uploads.gif)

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

![Multi-cloud engine: read-only scans on AWS, Azure and Google Cloud write one plan with a SHA-256 digest, a named person approves it, and apply re-checks live resources first](diagrams/10-multicloud-engine.gif)

</details>

<details open>
<summary><strong>11. Azure safe clean-up</strong> (public IPs and snapshots after approval, disks report only)</summary>

<a id="azure-safe-clean-up"></a>

**The problem:** unattached managed disks, unattached public IPs and orphaned disk snapshots keep billing after the workload is gone. Deleting a disk loses its data, and deleting the wrong snapshot can remove an image's restore point.

**The solution:** a read-only scan writes a plan. It proposes releasing unattached public IPs and deleting orphaned snapshots older than 30 days whose source disk is gone. Unattached managed disks older than 7 days are reported, with the advice to snapshot first, then delete.

**Safety guardrail:** apply checks the digest, then re-checks each live resource and skips anything that changed or is tagged `finops:keep`. Disks, idle load balancers and idle Azure ML compute are report-only.

![Azure safe clean-up: unattached managed disks, unattached public IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](diagrams/11-azure-safe-cleanup.gif)

</details>

<details open>
<summary><strong>12. Google Cloud safe clean-up</strong> (static IPs and snapshots after approval, disks report only)</summary>

<a id="gcp-safe-clean-up"></a>

**The problem:** unused static external IPs, unattached persistent disks and orphaned disk snapshots keep billing quietly. Releasing or deleting the wrong one can break something that still needs it.

**The solution:** a read-only scan through the Google Cloud APIs writes a plan. It proposes releasing unused static external IPs and deleting orphaned snapshots older than 30 days whose source disk is gone. Unattached persistent disks older than 7 days are reported, with the advice to snapshot first, then delete.

**Safety guardrail:** apply checks the digest, then re-checks each live resource and skips anything that changed or is labelled `finops-keep`. Disks, idle load balancers and idle Vertex AI endpoints are report-only.

![Google Cloud safe clean-up: unattached persistent disks, unused static external IPs and orphaned disk snapshots go through a read-only scan, a plan with a digest, human approval, and a live re-check before apply](diagrams/12-gcp-safe-cleanup.gif)

</details>

<details open>
<summary><strong>13. AI plan reviewer and idle AI/GPU endpoints</strong> (advisory and report only)</summary>

<a id="ai-plan-reviewer-idle-aigpu-endpoints"></a>

**The problem:** idle SageMaker, Azure ML and Vertex AI endpoints, and idle GPU machines, keep billing while nobody uses them. And a long plan is hard to review, so an approver can miss the risky items.

**The solution:** the scan reports idle AI endpoints and GPU machines over the 14-day window, and treats missing metrics as unknown, not idle. Optional `finops explain` reads the plan, checks its digest, and writes a plain-English summary, risk flags and a priority-ranked action list. It works offline, or with any OpenAI-compatible endpoint or a local Ollama model.

**Safety guardrail:** idle AI and GPU findings are report-only. The review is advisory only. It has no write access, never approves a plan and never applies a change. A named person still approves the exact digest, and apply still re-checks live resources.

![AI plan reviewer and idle AI/GPU waste: idle SageMaker, Azure ML and Vertex AI endpoints go into the plan, optional read-only finops explain writes a plain-English risk summary, and a named person approves, with no AI write access](diagrams/13-ai-plan-reviewer-gpu-waste.gif)

</details>

