"""Optional plan reviewer.

AI review is advisory only. It never approves a plan, never applies a change,
and never replaces the named human approval or the live re-check.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .model import Plan

DISCLAIMER = (
    "This review is advisory only. It does not approve the plan, does not apply any change, "
    "and does not replace a named human approval or the live re-check at apply time."
)

SYSTEM_PROMPT = (
    "You review a FinOps clean-up plan. You must not approve, apply, or tell the reader to skip "
    "human approval or the live re-check. Reply in plain English with three sections: "
    "1) executive summary suitable for Slack or a pull request, "
    "2) risk flags, 3) priority-ranked actions with the safest high-savings wins first. "
    "State clearly that the review is advisory only."
)


class ExplainError(Exception):
    pass


@dataclass
class Review:
    summary: str
    risk_flags: list[str] = field(default_factory=list)
    ranked_actions: list[str] = field(default_factory=list)
    source: str = "offline"
    disclaimer: str = DISCLAIMER

    def render(self) -> str:
        lines = [
            "AI plan review (advisory only)",
            "",
            self.summary,
            "",
            "Risk flags:",
        ]
        if self.risk_flags:
            lines.extend(f"  - {flag}" for flag in self.risk_flags)
        else:
            lines.append("  - none identified from the plan contents")
        lines += ["", "Priority-ranked actions:"]
        if self.ranked_actions:
            lines.extend(f"  {i}. {item}" for i, item in enumerate(self.ranked_actions, 1))
        else:
            lines.append("  (no actions in this plan)")
        lines += ["", self.disclaimer]
        return "\n".join(lines)


def load_plan(text: str, expected_digest: str | None = None) -> Plan:
    plan = Plan.from_json(text)
    digest = plan.digest()
    if expected_digest is not None and expected_digest != digest:
        raise ExplainError("plan digest does not match; refusing to explain a plan that was altered")
    return plan


def _risk_flags(plan: Plan) -> list[str]:
    flags = []
    for finding in plan.findings:
        if finding.check == "idle_rds":
            flags.append(
                f"{finding.resource_id}: idle RDS can be a month-end batch database that looks quiet mid-month"
            )
        if finding.check == "idle_load_balancer":
            flags.append(
                f"{finding.resource_id}: an idle load balancer may still be a shared dependency for a quiet path"
            )
        if finding.action and finding.action.type == "modify_volume":
            size_hint = finding.summary
            if any(token in size_hint for token in ("GiB", "gp2")):
                # Large in-use disks deserve a maintenance-window look even though gp3 keeps baseline IOPS.
                try:
                    size = int(finding.summary.split()[0])
                except (ValueError, IndexError):
                    size = 0
                if size >= 1000:
                    flags.append(
                        f"{finding.resource_id}: high-value disk modification ({size} GiB); "
                        "confirm the volume is not mid-maintenance"
                    )
        if finding.action and finding.action.type == "delete_snapshot":
            size = (finding.detail or {}).get("volume_size_gb") or (finding.detail or {}).get("disk_size_gb") or 0
            try:
                size = int(size)
            except (TypeError, ValueError):
                size = 0
            if size >= 100:
                flags.append(
                    f"{finding.resource_id}: large snapshot delete ({size} GiB source); "
                    "confirm it is not a restore point someone still needs"
                )
        if finding.check in ("idle_sagemaker_endpoint", "idle_ml_compute", "idle_vertex_or_gpu"):
            flags.append(
                f"{finding.resource_id}: idle AI or GPU capacity is report-only; confirm with the owner "
                "before stopping it"
            )
    return flags


def _ranked_actions(plan: Plan) -> list[str]:
    actionable = [f for f in plan.findings if f.action]
    report = [f for f in plan.findings if not f.action]
    actionable.sort(key=lambda f: (-(f.monthly_saving_usd or 0), f.check, f.resource_id))
    report.sort(key=lambda f: (-(f.monthly_saving_usd or 0), f.check, f.resource_id))
    ranked = []
    for finding in actionable + report:
        saving = (f"${finding.monthly_saving_usd:,.2f}/month"
                  if finding.monthly_saving_usd is not None else "saving not estimated")
        kind = "apply after approval" if finding.action else "report only"
        cloud = finding.cloud or plan.cloud or "aws"
        ranked.append(f"{finding.check} {finding.resource_id} ({cloud}, {kind}, {saving}): {finding.summary}")
    return ranked


def offline_review(plan: Plan) -> Review:
    actionable = [f for f in plan.findings if f.action]
    report = [f for f in plan.findings if not f.action]
    cloud = plan.cloud or "aws"
    summary = (
        f"Plan {plan.plan_id} (digest {plan.digest()}) for {cloud} account {plan.account_id} "
        f"lists {len(plan.findings)} findings: {len(actionable)} can be applied after a named person "
        f"approves this digest, and {len(report)} are report-only. "
        f"Estimated saving from approvable actions is ${plan.total_saving(actionable_only=True):,.2f}/month. "
        "Nothing in this review changes a resource."
    )
    slack = (
        f"Slack / PR: FinOps plan {plan.plan_id} digest {plan.digest()} is ready for human approval. "
        f"{len(actionable)} actions, {len(report)} report-only findings."
    )
    return Review(summary=summary + " " + slack, risk_flags=_risk_flags(plan),
                  ranked_actions=_ranked_actions(plan), source="offline")


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 30) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise ExplainError(f"AI endpoint returned HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise ExplainError(f"could not reach AI endpoint ({e.reason})") from e


def _chat(url: str, model: str, plan: Plan, api_key: str | None) -> str:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": plan.to_json()},
        ],
        "temperature": 0,
    }
    data = _post_json(url, payload, headers)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise ExplainError("AI endpoint returned an unexpected response") from e


def llm_review(plan: Plan, *, provider: str = "openai", model: str | None = None,
               base_url: str | None = None, api_key: str | None = None) -> Review:
    if provider == "ollama":
        root = (base_url or os.environ.get("FINOPS_AI_BASE_URL") or "http://localhost:11434").rstrip("/")
        url = root if root.endswith("/chat/completions") else f"{root}/v1/chat/completions"
        text = _chat(url, model or os.environ.get("FINOPS_AI_MODEL") or "llama3.2", plan, api_key=None)
        source = "ollama"
    else:
        key = api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ExplainError("OPENAI_API_KEY is not set; use --offline or --provider ollama")
        root = (base_url or os.environ.get("FINOPS_AI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        url = root if root.endswith("/chat/completions") else f"{root}/chat/completions"
        text = _chat(url, model or os.environ.get("FINOPS_AI_MODEL") or "gpt-4o-mini", plan, api_key=key)
        source = "openai-compatible"
    # Keep the deterministic ranking and flags even when a model writes the summary.
    review = offline_review(plan)
    review.summary = text.strip() + "\n\n" + review.summary
    review.source = source
    return review


def explain_plan(plan: Plan, *, offline: bool = False, provider: str = "openai",
                 model: str | None = None, base_url: str | None = None,
                 api_key: str | None = None) -> Review:
    if offline or provider == "offline":
        return offline_review(plan)
    return llm_review(plan, provider=provider, model=model, base_url=base_url, api_key=api_key)
