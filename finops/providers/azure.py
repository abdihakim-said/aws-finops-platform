"""Azure waste checks and apply, with an optional SDK and a mockable client.

Live scans need `pip install 'aws-finops[azure]'`. Tests and the offline demo
inject a client that implements AzureClient, so no Azure credentials are required.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

from ..apply import ApplyReport, Outcome, PlanRejected
from ..checks import Config
from ..model import Action, Finding, Plan, is_kept_azure, now
from ..prices import DEFAULT_PRICES, Prices
from .base import MissingSDK

AZURE_INSTALL_HINT = "Azure SDK not installed. pip install 'aws-finops[azure]'"


class AzureClient(Protocol):
    subscription_id: str

    def list_public_ips(self, region: str) -> list[dict]: ...
    def get_public_ip(self, region: str, resource_id: str) -> dict | None: ...
    def delete_public_ip(self, region: str, resource_id: str) -> None: ...
    def list_snapshots(self, region: str) -> list[dict]: ...
    def get_snapshot(self, region: str, resource_id: str) -> dict | None: ...
    def delete_snapshot(self, region: str, resource_id: str) -> None: ...
    def list_disks(self, region: str) -> list[dict]: ...
    def disk_exists(self, region: str, resource_id: str) -> bool | None: ...
    def list_images(self, region: str) -> list[dict]: ...
    def list_load_balancers(self, region: str) -> list[dict]: ...
    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None: ...
    def list_ml_computes(self, region: str) -> list[dict]: ...
    def list_gpu_vms(self, region: str) -> list[dict]: ...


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
        for disk in image.get("snapshots") or image.get("data_disks") or []:
            if disk == snapshot_id or (isinstance(disk, dict) and disk.get("snapshot_id") == snapshot_id):
                return True
        source = image.get("source_snapshot") or image.get("os_snapshot")
        if source == snapshot_id:
            return True
    return False


def _public_ip_in_use(ip: dict) -> bool:
    return bool(ip.get("ip_configuration") or ip.get("nat_gateway"))


def unattached_public_ips(client: AzureClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    findings = []
    for ip in client.list_public_ips(region):
        if _public_ip_in_use(ip) or is_kept_azure(ip):
            continue
        findings.append(Finding(
            check="unattached_public_ip", region=region, resource_id=ip["id"], cloud="azure",
            summary=f"Public IP {ip.get('ip_address') or ip.get('name')} is not associated with anything",
            action=Action("release_public_ip", region, ip["id"], cloud="azure"),
        ))
    return findings


def _azure_disk_source(snap: dict) -> str | None:
    """Return the source disk id, or None when the snapshot is a copy, import, or unknown origin."""
    source = snap.get("source_disk_id") or snap.get("source_resource_id")
    if snap.get("source_uri") and not source:
        return None
    if not source:
        return None
    lowered = str(source).lower()
    if "/snapshots/" in lowered:
        return None
    if "/" in str(source) and "/disks/" not in lowered:
        return None
    return source


def orphaned_snapshots(client: AzureClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.snapshot_min_age_days)
    images = client.list_images(region)
    findings = []
    for snap in client.list_snapshots(region):
        created = _parse_time(snap.get("time_created") or snap.get("created_at"))
        source = _azure_disk_source(snap)
        if (snap.get("provisioning_state", "Succeeded") not in ("Succeeded", "succeeded")
                or is_kept_azure(snap)
                or (created and created > cutoff)
                or source is None
                or _snapshot_backs_image(snap["id"], images)):
            continue
        exists = client.disk_exists(region, source)
        if exists is None or exists:
            continue  # could not confirm the source disk is gone, or it still exists
        findings.append(Finding(
            check="orphaned_snapshot", region=region, resource_id=snap["id"], cloud="azure",
            summary=(f"Source disk {source} no longer exists; snapshot does not back an image; "
                     "saving omitted because incremental billed size is not exposed"),
            action=Action("delete_snapshot", region, snap["id"], cloud="azure"),
            detail={"disk_size_gb": snap.get("disk_size_gb")},
        ))
    return findings


def unattached_disks(client: AzureClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.volume_min_age_days)
    findings = []
    for disk in client.list_disks(region):
        created = _parse_time(disk.get("time_created") or disk.get("created_at"))
        state = (disk.get("disk_state") or disk.get("state") or "").lower()
        if is_kept_azure(disk) or state not in ("unattached", "available") or (created and created > cutoff):
            continue
        findings.append(Finding(
            check="unattached_disk", region=region, resource_id=disk["id"], cloud="azure",
            summary=(f"{disk.get('disk_size_gb', '?')} GiB managed disk is not attached. "
                     "Snapshot it, then delete it"),
        ))
    return findings


def idle_load_balancers(client: AzureClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    cutoff = now() - timedelta(days=cfg.min_age)
    findings = []
    for lb in client.list_load_balancers(region):
        created = _parse_time(lb.get("created_at") or lb.get("time_created"))
        if is_kept_azure(lb) or (created and created > cutoff):
            continue
        values = client.metric_sum(lb["id"], "ByteCount", cfg.idle_window_days)
        if not values:
            continue  # missing metrics are unknown, not idle
        if sum(values) == 0:
            findings.append(Finding(
                check="idle_load_balancer", region=region, resource_id=lb["id"], cloud="azure",
                summary=f"Azure load balancer with no traffic in {cfg.idle_window_days} days",
            ))
    return findings


def idle_ml_compute(client: AzureClient, region: str, cfg: Config, prices: Prices) -> list[Finding]:
    findings = []
    nodes = []
    try:
        nodes.extend(client.list_ml_computes(region))
    except Exception:
        pass  # GPU VMs can still be reported if Azure ML listing fails
    nodes.extend(client.list_gpu_vms(region))
    for node in nodes:
        if is_kept_azure(node):
            continue
        values = client.metric_sum(node["id"], node.get("idle_metric") or "GpuUtilization", cfg.idle_window_days)
        if not values:
            continue
        if max(values) == 0:
            kind = node.get("kind") or "gpu"
            findings.append(Finding(
                check="idle_ml_compute", region=region, resource_id=node["id"], cloud="azure",
                summary=(f"Idle {kind} compute with zero utilisation in {cfg.idle_window_days} days. "
                         "Confirm with the owner before stopping or deleting it"),
            ))
    return findings


ACTIONABLE_CHECKS = (unattached_public_ips, orphaned_snapshots)
REPORT_CHECKS = (unattached_disks, idle_load_balancers, idle_ml_compute)
ALL_CHECKS = ACTIONABLE_CHECKS + REPORT_CHECKS


def _check_public_ip(client: AzureClient, action: Action) -> str | None:
    ip = client.get_public_ip(action.region, action.resource_id)
    if ip is None:
        return "public IP not found"
    if _public_ip_in_use(ip):
        return "public IP is now associated"
    if is_kept_azure(ip):
        return "public IP is tagged finops:keep"
    return None


def _check_snapshot(client: AzureClient, action: Action) -> str | None:
    snap = client.get_snapshot(action.region, action.resource_id)
    if snap is None:
        return "snapshot not found"
    if is_kept_azure(snap):
        return "snapshot is tagged finops:keep"
    if _snapshot_backs_image(action.resource_id, client.list_images(action.region)):
        return "snapshot now backs an image"
    source = _azure_disk_source(snap)
    if source is None:
        return "snapshot is a copy, import, or has no confirmed source disk"
    exists = client.disk_exists(action.region, source)
    if exists is None:
        return "could not confirm the source disk is gone"
    if exists:
        return f"source disk {source} exists again"
    return None


HANDLERS = {
    "release_public_ip": (_check_public_ip, lambda c, a: c.delete_public_ip(a.region, a.resource_id)),
    "delete_snapshot": (_check_snapshot, lambda c, a: c.delete_snapshot(a.region, a.resource_id)),
}


def apply_azure_plan(client: AzureClient, plan: Plan, approved_by: str, *,
                     expected_digest: str | None = None, only: set[str] | None = None,
                     preview: bool = False) -> ApplyReport:
    if not approved_by.strip():
        raise PlanRejected("an approver name is required")
    if plan.expired():
        raise PlanRejected(f"plan {plan.plan_id} expired at {plan.expires_at}; run a new scan")
    digest = plan.digest()
    if expected_digest is not None and expected_digest != digest:
        raise PlanRejected("plan digest does not match what was approved")
    if plan.account_id != client.subscription_id:
        raise PlanRejected(
            f"plan is for subscription {plan.account_id}, credentials are for {client.subscription_id}"
        )

    report = ApplyReport(plan.plan_id, digest, approved_by, now().isoformat(), preview)
    unknown = (only or set()) - {a.id for a in plan.actions}
    if unknown:
        raise PlanRejected(f"not in the plan: {sorted(unknown)}")
    for action in plan.actions:
        if only is not None and action.id not in only:
            continue
        if action.type not in HANDLERS:
            report.outcomes.append(Outcome(action.id, "skipped", f"unsupported Azure action {action.type}"))
            continue
        check, execute = HANDLERS[action.type]
        try:
            reason = check(client, action)
        except Exception as e:  # a failed re-check is never treated as safe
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


class MemoryAzureClient:
    """In-memory Azure account used by tests and the offline demo."""

    def __init__(self, subscription_id: str = "00000000-0000-0000-0000-000000000000"):
        self.subscription_id = subscription_id
        self.public_ips: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}
        self.disks: dict[str, dict] = {}
        self.images: dict[str, dict] = {}
        self.load_balancers: dict[str, dict] = {}
        self.ml_computes: dict[str, dict] = {}
        self.gpu_vms: dict[str, dict] = {}
        self.metrics: dict[tuple[str, str], list[float] | None] = {}
        self.disk_lookup_error: set[str] = set()
        self.image_lookup_error = False

    def list_public_ips(self, region: str) -> list[dict]:
        return [ip for ip in self.public_ips.values() if ip.get("region", region) == region]

    def get_public_ip(self, region: str, resource_id: str) -> dict | None:
        return self.public_ips.get(resource_id)

    def delete_public_ip(self, region: str, resource_id: str) -> None:
        self.public_ips.pop(resource_id, None)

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
        return resource_id in self.disks

    def list_images(self, region: str) -> list[dict]:
        if self.image_lookup_error:
            raise RuntimeError("could not list images")
        return [i for i in self.images.values() if i.get("region", region) == region]

    def list_load_balancers(self, region: str) -> list[dict]:
        return [lb for lb in self.load_balancers.values() if lb.get("region", region) == region]

    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None:
        return self.metrics.get((resource_id, metric), [])

    def list_ml_computes(self, region: str) -> list[dict]:
        return [n for n in self.ml_computes.values() if n.get("region", region) == region]

    def list_gpu_vms(self, region: str) -> list[dict]:
        return [n for n in self.gpu_vms.values() if n.get("region", region) == region]


def live_azure_client(subscription_id: str | None = None) -> AzureClient:
    try:
        from azure.identity import DefaultAzureCredential
        from azure.mgmt.compute import ComputeManagementClient
        from azure.mgmt.monitor import MonitorManagementClient
        from azure.mgmt.network import NetworkManagementClient
    except ImportError as e:
        raise MissingSDK(AZURE_INSTALL_HINT) from e
    import os
    sub = subscription_id or os.environ.get("AZURE_SUBSCRIPTION_ID")
    if not sub:
        raise MissingSDK("Set AZURE_SUBSCRIPTION_ID to scan a live Azure subscription")
    cred = DefaultAzureCredential()
    return LiveAzureClient(sub, NetworkManagementClient(cred, sub), ComputeManagementClient(cred, sub),
                           MonitorManagementClient(cred, sub))


class LiveAzureClient:
    """Thin wrapper over the optional Azure SDK. Methods match MemoryAzureClient."""

    def __init__(self, subscription_id, network, compute, monitor):
        self.subscription_id = subscription_id
        self._network = network
        self._compute = compute
        self._monitor = monitor

    def _region_of(self, location: str | None, region: str) -> bool:
        return not location or location.replace(" ", "").lower() == region.replace(" ", "").lower()

    def list_public_ips(self, region: str) -> list[dict]:
        out = []
        for ip in self._network.public_ip_addresses.list_all():
            if not self._region_of(getattr(ip, "location", None), region):
                continue
            out.append({
                "id": ip.id, "name": ip.name, "region": region,
                "ip_address": getattr(ip, "ip_address", None),
                "ip_configuration": getattr(getattr(ip, "ip_configuration", None), "id", None),
                "nat_gateway": getattr(getattr(ip, "nat_gateway", None), "id", None),
                "tags": dict(ip.tags or {}),
            })
        return out

    def get_public_ip(self, region: str, resource_id: str) -> dict | None:
        for ip in self.list_public_ips(region):
            if ip["id"] == resource_id or ip["name"] == resource_id:
                return ip
        return None

    def delete_public_ip(self, region: str, resource_id: str) -> None:
        ip = self.get_public_ip(region, resource_id)
        if not ip:
            raise RuntimeError("public IP not found")
        group = ip["id"].split("/")[4]
        self._network.public_ip_addresses.begin_delete(group, ip["name"]).result()

    def list_snapshots(self, region: str) -> list[dict]:
        out = []
        for snap in self._compute.snapshots.list():
            if not self._region_of(getattr(snap, "location", None), region):
                continue
            created = getattr(snap, "time_created", None)
            source = None
            source_uri = None
            creation = getattr(snap, "creation_data", None)
            if creation is not None:
                source = getattr(creation, "source_resource_id", None)
                source_uri = getattr(creation, "source_uri", None)
            out.append({
                "id": snap.id, "name": snap.name, "region": region,
                "time_created": created, "source_disk_id": source, "source_uri": source_uri,
                "disk_size_gb": getattr(snap, "disk_size_gb", None),
                "provisioning_state": getattr(snap, "provisioning_state", "Succeeded"),
                "tags": dict(snap.tags or {}),
            })
        return out

    def get_snapshot(self, region: str, resource_id: str) -> dict | None:
        for snap in self.list_snapshots(region):
            if snap["id"] == resource_id or snap["name"] == resource_id:
                return snap
        return None

    def delete_snapshot(self, region: str, resource_id: str) -> None:
        snap = self.get_snapshot(region, resource_id)
        if not snap:
            raise RuntimeError("snapshot not found")
        group = snap["id"].split("/")[4]
        self._compute.snapshots.begin_delete(group, snap["name"]).result()

    def list_disks(self, region: str) -> list[dict]:
        out = []
        for disk in self._compute.disks.list():
            if not self._region_of(getattr(disk, "location", None), region):
                continue
            out.append({
                "id": disk.id, "name": disk.name, "region": region,
                "disk_state": getattr(disk, "disk_state", None),
                "disk_size_gb": getattr(disk, "disk_size_gb", None),
                "time_created": getattr(disk, "time_created", None),
                "tags": dict(disk.tags or {}),
            })
        return out

    def disk_exists(self, region: str, resource_id: str) -> bool | None:
        try:
            for disk in self._compute.disks.list():
                if disk.id == resource_id or disk.name == resource_id:
                    return True
            return False
        except Exception:
            return None

    def list_images(self, region: str) -> list[dict]:
        out = []
        images = self._compute.images.list()
        for image in images:
            snaps = []
            storage = getattr(image, "storage_profile", None)
            os_disk = getattr(storage, "os_disk", None) if storage else None
            snap = getattr(getattr(os_disk, "snapshot", None), "id", None) if os_disk else None
            if snap:
                snaps.append(snap)
            for data in getattr(storage, "data_disks", None) or []:
                sid = getattr(getattr(data, "snapshot", None), "id", None)
                if sid:
                    snaps.append(sid)
            out.append({"id": image.id, "region": region, "snapshots": snaps, "source_snapshot": snap})
        return out

    def list_load_balancers(self, region: str) -> list[dict]:
        out = []
        for lb in self._network.load_balancers.list_all():
            if not self._region_of(getattr(lb, "location", None), region):
                continue
            out.append({"id": lb.id, "name": lb.name, "region": region, "tags": dict(lb.tags or {})})
        return out

    def metric_sum(self, resource_id: str, metric: str, days: int) -> list[float] | None:
        end = now()
        start = end - timedelta(days=days)
        try:
            data = self._monitor.metrics.list(
                resource_id, timespan=f"{start.isoformat()}/{end.isoformat()}",
                interval="P1D", metricnames=metric, aggregation="Total",
            )
        except Exception:
            return None
        values = []
        for metric_obj in getattr(data, "value", []) or []:
            for series in getattr(metric_obj, "timeseries", []) or []:
                for point in getattr(series, "data", []) or []:
                    total = getattr(point, "total", None)
                    if total is not None:
                        values.append(float(total))
        return values

    def list_ml_computes(self, region: str) -> list[dict]:
        try:
            from azure.identity import DefaultAzureCredential
            from azure.mgmt.machinelearningservices import AzureMachineLearningWorkspaces
        except ImportError:
            return []
        try:
            client = AzureMachineLearningWorkspaces(DefaultAzureCredential(), self.subscription_id)
            out = []
            for workspace in client.workspaces.list_by_subscription():
                if not self._region_of(getattr(workspace, "location", None), region):
                    continue
                group = workspace.id.split("/")[4]
                for compute in client.machine_learning_compute.list_by_workspace(group, workspace.name):
                    out.append({
                        "id": compute.id, "name": compute.name, "region": region, "kind": "azure-ml",
                        "tags": {}, "idle_metric": "CpuUtilizationPercentage",
                    })
            return out
        except Exception:
            return []

    def list_gpu_vms(self, region: str) -> list[dict]:
        out = []
        try:
            vms = self._compute.virtual_machines.list_all()
        except Exception:
            return out
        for vm in vms:
            if not self._region_of(getattr(vm, "location", None), region):
                continue
            size = getattr(getattr(vm, "hardware_profile", None), "vm_size", "") or ""
            if "NC" not in size.upper() and "ND" not in size.upper() and "NV" not in size.upper():
                continue
            out.append({"id": vm.id, "name": vm.name, "region": region, "kind": "gpu-vm",
                        "tags": dict(vm.tags or {}), "idle_metric": "Percentage CPU"})
        return out


class AzureProvider:
    name = "azure"

    def __init__(self, client: AzureClient | None = None, subscription_id: str | None = None):
        self.client = client or live_azure_client(subscription_id)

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
        return Plan(account_id=self.client.subscription_id, regions=list(regions), findings=findings,
                    notes=notes, cloud="azure")

    def apply(self, plan: Plan, approved_by: str, *, expected_digest: str | None = None,
              only: set[str] | None = None, preview: bool = False) -> ApplyReport:
        return apply_azure_plan(self.client, plan, approved_by, expected_digest=expected_digest,
                                only=only, preview=preview)
