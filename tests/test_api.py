"""API entry points: thin routes over the same services the CLI uses."""
import pytest
from fastapi.testclient import TestClient

from app import config, revenue
from app.api import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setenv("APP_USERS", "tester:test-pass")
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        c.auth = ("tester", "test-pass")
        yield c


def test_generate_then_run_returns_consistent_summary(client):
    r = client.post("/generate")
    assert r.status_code == 201
    assert r.json()["orders"] > 0 and r.json()["charges"] > 0

    r = client.post("/runs")
    assert r.status_code == 201
    body = r.json()
    assert body["run_id"] > 0
    assert set(body) == {"run_id", "matched", "exceptions", "net_revenue_usd_cents"}

    # the summary agrees with the persisted run row (nothing silently dropped:
    # service-level matched + order-side == total orders is pinned in
    # tests/test_integration.py)
    run = client.get(f"/runs/{body['run_id']}").json()
    assert run["matched_count"] == body["matched"]
    assert run["exceptions_count"] == body["exceptions"]
    assert run["total_net_revenue_usd_cents"] == body["net_revenue_usd_cents"]


def test_two_runs_are_comparable_via_api(client):
    client.post("/generate")
    r1 = client.post("/runs").json()
    r2 = client.post("/runs").json()
    assert r1["run_id"] != r2["run_id"]
    assert r1["matched"] == r2["matched"]
    assert r1["net_revenue_usd_cents"] == r2["net_revenue_usd_cents"]


def test_get_runs_lists_and_get_run_returns_one(client):
    client.post("/generate")
    created = client.post("/runs").json()
    runs = client.get("/runs").json()
    assert [r["run_id"] for r in runs] == [created["run_id"]]
    one = client.get(f"/runs/{created['run_id']}").json()
    assert one["matched_count"] == created["matched"]
    assert client.get("/runs/999").status_code == 404


def test_csv_downloads(client):
    client.post("/generate")
    run_id = client.post("/runs").json()["run_id"]
    r = client.get(f"/runs/{run_id}/matched.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0] == ",".join(revenue.MATCHED_HEADER)
    r = client.get(f"/runs/{run_id}/exceptions.csv")
    assert r.status_code == 200
    assert r.text.splitlines()[0] == ",".join(revenue.EXCEPTIONS_HEADER)
    assert client.get("/runs/999/matched.csv").status_code == 404
    assert client.get("/runs/999/exceptions.csv").status_code == 404

def test_requests_without_a_login_are_refused(client):
    client.auth = None
    assert client.get("/runs", headers={"Authorization": "Basic bm86bm8="}, auth=None).status_code == 401
