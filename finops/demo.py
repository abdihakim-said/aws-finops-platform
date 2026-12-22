"""One-command offline demo for AWS, Azure and Google Cloud.

No cloud credentials and no API keys. AWS uses moto. Azure and GCP use the
in-memory clients in the provider modules.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from .ai import explain_plan
from .apply import apply_plan
from .checks import (
    Config,
    gp2_volumes,
    idle_load_balancers,
    orphaned_snapshots,
    unattached_eips,
    unattached_volumes,
)
from .model import Plan
from .providers.azure import MemoryAzureClient, apply_azure_plan
from .providers.gcp import MemoryGcpClient, apply_gcp_plan
from .scan import render, scan

DEMO_CFG = Config(snapshot_min_age_days=0, volume_min_age_days=0, min_resource_age_days=0)
AWS_CHECKS = (gp2_volumes, orphaned_snapshots, unattached_eips, unattached_volumes, idle_load_balancers)
OLD = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()


def _banner(title: str) -> None:
    print("\n" + "=" * 100)
    print(title)
    print("=" * 100)


def _aws_world():
    import boto3
    from moto import mock_aws

    for key, value in {"AWS_ACCESS_KEY_ID": "demo", "AWS_SECRET_ACCESS_KEY": "demo",
                       "AWS_DEFAULT_REGION": "us-east-1", "MOTO_EC2_LOAD_DEFAULT_AMIS": "false"}.items():
        os.environ[key] = value

    ctx = mock_aws()
    ctx.start()
    session = boto3.Session(region_name="us-east-1")
    ec2 = session.client("ec2")
    image = ec2.register_image(Name="demo-image", RootDeviceName="/dev/sda1",
                               BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 8}}])
    server = ec2.run_instances(ImageId=image["ImageId"], MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    big_db_disk = ec2.create_volume(Size=2000, AvailabilityZone="us-east-1a", VolumeType="gp2")["VolumeId"]
    ec2.attach_volume(VolumeId=big_db_disk, InstanceId=server, Device="/dev/sdf")
    ec2.create_volume(Size=100, AvailabilityZone="us-east-1a", VolumeType="gp2")
    old = ec2.create_volume(Size=500, AvailabilityZone="us-east-1a", VolumeType="gp3")["VolumeId"]
    ec2.create_snapshot(VolumeId=old)
    ec2.delete_volume(VolumeId=old)
    stray_ip = ec2.allocate_address(Domain="vpc")["AllocationId"]
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnets = [ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.0.{i}.0/24", AvailabilityZone=f"us-east-1{z}")
               ["Subnet"]["SubnetId"] for i, z in enumerate("ab")]
    session.client("elbv2").create_load_balancer(Name="forgotten-alb", Subnets=subnets, Type="application")
    return ctx, session, ec2, server, big_db_disk, stray_ip


def run_aws_demo() -> Plan:
    _banner("AWS: SCAN (read-only, mocked account)")
    ctx, session, ec2, server, big_db_disk, stray_ip = _aws_world()
    try:
        plan = scan(session, ["us-east-1"], DEMO_CFG, checks=AWS_CHECKS)
        print(render(plan))
        _banner("AWS: PREVIEW")
        for outcome in apply_plan(session, plan, "Jane Doe", preview=True).outcomes:
            print(f"  {outcome.status:<12} {outcome.action_id}")
        _banner("AWS: THE WORLD CHANGES: someone attaches the IP and tags the big disk finops:keep")
        ec2.associate_address(AllocationId=stray_ip, InstanceId=server)
        ec2.create_tags(Resources=[big_db_disk], Tags=[{"Key": "finops:keep", "Value": "true"}])
        _banner("AWS: APPLY as 'Jane Doe'")
        report = apply_plan(session, plan, "Jane Doe", expected_digest=plan.digest())
        for outcome in report.outcomes:
            print(f"  {outcome.status:<12} {outcome.action_id:<55} {outcome.reason}")
        print(f"\n  applied {report.count('applied')}, skipped {report.count('skipped')}, "
              f"failed {report.count('failed')} (approved by {report.approved_by}, "
              f"plan digest {report.plan_digest})")
        return plan
    finally:
        ctx.stop()


def _azure_client() -> tuple[MemoryAzureClient, str, str]:
    client = MemoryAzureClient("azure-demo-sub")
    region = "eastus"
    client.disks["disk-live"] = {"id": "disk-live", "region": region, "disk_state": "Attached",
                                 "disk_size_gb": 128, "time_created": OLD, "tags": {}}
    client.disks["disk-orphan-src"] = {"id": "disk-orphan-src", "region": region, "disk_state": "Attached",
                                       "disk_size_gb": 64, "time_created": OLD, "tags": {}}
    client.snapshots["snap-orphan"] = {
        "id": "snap-orphan", "region": region, "time_created": OLD, "source_disk_id": "disk-gone",
        "disk_size_gb": 64, "provisioning_state": "Succeeded", "tags": {},
    }
    client.snapshots["snap-keep"] = {
        "id": "snap-keep", "region": region, "time_created": OLD, "source_disk_id": "disk-also-gone",
        "disk_size_gb": 32, "provisioning_state": "Succeeded", "tags": {"finops:keep": "true"},
    }
    client.public_ips["pip-stray"] = {
        "id": "pip-stray", "name": "pip-stray", "region": region, "ip_address": "203.0.113.10",
        "ip_configuration": None, "tags": {},
    }
    client.public_ips["pip-used"] = {
        "id": "pip-used", "name": "pip-used", "region": region, "ip_address": "203.0.113.11",
        "ip_configuration": "/nic/ipconfig", "tags": {},
    }
    client.disks["disk-loose"] = {
        "id": "disk-loose", "region": region, "disk_state": "Unattached",
        "disk_size_gb": 256, "time_created": OLD, "tags": {},
    }
    client.load_balancers["lb-quiet"] = {"id": "lb-quiet", "region": region, "created_at": OLD, "tags": {}}
    client.metrics[("lb-quiet", "ByteCount")] = [0.0, 0.0]
    client.gpu_vms["vm-gpu-idle"] = {"id": "vm-gpu-idle", "region": region, "kind": "gpu-vm", "tags": {}}
    client.metrics[("vm-gpu-idle", "GpuUtilization")] = [0.0, 0.0]
    return client, "pip-stray", "snap-orphan"


def run_azure_demo() -> Plan:
    from .providers.azure import AzureProvider

    _banner("AZURE: SCAN (read-only, in-memory subscription)")
    client, pip_id, snap_id = _azure_client()
    provider = AzureProvider(client=client)
    plan = provider.scan(["eastus"], DEMO_CFG)
    print(render(plan))
    _banner("AZURE: PREVIEW")
    for outcome in apply_azure_plan(client, plan, "Jane Doe", preview=True).outcomes:
        print(f"  {outcome.status:<12} {outcome.action_id}")
    _banner("AZURE: THE WORLD CHANGES: someone attaches the public IP")
    client.public_ips[pip_id]["ip_configuration"] = "/nic/ipconfig1"
    _banner("AZURE: APPLY as 'Jane Doe'")
    report = apply_azure_plan(client, plan, "Jane Doe", expected_digest=plan.digest())
    for outcome in report.outcomes:
        print(f"  {outcome.status:<12} {outcome.action_id:<55} {outcome.reason}")
    print(f"\n  applied {report.count('applied')}, skipped {report.count('skipped')}, "
          f"failed {report.count('failed')} (snapshot {snap_id} still planned until re-check)")
    return plan


def _gcp_client() -> tuple[MemoryGcpClient, str, str]:
    client = MemoryGcpClient("gcp-demo-project")
    region = "europe-west2"
    client.disks["disk-live"] = {"id": "disk-live", "name": "disk-live", "region": region,
                                 "users": ["instances/app"], "size_gb": 100, "creation_timestamp": OLD,
                                 "labels": {}}
    client.snapshots["snap-orphan"] = {
        "id": "snap-orphan", "name": "snap-orphan", "region": region, "creation_timestamp": OLD,
        "source_disk": "disk-gone", "disk_size_gb": 50, "status": "READY", "labels": {},
    }
    client.snapshots["snap-keep"] = {
        "id": "snap-keep", "name": "snap-keep", "region": region, "creation_timestamp": OLD,
        "source_disk": "disk-also-gone", "disk_size_gb": 20, "status": "READY",
        "labels": {"finops-keep": "true"},
    }
    client.addresses["ip-stray"] = {
        "id": "ip-stray", "name": "ip-stray", "region": region, "address": "203.0.113.20",
        "status": "RESERVED", "users": [], "labels": {},
    }
    client.addresses["ip-used"] = {
        "id": "ip-used", "name": "ip-used", "region": region, "address": "203.0.113.21",
        "status": "IN_USE", "users": ["instances/app"], "labels": {},
    }
    client.disks["disk-loose"] = {
        "id": "disk-loose", "name": "disk-loose", "region": region, "users": [],
        "size_gb": 200, "creation_timestamp": OLD, "labels": {},
    }
    client.load_balancers["fr-quiet"] = {
        "id": "fr-quiet", "name": "fr-quiet", "region": region, "creation_timestamp": OLD, "labels": {},
    }
    client.metrics[("fr-quiet", "loadbalancing.googleapis.com/https/request_count")] = [0.0]
    client.vertex_endpoints["ep-idle"] = {
        "id": "ep-idle", "region": region, "kind": "vertex-endpoint", "labels": {},
    }
    client.metrics[("ep-idle", "aiplatform.googleapis.com/prediction/online/request_count")] = [0.0]
    return client, "ip-stray", "snap-orphan"


def run_gcp_demo() -> Plan:
    from .providers.gcp import GcpProvider

    _banner("GCP: SCAN (read-only, in-memory project)")
    client, ip_id, snap_id = _gcp_client()
    provider = GcpProvider(client=client)
    plan = provider.scan(["europe-west2"], DEMO_CFG)
    print(render(plan))
    _banner("GCP: PREVIEW")
    for outcome in apply_gcp_plan(client, plan, "Jane Doe", preview=True).outcomes:
        print(f"  {outcome.status:<12} {outcome.action_id}")
    _banner("GCP: THE WORLD CHANGES: someone starts using the static IP")
    client.addresses[ip_id]["status"] = "IN_USE"
    client.addresses[ip_id]["users"] = ["instances/app"]
    _banner("GCP: APPLY as 'Jane Doe'")
    report = apply_gcp_plan(client, plan, "Jane Doe", expected_digest=plan.digest())
    for outcome in report.outcomes:
        print(f"  {outcome.status:<12} {outcome.action_id:<55} {outcome.reason}")
    print(f"\n  applied {report.count('applied')}, skipped {report.count('skipped')}, "
          f"failed {report.count('failed')} (snapshot {snap_id} re-checked before delete)")
    return plan


def run_demo(cloud: str = "all") -> None:
    clouds = ("aws", "azure", "gcp") if cloud == "all" else (cloud,)
    plans = []
    runners = {"aws": run_aws_demo, "azure": run_azure_demo, "gcp": run_gcp_demo}
    if cloud not in ("all", "aws", "azure", "gcp"):
        raise ValueError("cloud must be all, aws, azure or gcp")
    for name in clouds:
        plans.append(runners[name]())
    _banner("EXPLAIN (offline heuristic, no API key)")
    for plan in plans:
        print(explain_plan(plan, offline=True).render())
        print()


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="finops demo")
    parser.add_argument("--cloud", default="all", choices=("all", "aws", "azure", "gcp"))
    args = parser.parse_args(argv)
    run_demo(args.cloud)
    return 0
