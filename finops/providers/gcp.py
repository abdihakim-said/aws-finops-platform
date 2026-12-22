"""Google Cloud waste checks and apply, with an optional SDK and a mockable client.

Live scans need `pip install 'aws-finops[gcp]'`. Tests and the offline demo
inject a client that implements GcpClient, so no GCP credentials are required.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from ..apply import ApplyReport, Outcome, PlanRejected
from ..checks import Config
from ..model import GCP_KEEP_LABEL, Action, Finding, Plan, is_kept_gcp, now
from ..prices import DEFAULT_PRICES, Prices
from .base import MissingSDK

GCP_INSTALL_HINT = "Google Cloud SDK not installed. pip install 'aws-finops[gcp]'"


class GcpClient(Protocol):
    project_id: str

    def list_addresses(self, region: str) -> list[dict]: ...
    def get_address(self, region: str, resource_id: str) -> dict | None: ...
    def delete_address(self, region: str, resource_id: str) -> None: ...
    def list_snapshots(self, region: str) -> list[dict]: ...
    def get_snapshot(self, region: str, resource_id: str) -> dict | None: ...
    def delete_snapshot(self, region: str, resource_id: str) -> None: ...
    def list_disks(self, region: str) -> list[dict]: ...
    def disk_exists(self, region: str, resource_id: str) -> bool | None: ...
    def list_images(self, region: str) -> list[dict]: ...
    def list_load_balancers(self, region: str) -> list[dict]: ...
    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None: ...
    def list_vertex_endpoints(self, region: str) -> list[dict]: ...
    def list_gpu_instances(self, region: str) -> list[dict]: ...


def _parse_time(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _snapshot_backs_image(snapshot_id: str, images: list[dict]) -> bool:
    for image in images:
        source = image.get("source_snapshot") or image.get("sourceSnapshot")
        if source == snapshot_id or (isinstance(source, str) and source.endswith("/" + snapshot_id)):
            return True
        if snapshot_id in (image.get("snapshots") or []):
            return True
    return False


def _is_external_address(addr: dict) -> bool:
    addr_type = (addr.get("address_type") or addr.get("addressType") or "EXTERNAL").upper()
    return addr_type == "EXTERNAL"


def unused_static_ips(client: GcpClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    findings = []
    for addr in client.list_addresses(region):
        status = (addr.get("status") or "").upper()
        if (not _is_external_address(addr) or status == "IN_USE" or addr.get("users")
                or is_kept_gcp(addr)):
            continue
        findings.append(Finding(
            check="unused_static_ip", region=region, resource_id=addr["id"], cloud="gcp",
            summary=f"Static external IP {addr.get('address') or addr.get('name')} is not in use",
            action=Action("release_address", region, addr["id"], cloud="gcp"),
        ))
    return findings


def orphaned_snapshots(client: GcpClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.snapshot_min_age_days)
    images = client.list_images(region)
    findings = []
    for snap in client.list_snapshots(region):
        created = _parse_time(snap.get("creation_timestamp") or snap.get("created_at"))
        source = snap.get("source_disk") or snap.get("sourceDisk")
        status = (snap.get("status") or "READY").upper()
        if (status not in ("READY", "UPLOADED")
                or is_kept_gcp(snap)
                or (created and created > cutoff)
                or _snapshot_backs_image(snap["id"], images)
                or _snapshot_backs_image(snap.get("name", ""), images)):
            continue
        if not source:
            continue  # unknown origin is not treated as an orphan
        exists = client.disk_exists(region, source)
        if exists is None or exists:
            continue
        findings.append(Finding(
            check="orphaned_snapshot", region=region, resource_id=snap["id"], cloud="gcp",
            summary=(f"Source disk {source or 'unknown'} no longer exists; snapshot does not back an image; "
                     "saving omitted because incremental billed size is not exposed"),
            action=Action("delete_snapshot", region, snap["id"], cloud="gcp"),
            detail={"disk_size_gb": snap.get("disk_size_gb") or snap.get("diskSizeGb")},
        ))
    return findings


def unattached_disks(client: GcpClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.volume_min_age_days)
    findings = []
    for disk in client.list_disks(region):
        created = _parse_time(disk.get("creation_timestamp") or disk.get("created_at"))
        users = disk.get("users") or []
        if is_kept_gcp(disk) or users or (created and created > cutoff):
            continue
        findings.append(Finding(
            check="unattached_disk", region=region, resource_id=disk["id"], cloud="gcp",
            summary=(f"{disk.get('size_gb') or disk.get('sizeGb') or '?'} GiB persistent disk is not attached. "
                     "Snapshot it, then delete it"),
        ))
    return findings


def idle_load_balancers(client: GcpClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.min_age)
    findings = []
    for lb in client.list_load_balancers(region):
        created = _parse_time(lb.get("creation_timestamp") or lb.get("created_at"))
        if is_kept_gcp(lb) or (created and created > cutoff):
            continue
        values = client.metric_sum(lb["id"], "loadbalancing.googleapis.com/https/request_count",
                                   cfg.idle_window_days)
        if not values:
            continue  # missing metrics are unknown, not idle
        if sum(values) == 0:
            findings.append(Finding(
                check="idle_load_balancer", region=region, resource_id=lb["id"], cloud="gcp",
                summary=f"Cloud Load Balancer with no traffic in {cfg.idle_window_days} days",
            ))
    return findings


def idle_ai_compute(client: GcpClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    findings = []
    for node in list(client.list_vertex_endpoints(region)) + list(client.list_gpu_instances(region)):
        if is_kept_gcp(node):
            continue
        metric = node.get("idle_metric") or "aiplatform.googleapis.com/prediction/online/request_count"
        values = client.metric_sum(node.get("metric_id") or node["id"], metric, cfg.idle_window_days)
        if not values:
            continue
        idle = (max(values) == 0) if node.get("kind") == "gpu" else (sum(values) == 0)
        if idle:
            kind = node.get("kind") or "vertex-endpoint"
            findings.append(Finding(
                check="idle_vertex_or_gpu", region=region, resource_id=node["id"], cloud="gcp",
                summary=(f"Idle {kind} with no utilisation in {cfg.idle_window_days} days. "
                         "Confirm with the owner before undeploying or stopping it"),
            ))
    return findings


ACTIONABLE_CHECKS = (unused_static_ips, orphaned_snapshots)
REPORT_CHECKS = (unattached_disks, idle_load_balancers, idle_ai_compute)
ALL_CHECKS = ACTIONABLE_CHECKS + REPORT_CHECKS


def _check_address(client: GcpClient, action: Action) -> str | None:
    addr = client.get_address(action.region, action.resource_id)
    if addr is None:
        return "address not found"
    if not _is_external_address(addr):
        return "address is not an external static IP"
    if (addr.get("status") or "").upper() == "IN_USE" or addr.get("users"):
        return "address is now in use"
    if is_kept_gcp(addr):
        return f"address is labelled {GCP_KEEP_LABEL}"
    return None


def _check_snapshot(client: GcpClient, action: Action) -> str | None:
    snap = client.get_snapshot(action.region, action.resource_id)
    if snap is None:
        return "snapshot not found"
    if is_kept_gcp(snap):
        return f"snapshot is labelled {GCP_KEEP_LABEL}"
    images = client.list_images(action.region)
    if _snapshot_backs_image(action.resource_id, images) or _snapshot_backs_image(snap.get("name", ""), images):
        return "snapshot now backs an image"
    source = snap.get("source_disk") or snap.get("sourceDisk")
    if not source:
        return "could not confirm the source disk is gone"
    exists = client.disk_exists(action.region, source)
    if exists is None:
        return "could not confirm the source disk is gone"
    if exists:
        return f"source disk {source} exists again"
    return None


HANDLERS = {
    "release_address": (_check_address, lambda c, a: c.delete_address(a.region, a.resource_id)),
    "delete_snapshot": (_check_snapshot, lambda c, a: c.delete_snapshot(a.region, a.resource_id)),
}


def apply_gcp_plan(client: GcpClient, plan: Plan, approved_by: str, *,
                   expected_digest: str | None = None, only: set[str] | None = None,
                   preview: bool = False) -> ApplyReport:
    if not approved_by.strip():
        raise PlanRejected("an approver name is required")
    if plan.expired():
        raise PlanRejected(f"plan {plan.plan_id} expired at {plan.expires_at}; run a new scan")
    digest = plan.digest()
    if expected_digest is not None and expected_digest != digest:
        raise PlanRejected("plan digest does not match what was approved")
    if plan.account_id != client.project_id:
        raise PlanRejected(f"plan is for project {plan.account_id}, credentials are for {client.project_id}")

    report = ApplyReport(plan.plan_id, digest, approved_by, now().isoformat(), preview)
    unknown = (only or set()) - {a.id for a in plan.actions}
    if unknown:
        raise PlanRejected(f"not in the plan: {sorted(unknown)}")
    for action in plan.actions:
        if only is not None and action.id not in only:
            continue
        if action.type not in HANDLERS:
            report.outcomes.append(Outcome(action.id, "skipped", f"unsupported GCP action {action.type}"))
            continue
        check, execute = HANDLERS[action.type]
        try:
            reason = check(client, action)
        except Exception as e:
            report.outcomes.append(Outcome(action.id, "skipped", f"could not re-check ({type(e).__name__})"))
            continue
        if reason:
            report.outcomes.append(Outcome(action.id, "skipped", reason))
            continue
        if preview:
            report.outcomes.append(Outcome(action.id, "would_apply"))
            continue
        try:
            execute(client, action)
            report.outcomes.append(Outcome(action.id, "applied"))
        except Exception as e:
            report.outcomes.append(Outcome(action.id, "failed", type(e).__name__))
    return report


class MemoryGcpClient:
    """In-memory Google Cloud project used by tests and the offline demo."""

    def __init__(self, project_id: str = "finops-demo"):
        self.project_id = project_id
        self.addresses: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}
        self.disks: dict[str, dict] = {}
        self.images: dict[str, dict] = {}
        self.load_balancers: dict[str, dict] = {}
        self.vertex_endpoints: dict[str, dict] = {}
        self.gpu_instances: dict[str, dict] = {}
        self.metrics: dict[tuple[str, str], list[float] | None] = {}
        self.disk_lookup_error: set[str] = set()

    def list_addresses(self, region: str) -> list[dict]:
        return [a for a in self.addresses.values() if a.get("region", region) == region]

    def get_address(self, region: str, resource_id: str) -> dict | None:
        return self.addresses.get(resource_id)

    def delete_address(self, region: str, resource_id: str) -> None:
        self.addresses.pop(resource_id, None)

    def list_snapshots(self, region: str) -> list[dict]:
        return [s for s in self.snapshots.values() if s.get("region", region) == region]

    def get_snapshot(self, region: str, resource_id: str) -> dict | None:
        return self.snapshots.get(resource_id)

    def delete_snapshot(self, region: str, resource_id: str) -> None:
        self.snapshots.pop(resource_id, None)

    def list_disks(self, region: str) -> list[dict]:
        return [d for d in self.disks.values() if d.get("region", region) == region]

    def disk_exists(self, region: str, resource_id: str) -> bool | None:
        if resource_id in self.disk_lookup_error:
            return None
        return resource_id in self.disks or any(
            d.get("name") == resource_id or d["id"].endswith("/" + resource_id) for d in self.disks.values()
        )

    def list_images(self, region: str) -> list[dict]:
        return list(self.images.values())

    def list_load_balancers(self, region: str) -> list[dict]:
        return [lb for lb in self.load_balancers.values() if lb.get("region", region) == region]

    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None:
        if (resource_id, metric) in self.metrics:
            return self.metrics[(resource_id, metric)]
        # Fall back to any metric recorded for this resource.
        for (rid, _metric), values in self.metrics.items():
            if rid == resource_id:
                return values
        return []

    def list_vertex_endpoints(self, region: str) -> list[dict]:
        return [n for n in self.vertex_endpoints.values() if n.get("region", region) == region]

    def list_gpu_instances(self, region: str) -> list[dict]:
        return [n for n in self.gpu_instances.values() if n.get("region", region) == region]


def live_gcp_client(project_id: str | None = None) -> GcpClient:
    try:
        from google.cloud import compute_v1, monitoring_v3
    except ImportError as e:
        raise MissingSDK(GCP_INSTALL_HINT) from e
    import os
    project = project_id or os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCLOUD_PROJECT")
    if not project:
        raise MissingSDK("Set GOOGLE_CLOUD_PROJECT to scan a live Google Cloud project")
    return LiveGcpClient(project, compute_v1, monitoring_v3)


class LiveGcpClient:
    """Thin wrapper over the optional Google Cloud SDK. Methods match MemoryGcpClient."""

    def __init__(self, project_id, compute_v1, monitoring_v3):
        self.project_id = project_id
        self._compute = compute_v1
        self._monitoring = monitoring_v3
        self._addresses = compute_v1.AddressesClient()
        self._snapshots = compute_v1.SnapshotsClient()
        self._disks = compute_v1.DisksClient()
        self._images = compute_v1.ImagesClient()
        self._forwarding = compute_v1.ForwardingRulesClient()
        self._instances = compute_v1.InstancesClient()

    def list_addresses(self, region: str) -> list[dict]:
        out = []
        for addr in self._addresses.list(project=self.project_id, region=region):
            out.append({
                "id": addr.name, "name": addr.name, "region": region,
                "address": addr.address, "status": addr.status,
                "address_type": getattr(addr, "address_type", None) or "EXTERNAL",
                "users": list(addr.users), "labels": dict(getattr(addr, "labels", {}) or {}),
            })
        return out

    def get_address(self, region: str, resource_id: str) -> dict | None:
        try:
            addr = self._addresses.get(project=self.project_id, region=region, address=resource_id)
        except Exception:
            return None
        return {
            "id": addr.name, "name": addr.name, "region": region, "address": addr.address,
            "status": addr.status, "users": list(addr.users),
            "address_type": getattr(addr, "address_type", None) or "EXTERNAL",
            "labels": dict(getattr(addr, "labels", {}) or {}),
        }

    def delete_address(self, region: str, resource_id: str) -> None:
        self._addresses.delete(project=self.project_id, region=region, address=resource_id).result()

    def _source_disk_region(self, source_disk: str | None) -> str | None:
        if not source_disk:
            return None
        parts = source_disk.split("/")
        if "zones" in parts:
            zone = parts[parts.index("zones") + 1]
            return zone.rsplit("-", 1)[0]
        if "regions" in parts:
            return parts[parts.index("regions") + 1]
        return None

    def list_snapshots(self, region: str) -> list[dict]:
        out = []
        for snap in self._snapshots.list(project=self.project_id):
            source_region = self._source_disk_region(snap.source_disk)
            if source_region and source_region != region:
                continue
            if not source_region:
                continue  # unknown origin is not scanned as a regional orphan
            out.append({
                "id": snap.name, "name": snap.name, "region": region,
                "creation_timestamp": snap.creation_timestamp, "source_disk": snap.source_disk,
                "disk_size_gb": snap.disk_size_gb, "status": snap.status,
                "labels": dict(snap.labels or {}),
            })
        return out

    def get_snapshot(self, region: str, resource_id: str) -> dict | None:
        try:
            snap = self._snapshots.get(project=self.project_id, snapshot=resource_id)
        except Exception:
            return None
        return {
            "id": snap.name, "name": snap.name, "region": region,
            "creation_timestamp": snap.creation_timestamp, "source_disk": snap.source_disk,
            "disk_size_gb": snap.disk_size_gb, "status": snap.status, "labels": dict(snap.labels or {}),
        }

    def delete_snapshot(self, region: str, resource_id: str) -> None:
        self._snapshots.delete(project=self.project_id, snapshot=resource_id).result()

    def list_disks(self, region: str) -> list[dict]:
        out = []
        request = self._compute.AggregatedListDisksRequest(project=self.project_id)
        for scope, scoped in self._disks.aggregated_list(request=request):
            for disk in scoped.disks:
                disk_region = self._scope_region(scope)
                if region and disk_region and disk_region != region:
                    continue
                if region and not disk_region:
                    continue
                out.append({
                    "id": disk.name, "name": disk.name, "region": disk_region or region,
                    "users": list(disk.users), "size_gb": disk.size_gb,
                    "creation_timestamp": disk.creation_timestamp, "labels": dict(disk.labels or {}),
                })
        return out

    def _scope_region(self, scope: str) -> str | None:
        if scope.startswith("zones/"):
            return scope.split("/", 1)[1].rsplit("-", 1)[0]
        if scope.startswith("regions/"):
            return scope.split("/", 1)[1]
        return None

    def disk_exists(self, region: str, resource_id: str) -> bool | None:
        name = resource_id.rsplit("/", 1)[-1]
        try:
            request = self._compute.AggregatedListDisksRequest(project=self.project_id)
            for _scope, scoped in self._disks.aggregated_list(request=request):
                for disk in scoped.disks:
                    if disk.name == name:
                        return True
            return False
        except Exception:
            return None

    def list_images(self, region: str) -> list[dict]:
        out = []
        for image in self._images.list(project=self.project_id):
            out.append({"id": image.name, "source_snapshot": image.source_snapshot, "region": region})
        return out

    def list_load_balancers(self, region: str) -> list[dict]:
        out = []
        try:
            for rule in self._forwarding.list(project=self.project_id, region=region):
                target = getattr(rule, "target", "") or ""
                if "targetHttpProxies" not in target and "targetHttpsProxies" not in target:
                    continue
                out.append({
                    "id": rule.name, "name": rule.name, "region": region,
                    "creation_timestamp": rule.creation_timestamp,
                    "labels": dict(getattr(rule, "labels", {}) or {}),
                })
        except Exception:
            return out
        return out

    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None:
        try:
            client = self._monitoring.MetricServiceClient()
            end = now()
            start = end - timedelta(days=days)
            interval = self._monitoring.TimeInterval({
                "end_time": {"seconds": int(end.timestamp())},
                "start_time": {"seconds": int(start.timestamp())},
            })
            rid = resource_id.rsplit("/", 1)[-1]
            results = client.list_time_series(request={
                "name": f"projects/{self.project_id}",
                "filter": (
                    f'metric.type="{metric}" AND ('
                    f'resource.labels.instance_id="{rid}" OR '
                    f'resource.labels.endpoint_id="{rid}" OR '
                    f'resource.labels.forwarding_rule_name="{rid}" OR '
                    f'metric.labels.instance_name="{rid}" OR '
                    f'resource.labels.resource_id="{rid}")'
                ),
                "interval": interval,
                "view": self._monitoring.ListTimeSeriesRequest.TimeSeriesView.FULL,
            })
        except Exception:
            return None
        values = []
        for series in results:
            for point in series.points:
                values.append(float(point.value.double_value or point.value.int64_value or 0))
        return values

    def list_vertex_endpoints(self, region: str) -> list[dict]:
        try:
            from google.cloud import aiplatform
        except ImportError:
            return []
        out = []
        try:
            aiplatform.init(project=self.project_id, location=region)
            for ep in aiplatform.Endpoint.list():
                out.append({"id": ep.resource_name, "name": ep.display_name, "region": region,
                            "kind": "vertex-endpoint", "labels": dict(ep.labels or {})})
        except Exception:
            return []
        return out

    def list_gpu_instances(self, region: str) -> list[dict]:
        out = []
        try:
            request = self._compute.AggregatedListInstancesRequest(project=self.project_id)
            for zone, scoped in self._instances.aggregated_list(request=request):
                zone_region = self._scope_region(zone)
                if region and zone_region and zone_region != region:
                    continue
                for inst in scoped.instances:
                    gpus = list(getattr(inst, "guest_accelerators", []) or [])
                    if not gpus:
                        continue
                    out.append({
                        "id": inst.name, "name": inst.name, "region": zone_region or region, "kind": "gpu",
                        "metric_id": str(inst.id),  # gce_instance metrics key on the numeric instance id
                        "labels": dict(inst.labels or {}),
                        "idle_metric": "compute.googleapis.com/instance/gpu/utilization",
                    })
        except Exception:
            return out
        return out


class GcpProvider:
    name = "gcp"

    def __init__(self, client: GcpClient | None = None, project_id: str | None = None):
        self.client = client or live_gcp_client(project_id)

    def scan(self, regions: list[str], cfg: Config | None = None, prices: Prices = DEFAULT_PRICES) -> Plan:
        from ..scan import DEFAULT_CONFIG
        cfg = cfg or DEFAULT_CONFIG
        findings, notes = [], []
        for region in regions:
            for check in ALL_CHECKS:
                try:
                    findings.extend(check(self.client, region, cfg, prices))
                except Exception as e:
                    notes.append(f"{region}: {check.__name__} skipped ({type(e).__name__})")
        findings.sort(key=lambda f: (f.action is None, -(f.monthly_saving_usd or 0), f.check, f.resource_id))
        return Plan(account_id=self.client.project_id, regions=list(regions), findings=findings,
                    notes=notes, cloud="gcp")

    def apply(self, plan: Plan, approved_by: str, *, expected_digest: str | None = None,
              only: set[str] | None = None, preview: bool = False) -> ApplyReport:
        return apply_gcp_plan(self.client, plan, approved_by, expected_digest=expected_digest,
                              only=only, preview=preview)
