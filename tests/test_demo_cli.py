from finops.cli import main as cli
from finops.demo import run_demo
from finops.model import Action, Plan


def test_v2_aws_plan_json_without_cloud_still_loads():
    raw = {
        "account_id": "123456789012",
        "regions": ["us-east-1"],
        "findings": [{
            "check": "unattached_eip",
            "region": "us-east-1",
            "resource_id": "eipalloc-1",
            "summary": "Elastic IP 127.0.0.1 is not associated with anything",
            "monthly_saving_usd": 3.65,
            "action": {"type": "release_address", "region": "us-east-1",
                       "resource_id": "eipalloc-1", "params": {},
                       "id": "release_address:us-east-1:eipalloc-1"},
            "detail": {},
        }],
        "plan_id": "abc123def456",
        "created_at": "2026-09-01T00:00:00+00:00",
        "expires_at": "2026-09-08T00:00:00+00:00",
        "notes": [],
    }
    import json
    plan = Plan.from_json(json.dumps(raw))
    assert plan.cloud == "aws"
    assert plan.findings[0].cloud == "aws"
    assert plan.actions[0].id == "release_address:us-east-1:eipalloc-1"
    # Digest stays stable: default cloud=aws is omitted from JSON, matching v2.
    assert "cloud" not in plan.to_json()


def test_aws_action_ids_stay_v2_compatible():
    action = Action("release_address", "us-east-1", "eipalloc-1")
    assert action.id == "release_address:us-east-1:eipalloc-1"
    azure = Action("release_public_ip", "eastus", "pip-1", cloud="azure")
    assert azure.id == "azure:release_public_ip:eastus:pip-1"


def test_demo_all_clouds(capsys):
    run_demo("all")
    out = capsys.readouterr().out
    assert "AWS: SCAN" in out and "AZURE: SCAN" in out and "GCP: SCAN" in out
    assert "THE WORLD CHANGES" in out
    assert "skipped" in out
    assert "advisory only" in out.lower()


def test_cli_demo_azure(capsys):
    assert cli(["demo", "--cloud", "azure"]) == 0
    out = capsys.readouterr().out
    assert "AZURE: SCAN" in out
    assert "AWS: SCAN" not in out
