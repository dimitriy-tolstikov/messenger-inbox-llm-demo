"""Hook token auth: protected endpoints vs open operator GETs."""
from fastapi.testclient import TestClient

from inbox_demo.token_auth import token_matches
from tests.helpers import HOOK, post_inbound


def test_token_matches_unit():
    assert token_matches("abc", "abc") is True
    assert token_matches("abc", "xyz") is False
    assert token_matches("", "abc") is False
    assert token_matches("abc", "") is False


def test_inbound_missing_token(client: TestClient):
    r = client.post(
        "/hooks/inbound-message",
        json={"channel": "vk", "customer_id": "a", "text": "hi"},
    )
    assert r.status_code == 401


def test_inbound_wrong_token(client: TestClient):
    r = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": "wrong"},
        json={"channel": "vk", "customer_id": "a", "text": "hi"},
    )
    assert r.status_code == 401


def test_claim_missing_token(client: TestClient):
    r = client.post("/api/queue/claim")
    assert r.status_code == 401


def test_claim_wrong_token(client: TestClient):
    r = client.post("/api/queue/claim", headers={"X-Hook-Token": "nope"})
    assert r.status_code == 401


def test_queue_status_requires_token(client: TestClient):
    r = post_inbound(client, customer_id="auth-q", text="x")
    qid = r.json()["queue_id"]
    missing = client.post(f"/api/queue/{qid}/status", json={"status": "done"})
    assert missing.status_code == 401
    wrong = client.post(
        f"/api/queue/{qid}/status",
        headers={"X-Hook-Token": "bad"},
        json={"status": "done"},
    )
    assert wrong.status_code == 401
    ok = client.post(
        f"/api/queue/{qid}/status",
        headers={"X-Hook-Token": HOOK},
        json={"status": "done"},
    )
    assert ok.status_code == 200


def test_operator_gets_open(client: TestClient):
    post_inbound(client, customer_id="open-1", text="hello")
    for path in ("/health", "/api/metrics", "/api/conversations", "/api/queue", "/"):
        r = client.get(path)
        assert r.status_code == 200, path


def test_suggest_and_pipeline_open(client: TestClient):
    r = post_inbound(client, customer_id="open-2", text="цена?")
    conv_id = r.json()["conversation_id"]
    s = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert s.status_code == 200
    p = client.patch(
        f"/api/conversations/{conv_id}/pipeline",
        json={"stage": "offer"},
    )
    assert p.status_code == 200
