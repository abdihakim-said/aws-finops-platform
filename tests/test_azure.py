from datetime import datetime, timedelta, timezone

from finops.checks import Config
from finops.model import Plan
from finops.providers.azure import (
    AzureProvider,
    MemoryAzureClient,
    apply_azure_plan,
    idle_load_balancers,
    idle_ml_compute,
    orphaned_snapshots,
    unattached_disks,
    unattached_public_ips,
)

REGION = "eastus"
NOW = Config(snapshot_min_age_days=0, volume_min_age_days=0, min_resource_age_days=0)
OLD = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
YOUNG = datetime.now(timezone.utc).isoformat()


def _client():
    c = MemoryAzureClient("sub-1")
    c.public_ips["pip-free"] = {"id": "pip-free", "region": REGION, "ip_address": "203.0.113.8",
                                "ip_configuration": None, "tags": {}}
    c.public_ips["pip-used"] = {"id": "pip-used", "region": REGION, "ip_address": "203.0.113.9",
                                "ip_configuration": "/nic/1", "tags": {}}
    c.public_ips["pip-keep"] = {"id": "pip-keep", "region": REGION, "ip_address": "203.0.113.10",
                                "ip_configuration": None, "tags": {"finops:keep": "true"}}
    c.disks["disk-live"] = {"id": "disk-live", "region": REGION, "disk_state": "Attached",
                            "disk_size_gb": 64, "time_created": OLD, "tags": {}}
    c.snapshots["snap-orphan"] = {"id": "snap-orphan", "region": REGION, "time_created": OLD,
                                  "source_disk_id": "disk-gone", "disk_size_gb": 64,
                                  "provisioning_state": "Succeeded", "tags": {}}
    c.snapshots["snap-live"] = {"id": "snap-live", "region": REGION, "time_created": OLD,
                                "source_disk_id": "disk-live", "disk_size_gb": 64,
                                "provisioning_state": "Succeeded", "tags": {}}
    c.snapshots["snap-image"] = {"id": "snap-image", "region": REGION, "time_created": OLD,
                                 "source_disk_id": "disk-gone-2", "disk_size_gb": 32,
                                 "provisioning_state": "Succeeded", "tags": {}}
    c.images["img-1"] = {"id": "img-1", "region": REGION, "source_snapshot": "snap-image"}
    c.disks["disk-loose"] = {"id": "disk-loose", "region": REGION, "disk_state": "Unattached",
                             "disk_size_gb": 128, "time_created": OLD, "tags": {}}
    c.load_balancers["lb-quiet"] = {"id": "lb-quiet", "region": REGION, "created_at": OLD, "tags": {}}
    c.metrics[("lb-quiet", "ByteCount")] = [0.0]
    c.load_balancers["lb-unknown"] = {"id": "lb-unknown", "region": REGION, "created_at": OLD, "tags": {}}
    c.metrics[("lb-unknown", "ByteCount")] = None
    c.gpu_vms["vm-gpu"] = {"id": "vm-gpu", "region": REGION, "kind": "gpu-vm", "tags": {}}
    c.metrics[("vm-gpu", "GpuUtilization")] = [0.0]
    return c


def test_unattached_public_ip_and_keep_tag():
    found = unattached_public_ips(_client(), REGION, NOW, None)
    assert {f.resource_id for f in found} == {"pip-free"}
    assert found[0].action.type == "release_public_ip" and found[0].cloud == "azure"


def test_only_true_orphan_snapshots_are_flagged():
    found = orphaned_snapshots(_client(), REGION, NOW, None)
    assert {f.resource_id for f in found} == {"snap-orphan"}
    assert found[0].action.type == "delete_snapshot"


def test_young_azure_snapshot_is_left_alone():
    c = _client()
    c.snapshots["snap-orphan"]["time_created"] = YOUNG
    assert orphaned_snapshots(c, REGION, Config(snapshot_min_age_days=30), None) == []


def test_unattached_disk_and_idle_resources_are_report_only():
    c = _client()
    disks = unattached_disks(c, REGION, NOW, None)
    lbs = idle_load_balancers(c, REGION, NOW, None)
    ml = idle_ml_compute(c, REGION, NOW, None)
    assert {f.resource_id for f in disks} == {"disk-loose"} and disks[0].action is None
    assert {f.resource_id for f in lbs} == {"lb-quiet"}  # missing metrics != idle
    assert {f.resource_id for f in ml} == {"vm-gpu"} and ml[0].action is None


