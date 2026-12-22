"""Verify the live Azure and GCP wrappers against the reported safety bugs.

These tests inject fake SDK objects, so they need no cloud credentials.
"""

from types import SimpleNamespace

import pytest

from finops.providers.azure import LiveAzureClient
from finops.providers.gcp import LiveGcpClient


class _List:
    def __init__(self, items=None, error=None):
        self.items = items or []
        self.error = error

    def list(self, **_):
        if self.error:
            raise self.error
        return list(self.items)

    def list_all(self):
        return self.list()


def test_live_azure_records_nat_gateway_and_snapshot_origin():
    ip = SimpleNamespace(id="/pip/nat", name="nat", location="eastus", ip_address="203.0.113.9",
                         ip_configuration=None, nat_gateway=SimpleNamespace(id="/nat/1"), tags={})
    copied = SimpleNamespace(
        id="/snap/copy", name="copy", location="eastus", time_created=None, disk_size_gb=8,
        provisioning_state="Succeeded", tags={},
        creation_data=SimpleNamespace(source_resource_id="/subscriptions/x/snapshots/old", source_uri=None),
    )
    imported = SimpleNamespace(
        id="/snap/import", name="import", location="eastus", time_created=None, disk_size_gb=8,
        provisioning_state="Succeeded", tags={},
        creation_data=SimpleNamespace(source_resource_id=None,
                                      source_uri="https://example.blob.core.windows.net/vhds/a.vhd"),
    )
    network = SimpleNamespace(public_ip_addresses=_List([ip]), load_balancers=_List())
    compute = SimpleNamespace(snapshots=_List([copied, imported]), disks=_List(), images=_List(),
                              virtual_machines=_List())
    client = LiveAzureClient("sub", network, compute, monitor=None)
    [mapped] = client.list_public_ips("eastus")
    assert mapped["nat_gateway"] == "/nat/1"
    snaps = {s["id"]: s for s in client.list_snapshots("eastus")}
    assert snaps["/snap/copy"]["source_disk_id"].endswith("/snapshots/old")
    assert snaps["/snap/import"]["source_uri"].endswith("a.vhd")


def test_live_azure_image_list_failure_is_not_swallowed():
    compute = SimpleNamespace(images=_List(error=RuntimeError("denied")), snapshots=_List(),
                              disks=_List(), virtual_machines=_List())
    client = LiveAzureClient("sub", SimpleNamespace(), compute, monitor=None)
    with pytest.raises(RuntimeError, match="denied"):
        client.list_images("eastus")


def test_live_azure_empty_metrics_are_an_empty_list():
    class Monitor:
        class metrics:
            @staticmethod
            def list(*_a, **_k):
                return SimpleNamespace(value=[])

    client = LiveAzureClient("sub", SimpleNamespace(), SimpleNamespace(), Monitor())
    assert client.metric_sum("/lb/1", "ByteCount", 14) == []


class _Scoped:
    def __init__(self, disks=None, instances=None):
        self.disks = disks or []
        self.instances = instances or []


def _gcp_client(**overrides):
    client = LiveGcpClient.__new__(LiveGcpClient)
    client.project_id = "proj"
    client._compute = SimpleNamespace(
        AggregatedListDisksRequest=lambda **k: k,
        AggregatedListInstancesRequest=lambda **k: k,
    )
    client._monitoring = SimpleNamespace()
    client._addresses = overrides.get("addresses", _List())
    client._snapshots = overrides.get("snapshots", _List())
    client._disks = overrides.get("disks", SimpleNamespace(aggregated_list=lambda **_: []))
    client._images = overrides.get("images", _List())
    client._forwarding = overrides.get("forwarding", _List())
    client._instances = overrides.get("instances", SimpleNamespace(aggregated_list=lambda **_: []))
    return client


def test_live_gcp_snapshots_and_disk_exists_are_project_wide():
    snaps = [
        SimpleNamespace(name="snap-local", source_disk="projects/p/zones/europe-west2-a/disks/disk-a",
                        creation_timestamp=None, disk_size_gb=8, status="READY", labels={}),
        SimpleNamespace(name="snap-other", source_disk="projects/p/zones/us-central1-a/disks/disk-b",
                        creation_timestamp=None, disk_size_gb=8, status="READY", labels={}),
    ]
    disks = SimpleNamespace(aggregated_list=lambda **_: [
        ("zones/europe-west2-a", _Scoped(disks=[SimpleNamespace(
            name="disk-a", users=["i"], size_gb=8, creation_timestamp=None, labels={})])),
        ("regions/us-central1", _Scoped(disks=[SimpleNamespace(
            name="disk-b", users=[], size_gb=8, creation_timestamp=None, labels={})])),
    ])
    client = _gcp_client(snapshots=_List(snaps), disks=disks)
    listed = client.list_snapshots("europe-west2")
    assert [s["id"] for s in listed] == ["snap-local"]
    assert client.disk_exists("europe-west2", "projects/p/zones/us-central1-a/disks/disk-b") is True
    regional = client.list_disks("europe-west2")
    assert [d["id"] for d in regional] == ["disk-a"]
    assert [d["id"] for d in client.list_disks("us-central1")] == ["disk-b"]


def test_live_gcp_records_address_type_and_filters_gpu_region():
    addresses = _List([
        SimpleNamespace(name="ext", address="203.0.113.1", status="RESERVED", users=[],
                        address_type="EXTERNAL", labels={}),
        SimpleNamespace(name="intl", address="10.0.0.8", status="RESERVED", users=[],
                        address_type="INTERNAL", labels={}),
    ])
    instances = SimpleNamespace(aggregated_list=lambda **_: [
        ("zones/europe-west2-a", _Scoped(instances=[SimpleNamespace(
            name="gpu-local", id=111, guest_accelerators=[{}], labels={})])),
        ("zones/us-central1-a", _Scoped(instances=[SimpleNamespace(
            name="gpu-other", id=222, guest_accelerators=[{}], labels={})])),
    ])
    client = _gcp_client(addresses=addresses, instances=instances)
    types = {a["name"]: a["address_type"] for a in client.list_addresses("europe-west2")}
    assert types == {"ext": "EXTERNAL", "intl": "INTERNAL"}
    gpus = client.list_gpu_instances("europe-west2")
    assert [g["id"] for g in gpus] == ["gpu-local"]
    assert gpus[0]["metric_id"] == "111"


def test_live_gcp_image_list_failure_is_not_swallowed():
    client = _gcp_client(images=_List(error=RuntimeError("denied")))
    with pytest.raises(RuntimeError, match="denied"):
        client.list_images("europe-west2")


def test_live_gcp_metrics_filter_on_resource_and_skip_non_https_rules():
    captured = {}

    class Monitor:
        class MetricServiceClient:
            def list_time_series(self, request):
                captured["filter"] = request["filter"]
                return []

        class TimeInterval:
            def __init__(self, *_a, **_k):
                pass

        class ListTimeSeriesRequest:
            class TimeSeriesView:
                FULL = "FULL"

    forwarding = _List([
        SimpleNamespace(name="https-fr", target=".../targetHttpsProxies/p", creation_timestamp=None, labels={}),
        SimpleNamespace(name="tcp-fr", target=".../targetPools/p", creation_timestamp=None, labels={}),
    ])
    client = _gcp_client(forwarding=forwarding)
    client._monitoring = Monitor()
    assert [lb["id"] for lb in client.list_load_balancers("europe-west2")] == ["https-fr"]
    assert client.metric_sum("111", "compute.googleapis.com/instance/gpu/utilization", 14) == []
    assert 'resource.labels.instance_id="111"' in captured["filter"]
