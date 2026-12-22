"""Command line.

  finops scan  --region us-east-1 --region eu-west-2 [--profile p] [--out plan.json]
  finops apply plan.json --approved-by "Jane Doe" [--only <action-id> ...] [--preview] [--yes]
  finops explain plan.json [--offline] [--digest DIGEST]
  finops demo [--cloud all|aws|azure|gcp]

`scan` only needs read access. `apply` shows the plan digest and asks for
confirmation unless --yes is given. `explain` is advisory and never applies.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ai import ExplainError, explain_plan, load_plan
from .apply import PlanRejected, apply_plan
from .checks import Config
from .demo import run_demo
from .model import Plan
from .providers.base import MissingSDK
from .scan import render, scan


def _aws_session(profile: str | None):
    import boto3
    return boto3.Session(profile_name=profile)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="finops", description="Find cloud waste; fix it only after approval.")
    p.add_argument("--profile")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="read-only scan; writes a plan")
    s.add_argument("--region", action="append", required=True)
    s.add_argument("--out", default="plan.json")
    s.add_argument("--cloud", default="aws", choices=("aws", "azure", "gcp"))
    s.add_argument("--snapshot-min-age-days", type=int, default=30)
    s.add_argument("--idle-window-days", type=int, default=14)
    a = sub.add_parser("apply", help="apply an approved plan")
    a.add_argument("plan")
    a.add_argument("--approved-by", required=True)
    a.add_argument("--only", action="append", help="action ID to apply (repeatable); default: all")
    a.add_argument("--preview", action="store_true", help="re-check everything, change nothing")
    a.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    e = sub.add_parser("explain", help="advisory review of an existing plan; never applies")
    e.add_argument("plan")
    e.add_argument("--digest", help="reject the review if the plan digest does not match")
    e.add_argument("--offline", action="store_true", help="deterministic heuristic review; no API key")
    e.add_argument("--provider", default="openai", choices=("openai", "ollama", "offline"))
    e.add_argument("--model")
    e.add_argument("--base-url")
    d = sub.add_parser("demo", help="offline multi-cloud walkthrough; no credentials")
    d.add_argument("--cloud", default="all", choices=("all", "aws", "azure", "gcp"))
    args = p.parse_args(argv)

    if args.cmd == "demo":
        run_demo(args.cloud)
        return 0

    if args.cmd == "explain":
        try:
            plan = load_plan(Path(args.plan).read_text(), expected_digest=args.digest)
            review = explain_plan(plan, offline=args.offline or args.provider == "offline",
                                  provider=args.provider, model=args.model, base_url=args.base_url)
        except ExplainError as err:
            print(f"Rejected: {err}", file=sys.stderr)
            return 2
        print(review.render())
        return 0

    if args.cmd == "scan":
        cfg = Config(snapshot_min_age_days=args.snapshot_min_age_days, idle_window_days=args.idle_window_days)
        try:
            if args.cloud == "aws":
                plan = scan(_aws_session(args.profile), args.region, cfg)
            elif args.cloud == "azure":
                from .providers.azure import AzureProvider
                plan = AzureProvider().scan(args.region, cfg)
            else:
                from .providers.gcp import GcpProvider
                plan = GcpProvider().scan(args.region, cfg)
        except MissingSDK as err:
            print(str(err), file=sys.stderr)
            return 2
        Path(args.out).write_text(plan.to_json())
        print(render(plan))
        print(f"\nPlan written to {args.out}. Nothing was changed.")
        return 0

    plan = Plan.from_json(Path(args.plan).read_text())
    print(render(plan))
    if not (args.preview or args.yes):
        answer = input(f"\nApply plan {plan.plan_id} (digest {plan.digest()}) as {args.approved_by!r}? "
                       "Type the digest to confirm: ")
        if answer.strip() != plan.digest():
            print("Not confirmed; nothing changed.")
            return 1
    try:
        cloud = getattr(plan, "cloud", "aws") or "aws"
        only = set(args.only) if args.only else None
        if cloud == "aws":
            report = apply_plan(_aws_session(args.profile), plan, args.approved_by, only=only,
                                preview=args.preview)
        elif cloud == "azure":
            from .providers.azure import AzureProvider
            report = AzureProvider().apply(plan, args.approved_by, only=only, preview=args.preview)
        elif cloud == "gcp":
            from .providers.gcp import GcpProvider
            report = GcpProvider().apply(plan, args.approved_by, only=only, preview=args.preview)
        else:
            print(f"Rejected: unknown cloud {cloud}", file=sys.stderr)
            return 2
    except PlanRejected as err:
        print(f"Rejected: {err}", file=sys.stderr)
        return 2
    except MissingSDK as err:
        print(str(err), file=sys.stderr)
        return 2
    for o in report.outcomes:
        print(f"{o.status:<12} {o.action_id}  {o.reason}")
    return 0 if report.count("failed") == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
