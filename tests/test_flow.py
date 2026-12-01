"""Integration-style flow tests (inbound → queue → suggest → seed/UI)."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from inbox_demo.conversations import save_suggestion
from inbox_demo.db import init_db
from inbox_demo.seed import seed_dialogs
from inbox_demo.suggestions import suggest_for_conversation_cached
from inbox_demo.worker import process_batch
from tests.helpers import HOOK, post_inbound


def test_inbound_idempotent(client: TestClient):
    payload = {
        "channel": "vk",
        "customer_id": "u1",
        "external_id": "ext-1",
        "text": "Доставка в Казань?",
    }
    r1 = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": HOOK},
        json=payload,
    )
    assert r1.status_code == 200
    assert r1.json()["duplicate"] is False
    r2 = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": HOOK},
        json=payload,
    )
    assert r2.status_code == 200
    assert r2.json()["duplicate"] is True


def test_worker_and_suggest(client: TestClient):
    r = post_inbound(client, channel="max", customer_id="u2", text="Сколько стоит?")
    conv_id = r.json()["conversation_id"]
    assert process_batch() == 1
    s = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert s.status_code == 200
    body = s.json()
    assert body["cached"] is True
    assert "provider" in body
    assert body["channel"] == "max"
    assert "suggestion" in body


def test_queue_claim(client: TestClient):
    post_inbound(client, customer_id="u3", text="Привет")
    claimed = client.post(
        "/api/queue/claim",
        headers={"X-Hook-Token": HOOK},
        params={"limit": 5},
    )
    assert claimed.status_code == 200
    assert claimed.json()["count"] >= 1


def test_seed_metrics_and_ui(client: TestClient, tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_DB_PATH", str(tmp_path / "seed.db"))
    init_db()
    summary = seed_dialogs()
    assert summary["dialogs"] >= 4
    assert summary["messages"] >= 4

    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["conversations"] >= 4
    assert "suggestion_coverage" in body
    assert "queue" in body

    ui = client.get("/")
    assert ui.status_code == 200
    assert "text/html" in ui.headers.get("content-type", "")
    assert "подсказки" in ui.text.lower() or "Inbox" in ui.text


def test_suggestion_cache_ttl(client: TestClient, monkeypatch):
    r = post_inbound(client, customer_id="ttl-1", text="Есть гравировка?")
    conv_id = r.json()["conversation_id"]
    first = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert first["cached"] is False

    sid = save_suggestion(conv_id, None, "старая подсказка", "mock")
    from inbox_demo.db import session

    old = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    with session() as c:
        c.execute("UPDATE suggestions SET created_at = ? WHERE id = ?", (old, sid))

    refreshed = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert refreshed["cached"] is False
    assert refreshed["suggestion"] != "старая подсказка"

    again = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert again["cached"] is True


def test_suggestion_cache_invalidates_on_new_message(client: TestClient):
    r = post_inbound(client, customer_id="cache-inv", text="Доставка в Казань?")
    conv_id = r.json()["conversation_id"]
    first = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert first["cached"] is False
    assert "достав" in first["suggestion"].lower() or "Казань" in first["suggestion"] or first["suggestion"]

    cached = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert cached["cached"] is True

    post_inbound(
        client,
        customer_id="cache-inv",
        external_id="cache-inv-2",
        text="А гравировку имени можно?",
    )
    refreshed = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert refreshed["cached"] is False
    assert "гравир" in refreshed["suggestion"].lower() or "инициал" in refreshed["suggestion"].lower()


def test_worker_marks_queue_done_and_qualifies(client: TestClient):
    r = post_inbound(client, customer_id="flow-q", text="Доставка в Казань?")
    qid = r.json()["queue_id"]
    conv_id = r.json()["conversation_id"]
    assert process_batch() == 1
    status = client.get("/api/queue", params={"status": "done"})
    assert status.status_code == 200
    ids = [item["id"] for item in status.json()["items"]]
    assert qid in ids
    conv = client.get(f"/api/conversations/{conv_id}")
    assert conv.json()["pipeline_stage"] == "qualified"
