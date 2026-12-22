# AWS FinOps: find the waste, fix it only after approval

[![ci](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml)

An open-source tool that finds common AWS waste and turns it into a **plan**, like `terraform plan` for cost clean-up. Nothing changes until a named person approves that exact plan. At that point every action is re-checked against the live resource, so anything that changed since the scan is skipped.

Finding waste is easy. **Removing it safely is the hard part**: an automated clean-up that deletes the wrong snapshot or slows down a production disk costs more than the bill it saved. This tool is built around that problem.

[How it works](#how-it-works) · [Problems & Solutions](#problems-solutions-and-architecture) · [Try it offline](#try-it-without-an-aws-account) · [Deploy with Terraform](#deploy-it-terraform) · [Roadmap](#roadmap)

![Demo: scan, preview, the world changes, apply skips what changed](docs/demo.gif)

## How it works

**The problem:** a scheduled script that deletes or resizes on its own can remove a snapshot that now backs an AMI, or convert a production disk without matching its gp2 baseline. The account also changes between the scan and the moment someone acts.

**The solution:** scan writes a plan and a SHA-256 digest. A named person approves that exact plan. Apply checks the digest, refuses anything tagged `finops:keep=true` in code and with an explicit IAM `Deny`, re-checks each resource against live AWS, and skips anything that changed since the scan. Plans expire after 7 days.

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

## What it checks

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

Only the three safe, reversible-in-spirit actions can be applied. Everything that loses data or affects availability is reported for a human to decide.

## Problems, Solutions and Architecture

Each check below follows the same pattern: the billing trap, what the tool does, the safety guardrail, then the animated walkthrough.

### Actionable fixes (applied only after approval)

These three can be applied after a named person approves the plan. Apply re-checks each resource first. Anything tagged `finops:keep` is left alone.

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

## Try it without an AWS account

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python examples/demo.py      # mocked AWS account (moto)
pytest -q                    # 33 tests
```

Output of the demo, abridged:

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

## Run it against your account (read-only)

```bash
pip install .
finops --profile readonly scan --region eu-west-2 --region us-east-1     # writes plan.json, changes nothing
finops --profile ops apply plan.json --approved-by "Jane Doe" --preview  # re-check only
finops --profile ops apply plan.json --approved-by "Jane Doe"            # asks you to type the plan digest
```

`scan` needs only read permissions (the `ReadOnlyAccess` managed policy is enough). `apply --only <action-id>` applies a subset.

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
- **Honest numbers.** Savings use us-east-1 list prices and say so. A snapshot's saving is shown as an upper bound and excluded from totals, because the billed size of an incremental snapshot isn't exposed. Rightsizing comes from Compute Optimizer rather than a guess.

## Limitations

- Prices are us-east-1 list prices. Other regions and discounts (Savings Plans, EDP) differ; pass your own `Prices`.
- One account per deployment. For an organisation, run it per account, or extend `scan()` to assume a role in each member account.
- Compute Optimizer must be opted in for rightsizing findings; otherwise the plan notes that the check was skipped.
- Idle checks use a fixed window (14 days by default). Month-end batch systems may look idle mid-month, which is one reason those findings are report-only.

## Layout

```
finops/          checks.py (read-only checks) · scan.py · apply.py · model.py · prices.py · handlers.py · cli.py
tests/           moto-backed tests: checks, apply safety, Lambda handlers, CLI
terraform/       modules/finops (the deployment) · examples/basic
examples/demo.py offline walkthrough
docs/diagrams/   animated walkthroughs of the safety model and each check
```

## Roadmap

These items are planned for v3. They are not shipped in v2.

- **Multi-cloud providers (Azure and Google Cloud):** extend the same plan, digest, approve, live re-check, apply safety engine to Azure and GCP waste checks.
- **Optional AI plan reviewer (`finops explain`):** a bring-your-own API key or local Ollama summary that explains plans in plain English and flags hidden risks, such as month-end batch databases or shared load balancers, without bypassing deterministic approvals.
- **AI and GPU waste checks:** detect idle SageMaker, Azure ML, and Vertex AI endpoints and underused GPU compute.

## History

v2 (September 2026) is a rewrite. v1 was a set of 12 scheduled Lambdas. A review found several stubs, hardcoded prices, and an S3 function that rewrote bucket lifecycle policies without a dry run. v2 keeps the idea and replaces the implementation with the plan and approval model above.

---

MIT licensed · [Abdihakim Said](https://abdihakim-said.github.io), HumanLayer AI Ltd
