from datetime import datetime, timedelta, timezone

from finops.checks import Config
from finops.model import Plan
from finops.providers.gcp import (
    GcpProvider,
    MemoryGcpClient,
    apply_gcp_plan,
    idle_ai_compute,
    idle_load_balancers,
    orphaned_snapshots,
    unattached_disks,
    unused_static_ips,
)

REGION = "europe-west2"
NOW = Config(snapshot_min_age_days=0, volume_min_age_days=0, min_resource_age_days=0)
OLD = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
YOUNG = datetime.now(timezone.utc).isoformat()


def _client():
    c = MemoryGcpClient("proj-1")
    c.addresses["ip-free"] = {"id": "ip-free", "name": "ip-free", "region": REGION, "address": "203.0.113.30",
                              "status": "RESERVED", "users": [], "labels": {}}
    c.addresses["ip-used"] = {"id": "ip-used", "name": "ip-used", "region": REGION, "address": "203.0.113.31",
                              "status": "IN_USE", "users": ["instances/a"], "labels": {}}
    c.addresses["ip-keep"] = {"id": "ip-keep", "name": "ip-keep", "region": REGION, "address": "203.0.113.32",
                              "status": "RESERVED", "users": [], "labels": {"finops-keep": "true"}}
    c.disks["disk-live"] = {"id": "disk-live", "name": "disk-live", "region": REGION, "users": ["instances/a"],
                            "size_gb": 40, "creation_timestamp": OLD, "labels": {}}
    c.snapshots["snap-orphan"] = {"id": "snap-orphan", "name": "snap-orphan", "region": REGION,
                                  "creation_timestamp": OLD, "source_disk": "disk-gone",
                                  "disk_size_gb": 40, "status": "READY", "labels": {}}
    c.snapshots["snap-live"] = {"id": "snap-live", "name": "snap-live", "region": REGION,
                                "creation_timestamp": OLD, "source_disk": "disk-live",
                                "disk_size_gb": 40, "status": "READY", "labels": {}}
    c.snapshots["snap-image"] = {"id": "snap-image", "name": "snap-image", "region": REGION,
                                 "creation_timestamp": OLD, "source_disk": "disk-gone-2",
                                 "disk_size_gb": 20, "status": "READY", "labels": {}}
    c.images["img-1"] = {"id": "img-1", "source_snapshot": "snap-image"}
    c.disks["disk-loose"] = {"id": "disk-loose", "name": "disk-loose", "region": REGION, "users": [],
                             "size_gb": 80, "creation_timestamp": OLD, "labels": {}}
    c.load_balancers["fr-quiet"] = {"id": "fr-quiet", "region": REGION, "creation_timestamp": OLD, "labels": {}}
    c.metrics[("fr-quiet", "loadbalancing.googleapis.com/https/request_count")] = [0.0]
    c.vertex_endpoints["ep-idle"] = {"id": "ep-idle", "region": REGION, "kind": "vertex-endpoint", "labels": {}}
    c.metrics[("ep-idle", "aiplatform.googleapis.com/prediction/online/request_count")] = [0.0]
    return c


def test_unused_static_ip_and_keep_label():
    found = unused_static_ips(_client(), REGION, NOW, None)
    assert {f.resource_id for f in found} == {"ip-free"}
    assert found[0].action.cloud == "gcp"


def test_only_true_orphan_gcp_snapshots_are_flagged():
    found = orphaned_snapshots(_client(), REGION, NOW, None)
    assert {f.resource_id for f in found} == {"snap-orphan"}


def test_young_gcp_snapshot_is_left_alone():
    c = _client()
    c.snapshots["snap-orphan"]["creation_timestamp"] = YOUNG
    assert orphaned_snapshots(c, REGION, Config(snapshot_min_age_days=30), None) == []


def test_gcp_report_only_checks():
    c = _client()
    disks = unattached_disks(c, REGION, NOW, None)
    lbs = idle_load_balancers(c, REGION, NOW, None)
    ai = idle_ai_compute(c, REGION, NOW, None)
    assert {f.resource_id for f in disks} == {"disk-loose"} and disks[0].action is None
    assert {f.resource_id for f in lbs} == {"fr-quiet"}
    assert {f.resource_id for f in ai} == {"ep-idle"}


