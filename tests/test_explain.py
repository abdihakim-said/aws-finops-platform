import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from finops.ai import ExplainError, explain_plan, load_plan, offline_review
from finops.cli import main as cli
from finops.model import Action, Finding, Plan


def _plan():
    findings = [
        Finding(check="gp2_volume", region="us-east-1", resource_id="vol-big",
                summary="2000 GiB gp2 -> gp3 at 6000 IOPS / 250 MiB/s (same or better performance)",
                monthly_saving_usd=20.0,
                action=Action("modify_volume", "us-east-1", "vol-big",
                              {"VolumeType": "gp3", "Iops": 6000, "Throughput": 250})),
        Finding(check="orphaned_snapshot", region="us-east-1", resource_id="snap-big",
                summary="Source volume no longer exists",
                action=Action("delete_snapshot", "us-east-1", "snap-big"),
                detail={"volume_size_gb": 500}),
        Finding(check="idle_rds", region="us-east-1", resource_id="batch-db",
                summary="db.t3.medium with zero connections in 14 days"),
        Finding(check="idle_load_balancer", region="us-east-1", resource_id="shared-alb",
                summary="application load balancer with no traffic in 14 days",
                monthly_saving_usd=16.43),
    ]
    return Plan(account_id="123456789012", regions=["us-east-1"], findings=findings)


def test_offline_review_flags_risks_and_states_advisory(tmp_path):
    plan = _plan()
    review = offline_review(plan)
    text = review.render()
    assert "advisory only" in text.lower()
    assert "month-end batch" in text
    assert "shared dependency" in text
    assert "high-value disk" in text
    assert "large snapshot delete" in text
    assert plan.digest() in text
    path = tmp_path / "plan.json"
    path.write_text(plan.to_json())
    loaded = load_plan(path.read_text(), expected_digest=plan.digest())
    assert loaded.plan_id == plan.plan_id


def test_digest_mismatch_is_rejected(tmp_path):
    plan = _plan()
    path = tmp_path / "plan.json"
    raw = json.loads(plan.to_json())
    raw["findings"][0]["resource_id"] = "vol-other"
    path.write_text(json.dumps(raw))
    with pytest.raises(ExplainError, match="digest"):
        load_plan(path.read_text(), expected_digest=plan.digest())
    assert cli(["explain", str(path), "--offline", "--digest", plan.digest()]) == 2


def test_cli_explain_offline(tmp_path, capsys):
    plan = _plan()
    path = tmp_path / "plan.json"
    path.write_text(plan.to_json())
    assert cli(["explain", str(path), "--offline"]) == 0
    out = capsys.readouterr().out
    assert "advisory only" in out.lower()
    assert "Priority-ranked actions" in out


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = json.dumps({
            "choices": [{"message": {"content": "Mocked model summary for the plan."}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        return


def test_mocked_http_llm_response():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        plan = _plan()
        review = explain_plan(plan, provider="openai", api_key="test-key",
                              base_url=f"http://127.0.0.1:{server.server_address[1]}/v1")
        assert "Mocked model summary" in review.summary
        assert "advisory only" in review.render().lower()
        assert review.source == "openai-compatible"
    finally:
        server.shutdown()
