# 0002: Re-check every action against the live resource at apply time

**Status:** accepted

## Context

A plan written on Monday may be approved on Wednesday. In between, someone may attach an Elastic IP, restore a volume, register an AMI from a snapshot or tag a disk `finops:keep`. Acting on the plan as written would act on a world that no longer exists.

## Decision

Each action type has a check function in `finops/apply.py` (`_check_volume`, `_check_snapshot`, `_check_address`) that re-reads the resource before the write. The action is **skipped** if:

- the resource is gone, or is no longer in the state that justified the action (volume no longer gp2, address now associated, source volume exists again, snapshot now backs an AMI),
- it is now tagged `finops:keep` or managed by AWS Backup or DLM,
- the check itself cannot be completed (for example a throttling error on `DescribeVolumes`).

`--preview` runs the checks without writing. Azure and Google Cloud providers follow the same contract.

## Alternatives considered

- **Trust the plan**: simpler and faster, but the approval would then cover stale facts.
- **Lock resources between scan and apply**: not possible across EC2/EBS without tagging everything, and it would block teams.

## Consequences

- A busy account can see many skips. That is the intended failure direction: skipped is safe, wrong is not.
- Each apply makes extra read calls (including a `DescribeImages` per snapshot action), so apply is slower on large plans.