def test_gcp_apply_rechecks_and_skips_ip_now_in_use():
    c = _client()
    plan = GcpProvider(client=c).scan([REGION], NOW)
    assert plan.cloud == "gcp"
    c.addresses["ip-free"]["status"] = "IN_USE"
    c.addresses["ip-free"]["users"] = ["instances/b"]
    report = apply_gcp_plan(c, plan, "Jane Doe", expected_digest=plan.digest())
    ip_action = next(a.id for a in plan.actions if a.type == "release_address")
    snap_action = next(a.id for a in plan.actions if a.type == "delete_snapshot")
    by_id = {o.action_id: o for o in report.outcomes}
    assert by_id[ip_action].status == "skipped" and "in use" in by_id[ip_action].reason
    assert by_id[snap_action].status == "applied"
    assert "snap-orphan" not in c.snapshots
    assert "ip-free" in c.addresses


def test_gcp_apply_skips_kept_snapshot():
    c = _client()
    plan = GcpProvider(client=c).scan([REGION], NOW)
    c.snapshots["snap-orphan"]["labels"] = {"finops-keep": "true"}
    report = apply_gcp_plan(c, plan, "Jane Doe")
    snap = next(o for o in report.outcomes if "snap-orphan" in o.action_id)
    assert snap.status == "skipped" and "finops-keep" in snap.reason


def test_gcp_plan_round_trip():
    plan = GcpProvider(client=_client()).scan([REGION], NOW)
    again = Plan.from_json(plan.to_json())
    assert again.digest() == plan.digest() and again.cloud == "gcp"


def test_internal_static_ip_is_not_released():
    c = _client()
    c.addresses["ip-internal"] = {"id": "ip-internal", "name": "ip-internal", "region": REGION,
                                  "address": "10.0.0.8", "status": "RESERVED", "users": [],
                                  "address_type": "INTERNAL", "labels": {}}
    assert {f.resource_id for f in unused_static_ips(c, REGION, NOW, None)} == {"ip-free"}


def test_snapshot_with_disk_in_another_region_is_not_orphaned():
    c = _client()
    c.disks["disk-other"] = {"id": "disk-other", "name": "disk-other", "region": "us-central1",
                             "users": ["instances/b"], "size_gb": 40, "creation_timestamp": OLD, "labels": {}}
    c.snapshots["snap-other"] = {"id": "snap-other", "name": "snap-other", "region": REGION,
                                 "creation_timestamp": OLD, "source_disk": "disk-other",
                                 "disk_size_gb": 40, "status": "READY", "labels": {}}
    assert "snap-other" not in {f.resource_id for f in orphaned_snapshots(c, REGION, NOW, None)}


def test_gpu_idle_check_queries_numeric_instance_id():
    c = _client()
    c.gpu_instances["gpu-idle"] = {"id": "gpu-idle", "name": "gpu-idle", "region": REGION, "kind": "gpu",
                                   "metric_id": "5106847938295940291", "labels": {}}
    queried = []
    original = c.metric_sum

    def capture(resource_id, metric, days):
        queried.append(resource_id)
        if resource_id == "5106847938295940291":
            return [0.0]
        return original(resource_id, metric, days)

    c.metric_sum = capture
    found = idle_ai_compute(c, REGION, NOW, None)
    assert "5106847938295940291" in queried
    assert "gpu-idle" in {f.resource_id for f in found}


def test_empty_gcp_metrics_are_unknown():
    c = _client()
    c.metrics[("fr-quiet", "loadbalancing.googleapis.com/https/request_count")] = []
    c.metrics[("ep-idle", "aiplatform.googleapis.com/prediction/online/request_count")] = []
    c.gpu_instances["gpu-1"] = {"id": "gpu-1", "region": REGION, "kind": "gpu", "labels": {}}
    c.metrics[("gpu-1", "compute.googleapis.com/instance/gpu/utilization")] = []
    assert idle_load_balancers(c, REGION, NOW, None) == []
    assert idle_ai_compute(c, REGION, NOW, None) == []
