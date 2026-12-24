# 0001: Plan, digest and named approval instead of scheduled clean-up

**Status:** accepted (v2, kept in v3)

## Context

v1 was twelve scheduled Lambdas that acted on what they found. A review found stubs, hard-coded prices and an S3 function that rewrote bucket lifecycle policies with no dry run. A clean-up job that deletes the wrong snapshot or slows a production disk costs more than the waste it removes, and nobody can say afterwards who agreed to it.

## Decision

`scan` only reads and writes a `Plan` (`finops/model.py`). The plan carries a digest (the first 16 hex characters of a SHA-256 over its canonical JSON) and expires after 7 days (`PLAN_TTL`). `apply_plan` (`finops/apply.py`) refuses to run unless:

- an approver name is given,
- the plan has not expired,
- the digest matches the one the approver was shown (`--digest` / the Lambda `plan_digest` field; the CLI makes you type it),
- the credentials belong to the account the plan was written for,
- any `--only` action ids are actually in the plan.

## Alternatives considered

- **Scheduled auto-remediation** (v1): fastest, but no human context and no audit of intent.
- **Ticket-based approval outside the tool**: the approval and the change drift apart; nothing proves the approved list is the list that ran.
- **Signed plans (KMS)**: stronger than a digest, but needs key management for a tool most teams run weekly. Worth adding if approvals move to a chat button.

## Consequences

- Clean-up is slower: a person has to read and approve each plan.
- The approver name is a free-text string. It records intent, not an authenticated identity; in Lambda, who can approve is decided by who can invoke `finops-apply` (IAM).
- The digest is truncated to 64 bits. That is enough to detect an edited or swapped plan, not to resist a deliberate collision attack.
