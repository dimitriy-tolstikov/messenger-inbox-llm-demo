import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("HOOK_TOKEN", "test-token")

from inbox_demo.api import app  # noqa: E402
from inbox_demo.db import init_db  # noqa: E402
from inbox_demo.worker import process_batch  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("DEMO_DB_PATH", str(db))
    monkeypatch.setenv("HOOK_TOKEN", "test-token")
    init_db()
    with TestClient(app) as c:
        yield c


def test_inbound_idempotent(client: TestClient):
    payload = {
        "channel": "vk",
        "customer_id": "u1",
        "external_id": "ext-1",
        "text": "Доставка в Казань?",
    }
    r1 = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": "test-token"},
        json=payload,
    )
    assert r1.status_code == 200
    assert r1.json()["duplicate"] is False
    r2 = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": "test-token"},
        json=payload,
    )
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True


def test_worker_and_suggest(client: TestClient):
    r = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": "test-token"},
        json={"channel": "telegram", "customer_id": "u2", "text": "Сколько стоит?"},
    )
    conv_id = r.json()["conversation_id"]
    assert process_batch() == 1
    s = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert s.status_code == 200
    assert s.json()["cached"] is True
    assert "provider" in s.json()


def test_queue_claim(client: TestClient):
    client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": "test-token"},
        json={"channel": "max", "customer_id": "u3", "text": "Привет"},
    )
    claimed = client.post("/api/queue/claim", headers={"X-Hook-Token": "test-token"}, params={"limit": 5})
    assert claimed.status_code == 200
    assert claimed.json()["count"] >= 1