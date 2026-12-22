"""Provider interface shared by AWS, Azure and Google Cloud.

A provider only reads during scan. Apply re-checks each planned action against
live state and skips anything that changed, or anything it cannot confirm.
"""

from __future__ import annotations

from typing import Protocol

from ..apply import ApplyReport
from ..checks import Config
from ..model import Plan
from ..prices import DEFAULT_PRICES, Prices


class MissingSDK(RuntimeError):
    """Raised when a live cloud SDK is needed but the optional extra is not installed."""


class Provider(Protocol):
    name: str

    def scan(self, regions: list[str], cfg: Config = ..., prices: Prices = DEFAULT_PRICES) -> Plan:
        ...

    def apply(self, plan: Plan, approved_by: str, *, expected_digest: str | None = None,
              only: set[str] | None = None, preview: bool = False) -> ApplyReport:
        ...
