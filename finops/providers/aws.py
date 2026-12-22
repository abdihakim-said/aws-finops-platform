"""AWS provider: wraps the existing v2 checks and apply path."""

from __future__ import annotations

from ..apply import ApplyReport, apply_plan
from ..checks import ALL_CHECKS, Config
from ..model import Plan
from ..prices import DEFAULT_PRICES, Prices
from ..scan import scan


class AwsProvider:
    name = "aws"

    def __init__(self, session, checks=ALL_CHECKS):
        self.session = session
        self.checks = checks

    def scan(self, regions: list[str], cfg: Config | None = None, prices: Prices = DEFAULT_PRICES) -> Plan:
        from ..scan import DEFAULT_CONFIG
        plan = scan(self.session, regions, cfg or DEFAULT_CONFIG, prices, checks=self.checks)
        plan.cloud = "aws"
        return plan

    def apply(self, plan: Plan, approved_by: str, *, expected_digest: str | None = None,
              only: set[str] | None = None, preview: bool = False) -> ApplyReport:
        return apply_plan(self.session, plan, approved_by, expected_digest=expected_digest,
                          only=only, preview=preview)
