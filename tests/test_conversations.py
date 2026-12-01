"""Conversations API: pipeline, inbound validation, outbound, list/get."""
from fastapi.testclient import TestClient

from inbox_demo.conversations import (
    PIPELINE_STAGES,
    add_outbound,
    get_or_create_conversation,
    list_messages,
)
from tests.helpers import HOOK, post_inbound


def test_pipeline_stage_valid(client: TestClient):
    r = post_inbound(client, customer_id="pipe-ok", text="hi")
    conv_id = r.json()["conversation_id"]
    for stage in PIPELINE_STAGES:
        resp = client.patch(
            f"/api/conversations/{conv_id}/pipeline",
            json={"stage": stage},
        )
        assert resp.status_code == 200
        assert resp.json()["pipeline_stage"] == stage


def test_pipeline_stage_invalid(client: TestClient):
    r = post_inbound(client, customer_id="pipe-bad", text="hi")
    conv_id = r.json()["conversation_id"]
    resp = client.patch(
        f"/api/conversations/{conv_id}/pipeline",
        json={"stage": "nonsense"},
    )
    assert resp.status_code == 400


def test_pipeline_not_found(client: TestClient):
    resp = client.patch("/api/conversations/999999/pipeline", json={"stage": "new"})
    assert resp.status_code == 404


def test_empty_message_rejected(client: TestClient):
    r = client.post(
        "/hooks/inbound-message",
        headers={"X-Hook-Token": HOOK},
        json={"channel": "vk", "customer_id": "empty", "text": "   "},
    )
    assert r.status_code == 400
    assert "empty" in r.json()["detail"].lower()


def test_outbound_message(client: TestClient):
    r = post_inbound(client, customer_id="out-1", text="вопрос")
    conv_id = r.json()["conversation_id"]
    mid = add_outbound(conv_id, "Ответ менеджера")
    assert mid > 0
    msgs = list_messages(conv_id)
    assert any(m["direction"] == "outbound" and "Ответ" in m["text"] for m in msgs)
    api = client.get(f"/api/conversations/{conv_id}/messages")
    assert api.status_code == 200
    assert len(api.json()["items"]) >= 2


def test_list_conversations_pagination_shape(client: TestClient):
    for i in range(3):
        post_inbound(client, customer_id=f"page-{i}", text=f"m{i}")
    r = client.get("/api/conversations", params={"limit": 2, "offset": 0})
    assert r.status_code == 200
    body = r.json()
    assert set(body.keys()) >= {"items", "total", "limit", "offset"}
    assert body["limit"] == 2
    assert body["offset"] == 0
    assert body["total"] >= 3
    assert len(body["items"]) == 2
    r2 = client.get("/api/conversations", params={"limit": 2, "offset": 2})
    assert len(r2.json()["items"]) >= 1


def test_get_conversation_404(client: TestClient):
    r = client.get("/api/conversations/424242")
    assert r.status_code == 404
    assert r.json()["detail"] == "conversation_not_found"


def test_get_conversation_ok(client: TestClient):
    r = post_inbound(client, channel="telegram", customer_id="get-ok", text="yo")
    conv_id = r.json()["conversation_id"]
    g = client.get(f"/api/conversations/{conv_id}")
    assert g.status_code == 200
    body = g.json()
    assert body["channel"] == "telegram"
    assert body["customer_id"] == "get-ok"


def test_messages_404(client: TestClient):
    r = client.get("/api/conversations/888888/messages")
    assert r.status_code == 404


def test_same_channel_customer_reuses_conversation(client: TestClient):
    r1 = post_inbound(client, customer_id="reuse", text="one", external_id="r-1")
    r2 = post_inbound(client, customer_id="reuse", text="two", external_id="r-2")
    assert r1.json()["conversation_id"] == r2.json()["conversation_id"]
    assert get_or_create_conversation("vk", "reuse") == r1.json()["conversation_id"]
