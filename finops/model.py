"""Findings, actions and plans.

A finding is something worth a human's attention. Some findings carry an
action the tool can take; the rest are report-only because the safe fix
needs context the tool doesn't have (deleting a volume loses data, stopping
a database breaks whoever still uses it).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

PLAN_TTL = timedelta(days=7)
KEEP_TAG = "finops:keep"
GCP_KEEP_LABEL = "finops-keep"
CLOUDS = ("aws", "azure", "gcp")


def now() -> datetime:
    return datetime.now(timezone.utc)


def tags_of(resource: dict) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in resource.get("Tags", []) or []}


def is_kept(resource: dict) -> bool:
    return tags_of(resource).get(KEEP_TAG, "").lower() == "true"


def labels_of(resource: dict) -> dict[str, str]:
    return {str(k): str(v) for k, v in (resource.get("labels") or resource.get("Labels") or {}).items()}


def is_kept_azure(resource: dict) -> bool:
    tags = resource.get("tags") or resource.get("Tags") or {}
    if isinstance(tags, list):
        tags = tags_of({"Tags": tags})
    return str(tags.get(KEEP_TAG, "")).lower() == "true"


def is_kept_gcp(resource: dict) -> bool:
    return labels_of(resource).get(GCP_KEEP_LABEL, "").lower() == "true"


def _drop_default_cloud(value):
    """Keep AWS plan JSON identical to v2 so existing digests still match."""
    if isinstance(value, dict):
        cleaned = {k: _drop_default_cloud(v) for k, v in value.items()}
        if cleaned.get("cloud") == "aws":
            cleaned.pop("cloud")
        return cleaned
    if isinstance(value, list):
        return [_drop_default_cloud(v) for v in value]
    return value


@dataclass
class Action:
    type: str            # modify_volume | delete_snapshot | release_address | ...
    region: str
    resource_id: str
    params: dict = field(default_factory=dict)
    id: str = ""
    cloud: str = "aws"

    def __post_init__(self):
        if not self.id:
            if self.cloud and self.cloud != "aws":
                self.id = f"{self.cloud}:{self.type}:{self.region}:{self.resource_id}"
            else:
                self.id = f"{self.type}:{self.region}:{self.resource_id}"


@dataclass
class Finding:
    check: str
    region: str
    resource_id: str
    summary: str
    monthly_saving_usd: float | None = None   # None = can't estimate honestly
    action: Action | None = None
    detail: dict = field(default_factory=dict)
    cloud: str = "aws"


@dataclass
class Plan:
    account_id: str
    regions: list[str]
    findings: list[Finding]
    plan_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str = field(default_factory=lambda: now().isoformat())
    expires_at: str = field(default_factory=lambda: (now() + PLAN_TTL).isoformat())
    notes: list[str] = field(default_factory=list)
    cloud: str = "aws"

    @property
    def actions(self) -> list[Action]:
        return [f.action for f in self.findings if f.action]

    def total_saving(self, actionable_only: bool = False) -> float:
        return round(sum(f.monthly_saving_usd or 0 for f in self.findings
                         if f.action or not actionable_only), 2)

    def expired(self, at: datetime | None = None) -> bool:
        return (at or now()) > datetime.fromisoformat(self.expires_at)

    def to_json(self) -> str:
        return json.dumps(_drop_default_cloud(asdict(self)), indent=2, sort_keys=True, default=str)

    def digest(self) -> str:
        """Fingerprint of the plan, recorded with every approval."""
        return hashlib.sha256(self.to_json().encode()).hexdigest()[:16]

    @classmethod
    def from_json(cls, text: str) -> Plan:
        raw = json.loads(text)
        findings = []
        for f in raw.pop("findings"):
            action = Action(**f.pop("action")) if f.get("action") else None
            f.pop("action", None)
            findings.append(Finding(**f, action=action))
        return cls(findings=findings, **raw)
