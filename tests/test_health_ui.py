"""Health endpoint and operator UI / static assets."""
from fastapi.testclient import TestClient

from tests.helpers import post_inbound


def test_health_ok(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "pending_queue" in body
    assert "queue" in body
    assert isinstance(body["queue"], dict)


def test_health_reflects_pending(client: TestClient):
    before = client.get("/health").json()["pending_queue"]
    post_inbound(client, customer_id="health-1", text="ping")
    after = client.get("/health").json()
    assert after["pending_queue"] == before + 1
    assert after["queue"]["pending"] >= 1


def test_operator_ui_index(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    ctype = r.headers.get("content-type", "")
    assert "text/html" in ctype
    assert "<html" in r.text.lower() or "<!doctype" in r.text.lower()


def test_static_index_html(client: TestClient):
    r = client.get("/static/index.html")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")


def test_static_missing_404(client: TestClient):
    r = client.get("/static/does-not-exist.js")
    assert r.status_code == 404
