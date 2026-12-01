"""Suggestion cache: hit/miss, TTL, invalidation, empty conversation."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from inbox_demo.conversations import get_or_create_conversation, save_suggestion
from inbox_demo.db import session
from inbox_demo.suggestions import suggest_for_conversation, suggest_for_conversation_cached
from tests.helpers import post_inbound


def test_cache_miss_then_hit(client: TestClient):
    r = post_inbound(client, customer_id="sug-hit", text="Сколько стоит модель?")
    conv_id = r.json()["conversation_id"]
    first = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert first.status_code == 200
    assert first.json()["cached"] is False
    second = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert second.status_code == 200
    assert second.json()["cached"] is True
    assert second.json()["suggestion"] == first.json()["suggestion"]


def test_ttl_expiry_forces_refresh(client: TestClient):
    r = post_inbound(client, customer_id="sug-ttl", text="Есть гравировка?")
    conv_id = r.json()["conversation_id"]
    suggest_for_conversation_cached(conv_id, max_age_sec=120)
    sid = save_suggestion(conv_id, None, "протухшая", "mock")
    old = (datetime.now(timezone.utc) - timedelta(seconds=200)).strftime("%Y-%m-%d %H:%M:%S")
    with session() as c:
        c.execute("UPDATE suggestions SET created_at = ? WHERE id = ?", (old, sid))
    out = suggest_for_conversation_cached(conv_id, max_age_sec=120)
    assert out["cached"] is False
    assert out["suggestion"] != "протухшая"


def test_invalidate_on_new_inbound_anchor(client: TestClient):
    r = post_inbound(client, customer_id="sug-anchor", text="Доставка?")
    conv_id = r.json()["conversation_id"]
    first = suggest_for_conversation_cached(conv_id)
    assert first["cached"] is False
    assert suggest_for_conversation_cached(conv_id)["cached"] is True

    post_inbound(
        client,
        customer_id="sug-anchor",
        external_id="sug-anchor-2",
        text="А гравировку можно?",
    )
    refreshed = suggest_for_conversation_cached(conv_id)
    assert refreshed["cached"] is False


def test_stale_without_anchor_not_cached(client: TestClient):
    r = post_inbound(client, customer_id="sug-no-anchor", text="цена?")
    conv_id = r.json()["conversation_id"]
    with session() as c:
        c.execute(
            """
            INSERT INTO suggestions (queue_id, conversation_id, text, provider, anchor_message_id)
            VALUES (NULL, ?, 'legacy', 'mock', NULL)
            """,
            (conv_id,),
        )
    out = suggest_for_conversation_cached(conv_id, max_age_sec=9999)
    assert out["cached"] is False


def test_empty_conversation_error(client: TestClient):
    conv_id = get_or_create_conversation("vk", "empty-sug")
    try:
        suggest_for_conversation(conv_id)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "no_messages" in str(exc)
    api = client.post(f"/api/conversations/{conv_id}/suggest-reply")
    assert api.status_code == 400


def test_suggest_404(client: TestClient):
    r = client.post("/api/conversations/777777/suggest-reply")
    assert r.status_code == 404


def test_suggest_payload_fields(client: TestClient):
    r = post_inbound(client, channel="max", customer_id="sug-fields", text="Привет")
    conv_id = r.json()["conversation_id"]
    body = suggest_for_conversation(conv_id)
    for key in (
        "conversation_id",
        "suggestion_id",
        "channel",
        "customer_id",
        "pipeline_stage",
        "suggestion",
        "provider",
        "cached",
    ):
        assert key in body
    assert body["cached"] is False
    assert body["provider"] == "mock"
