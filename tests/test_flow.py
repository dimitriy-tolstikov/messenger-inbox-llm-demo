import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DEMO_HOOK_TOKEN", "test-token")

from inbox_demo.api import app  # noqa: E402
from inbox_demo.db import init_db  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("DEMO_DB_PATH", str(db))
    init_db()
    with TestClient(app) as c:
        yield c


def test_inbound_and_suggest(client: TestClient):
    r = client.post(
        "/hooks/inbound-message",
        headers={"X-Demo-Token": "test-token"},
        json={"channel": "telegram", "customer_id": "u1", "text": "Доставка в Казань?"},
    )
    assert r.status_code == 200
    conv_id = r.json()["conversation_id"]

    r2 = client.post("/api/suggest-reply", json={"conversation_id": conv_id})
    assert r2.status_code == 200
    data = r2.json()
    assert data["provider"] == "mock"
    assert "достав" in data["suggestion"].lower() or "уточн" in data["suggestion"].lower()


def test_claim_queue(client: TestClient):
    client.post(
        "/hooks/inbound-message",
        headers={"X-Demo-Token": "test-token"},
        json={"channel": "vk", "customer_id": "u2", "text": "Привет"},
    )
    r = client.get("/api/queue/claim", headers={"X-Demo-Token": "test-token"})
    assert r.status_code == 200
    assert r.json()["count"] >= 1