def test_azure_apply_rechecks_and_skips_changed_ip():
    c = _client()
    plan = AzureProvider(client=c).scan([REGION], NOW)
    assert plan.cloud == "azure" and plan.digest()
    c.public_ips["pip-free"]["ip_configuration"] = "/nic/now-attached"
    report = apply_azure_plan(c, plan, "Jane Doe", expected_digest=plan.digest())
    reasons = {o.action_id: o for o in report.outcomes}
    pip_action = next(a.id for a in plan.actions if a.type == "release_public_ip")
    snap_action = next(a.id for a in plan.actions if a.type == "delete_snapshot")
    assert reasons[pip_action].status == "skipped" and "associated" in reasons[pip_action].reason
    assert reasons[snap_action].status == "applied"
    assert "snap-orphan" not in c.snapshots
    assert "pip-free" in c.public_ips


def test_azure_apply_skips_when_disk_lookup_fails():
    c = _client()
    plan = AzureProvider(client=c).scan([REGION], NOW)
    c.disk_lookup_error.add("disk-gone")
    report = apply_azure_plan(c, plan, "Jane Doe")
    snap = next(o for o in report.outcomes if "snap-orphan" in o.action_id)
    assert snap.status == "skipped" and "could not confirm" in snap.reason


def test_azure_plan_round_trip():
    plan = AzureProvider(client=_client()).scan([REGION], NOW)
    again = Plan.from_json(plan.to_json())
    assert again.digest() == plan.digest() and again.cloud == "azure"


def test_nat_gateway_public_ip_is_not_unattached():
    c = _client()
    c.public_ips["pip-nat"] = {"id": "pip-nat", "region": REGION, "ip_address": "203.0.113.12",
                               "ip_configuration": None, "nat_gateway": "/nat/1", "tags": {}}
    assert "pip-nat" not in {f.resource_id for f in unattached_public_ips(c, REGION, NOW, None)}


def test_copied_and_imported_snapshots_are_not_orphans():
    c = _client()
    c.snapshots["snap-copy"] = {"id": "snap-copy", "region": REGION, "time_created": OLD,
                                "source_disk_id": "/subscriptions/x/snapshots/snap-orphan",
                                "disk_size_gb": 64, "provisioning_state": "Succeeded", "tags": {}}
    c.snapshots["snap-import"] = {"id": "snap-import", "region": REGION, "time_created": OLD,
                                  "source_uri": "https://example.blob.core.windows.net/vhds/disk.vhd",
                                  "disk_size_gb": 64, "provisioning_state": "Succeeded", "tags": {}}
    assert {f.resource_id for f in orphaned_snapshots(c, REGION, NOW, None)} == {"snap-orphan"}


def test_empty_metrics_are_unknown_and_do_not_abort_gpu_checks():
    c = _client()
    c.metrics[("lb-quiet", "ByteCount")] = []
    c.gpu_vms["vm-empty"] = {"id": "vm-empty", "region": REGION, "kind": "gpu-vm", "tags": {}}
    c.metrics[("vm-empty", "GpuUtilization")] = []
    assert idle_load_balancers(c, REGION, NOW, None) == []
    assert {f.resource_id for f in idle_ml_compute(c, REGION, NOW, None)} == {"vm-gpu"}


def test_ml_listing_failure_does_not_hide_gpu_findings():
    c = _client()

    def boom(_region):
        raise RuntimeError("ml api down")

    c.list_ml_computes = boom
    assert {f.resource_id for f in idle_ml_compute(c, REGION, NOW, None)} == {"vm-gpu"}


def test_azure_apply_skips_when_image_lookup_fails():
    c = _client()
    plan = AzureProvider(client=c).scan([REGION], NOW)
    c.image_lookup_error = True
    report = apply_azure_plan(c, plan, "Jane Doe")
    snap = next(o for o in report.outcomes if "snap-orphan" in o.action_id)
    assert snap.status == "skipped" and "could not re-check" in snap.reason
    assert "snap-orphan" in c.snapshots
