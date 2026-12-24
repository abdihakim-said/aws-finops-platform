# aws-finops-platform

**Find cloud waste, then fix it only after a named person approves the exact plan, and only if the resource still looks the way it did at scan time.**

[![CI](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/abdihakim-said/aws-finops-platform/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

![Architecture: a weekly read-only scan writes a plan with a digest to S3, SNS emails it to a named approver, and a separate apply role re-checks each resource live before one of three allowed write actions](docs/architecture.svg)

`scan → plan + digest → named approval → live re-check → opt-in apply` across AWS (Lambda or CLI), Azure and Google Cloud (CLI). Python, Terraform, 72 offline tests.

## Why this exists

Finding waste is easy. Removing it safely is the hard part. A scheduled script that deletes or resizes on its own can remove a snapshot that now backs an AMI, or convert a large gp2 disk to a gp3 that is slower than before. And the account changes between the scan and the moment someone acts.

v1 of this repo was exactly that kind of script (twelve scheduled Lambdas). A review found stubs, hard-coded prices and an S3 function that rewrote bucket lifecycle policies without a dry run. v2 rebuilt it around one idea: **the tool proposes, a person approves a specific plan, and the tool re-checks reality before it touches anything.** v3 added Azure, Google Cloud, idle AI/GPU checks and an optional advisory plan reviewer.

## How it works

1. **Scan** (read-only role) runs the checks and writes `plan.json` with a digest and a 7-day expiry. In Lambda it is triggered weekly by EventBridge and the plan is emailed via SNS.
2. **Approve.** A named person approves that plan id and digest (the CLI makes you type the digest; the Lambda needs `plan_id`, `plan_digest` and `approved_by`).
3. **Apply** (separate write role, off by default) checks expiry, digest and account, then re-checks each action against the live resource and skips anything that changed.

![Plan digest, human approval gate, explicit IAM Deny on finops:keep, and live re-check at apply](docs/diagrams/09-approval-gate-live-recheck.gif)

### What it checks

| | Applyable after approval | Report only (a person decides) |
|---|---|---|
| **AWS** | gp2 → gp3 with IOPS/throughput parity · orphaned EBS snapshots · unattached Elastic IPs | unattached EBS volumes · idle ALB/NLB · idle RDS · EC2 rightsizing (Compute Optimizer) · stale S3 multipart uploads · idle SageMaker endpoints |
| **Azure** | unattached public IPs · orphaned disk snapshots | unattached managed disks · idle load balancers · idle Azure ML compute / GPU VMs |
| **Google Cloud** | unused static external IPs · orphaned disk snapshots | unattached persistent disks · idle load balancers · idle Vertex AI endpoints / GPU instances |

Each check, its billing trap, its guardrail and an animated walkthrough: **[docs/checks.md](docs/checks.md)**.

## Key design decisions

| Decision | Trade-off | Rejected alternative | ADR |
|---|---|---|---|
| Plan + digest + named approval + 7-day expiry | Slower clean-up; a person must read each plan | Scheduled auto-remediation (v1) | [0001](docs/adr/0001-plan-digest-and-named-approval.md) |
| Re-check every action live at apply; skip if the check can't complete | More skips and more read calls on busy accounts | Trusting the plan as written | [0002](docs/adr/0002-live-recheck-at-apply.md) |
| Only three applyable AWS actions, enforced in code **and** IAM | Bigger savings (volumes, RDS, rightsizing) still need a human | Snapshot-then-delete for volumes | [0003](docs/adr/0003-report-only-for-data-losing-actions.md) |
| gp3 conversion matches gp2 baseline IOPS (3/GiB, 100 to 16,000) and 250 MiB/s above 170 GiB | Smaller saving on big disks; saving priced after the extra IOPS | Plain 3,000 IOPS / 125 MiB/s switch, which is slower | [0003](docs/adr/0003-report-only-for-data-losing-actions.md) |
| AI review (`finops explain`) is advisory, can run offline, and has no path to apply | Reviewers still read the plan | Letting a model auto-approve "low-risk" items | [0004](docs/adr/0004-ai-is-advisory-only.md) |
| Honest numbers: us-east-1 list prices, snapshot savings shown as an upper bound and excluded from totals, no Azure/GCP saving without a list price | Totals look smaller | Guessed savings | n/a |

## Security model

- **Two IAM roles.** The scan role reads, writes plans to its own bucket and publishes to its own topic. The apply role can call only `ec2:ModifyVolume`, `ec2:DeleteSnapshot` and `ec2:ReleaseAddress`, with an explicit `Deny` on anything tagged `finops:keep=true` ([terraform/modules/finops/main.tf](terraform/modules/finops/main.tf)).
- **Apply is off by default** (`enable_apply = false`); the function returns `disabled` until a team opts in.
- **Plans contain account and resource IDs**, so the bucket is private, versioned, encrypted, denies non-TLS access and expires objects after 180 days. SNS uses the AWS-managed KMS key.
- **Wrong-account guard:** apply refuses a plan whose account id doesn't match the caller's credentials.
- **Who can approve** is whoever can invoke `finops-apply`. The `approved_by` value is recorded, not authenticated.

Details and reporting: [SECURITY.md](SECURITY.md).

## Failure modes and how they're handled

| What goes wrong | What the tool does |
|---|---|
| Resource changed between scan and apply (EIP attached, volume restored, AMI registered, keep tag added) | Action skipped, with the reason in the apply report |
| Live re-check fails (throttling, permissions, API error) | Action skipped, never assumed safe |
| Plan edited or swapped after approval | Digest mismatch: whole plan rejected |
| Plan older than 7 days | Rejected; run a new scan |
| Credentials for a different account | Rejected before any action |
| `--only` names an action not in the plan | Rejected |
| A write call fails mid-apply | That action is reported `failed`; the rest continue and the report is written |
| CloudWatch has no data for an idle check | Treated as unknown, not idle (load balancers excepted: they publish nothing when idle; see [docs/checks.md](docs/checks.md)) |
| Compute Optimizer not opted in | Rightsizing skipped and noted in the plan |
| Scan Lambda errors | CloudWatch alarm on the function's errors |
| Azure/GCP SDK not installed | CLI prints the install hint and exits |

## Run it in 5 minutes

No cloud account or API key needed:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q                # 72 tests (moto for AWS, in-memory Azure and GCP)
finops demo --cloud all  # scan, preview, change the world, apply skips what changed, explain
```

![Demo: scan, preview, the world changes, apply skips what changed](docs/demo.gif)

Against a real AWS account (scan is read-only; `ReadOnlyAccess` is enough):

```bash
finops --profile readonly scan --region eu-west-2 --region us-east-1     # writes plan.json, changes nothing
finops explain plan.json --offline                                       # optional advisory review
finops --profile ops apply plan.json --approved-by "Jane Doe" --preview  # re-check only
finops --profile ops apply plan.json --approved-by "Jane Doe"            # asks you to type the digest
```

Azure and Google Cloud: `pip install '.[azure]'` or `'.[gcp]'`, then `finops scan --cloud azure|gcp --region <region>`.

Deploy the weekly Lambda version (running cost is a few Lambda, S3, SNS and CloudWatch calls a week):

```hcl
module "finops" {
  source             = "github.com/abdihakim-said/aws-finops-platform//terraform/modules/finops"
  regions            = ["eu-west-2", "us-east-1"]
  notification_email = "platform-team@example.com"
  enable_apply       = false   # report-only until the team trusts the plans
}
```

Approve from the email:

```bash
aws lambda invoke --function-name finops-apply --cli-binary-format raw-in-base64-out \
  --payload '{"plan_id":"<id>","plan_digest":"<digest>","approved_by":"Jane Doe"}' out.json
```

## What I'd do next in production

- **Authenticated approvals.** Replace the free-text `approved_by` with an SSO-backed approval (Slack/Teams button or a signed request), and sign plans with KMS rather than a truncated digest.
- **Multi-account.** Today it is one AWS account per deployment; an Organizations version would assume a role in each member account.
- **Real prices.** Prices are us-east-1 list prices. Pull from the Pricing API or the Cost and Usage Report so Savings Plans and EDP discounts are reflected.
- **Smarter idle detection.** The idle window is fixed (14 days), so month-end batch systems can look idle mid-month; per-tag windows or seasonality would help.
- **Lambda path for Azure and GCP.** Their checks run from the CLI only.
- **v4 (planning only, nothing built):** event-driven scanning and a web control plane, specified in [docs/v4/](docs/v4/README.md).

## Repository layout

```
finops/            scan, plan, apply, explain, demo
  checks.py        AWS read-only checks        apply.py   digest, account and live re-check, opt-in apply
  model.py         Plan, digest, 7-day TTL     ai.py      advisory plan reviewer (offline / OpenAI-compatible / Ollama)
  providers/       aws · azure · gcp           cli.py     finops scan | apply | explain | demo
terraform/         Lambda module (scan role, apply role, bucket, SNS, schedule, alarm) + example
tests/             72 tests: moto AWS, Azure, GCP, explain, CLI, handlers
docs/              architecture.svg · checks.md · adr/ · ARCHITECTURE.md · diagrams/ · v4/ (planning)
```

More: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (v3 design) · [CONTRIBUTING.md](CONTRIBUTING.md) (adding a check without weakening the gate) · static diagram [docs/images/architecture.png](docs/images/architecture.png).

---

Built by [Abdihakim Said](https://abdihakim-said.github.io) · HumanLayer AI ([humanlayer.uk](https://humanlayer.uk)) · MIT licensed
