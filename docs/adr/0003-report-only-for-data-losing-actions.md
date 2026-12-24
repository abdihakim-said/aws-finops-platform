# 0003: Only three reversible-in-spirit actions can be applied

**Status:** accepted

## Context

Many waste findings (unattached volumes, idle RDS, idle load balancers, idle SageMaker endpoints, over-provisioned EC2) can only be fixed by losing data or affecting availability. The tool cannot know whether a "quiet" database is a month-end batch system.

## Decision

Only three AWS actions are applyable: `ModifyVolume` (gp2 to gp3), `DeleteSnapshot` (orphaned only) and `ReleaseAddress` (unassociated only). Everything else is written to the plan as report-only with advice for a person. This is enforced twice:

- in code: `HANDLERS` in `finops/apply.py` has exactly those three action types;
- in IAM: the apply role in `terraform/modules/finops/main.tf` allows only those three calls, plus an explicit `Deny` on resources tagged `finops:keep=true`, so a bug in the Python cannot widen the blast radius.

The gp2 to gp3 change sets IOPS and throughput to match the gp2 baseline (`3 IOPS/GiB` clamped to 100 to 16,000, and 250 MiB/s above 170 GiB; `finops/checks.py`) so the cheaper disk is never slower. Savings are priced after the extra IOPS, and volumes with no saving are skipped.

## Alternatives considered

- **Snapshot-then-delete for volumes**: tempting, but it still changes availability for anything that re-attaches the volume, and the snapshot keeps costing.
- **Plain gp3 switch (3,000 IOPS / 125 MiB/s)**: what many scripts do; it makes large gp2 volumes slower.

## Consequences

- The savings the tool can realise on its own are modest; the bigger items still need a human decision.
- Missing CloudWatch metrics are treated as unknown, not idle, which under-reports some waste.
