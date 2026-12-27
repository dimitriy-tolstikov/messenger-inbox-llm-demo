"""Control-API (SPA): auth, очереди-домен, чат → agent_turns."""
from __future__ import annotations

import pytest

from inbox_demo.db import session
from tests.helpers import post_inbound

UI = {"Authorization": "Bearer dev-secret"}


def test_control_requires_token(client):
    assert client.get("/api/queues/summary").status_code == 401
    assert client.get("/api/queues/summary", headers=UI).status_code == 200


def test_summary_maps_demo_queue(client, auth_headers):
    post_inbound(client, headers=auth_headers)
    body = client.get("/api/queues/summary", headers=UI).json()
    assert body["vacancy_queue"]["pending"] == 1
    assert body["tasks_active"] == 1


def test_vacancy_tab_is_message_queue(client, auth_headers):
    post_inbound(client, text="Сколько стоит доставка?", headers=auth_headers)
    body = client.get("/api/queues/vacancy?limit=10", headers=UI).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["source"] == "vk"
    assert "доставка" in item["vacancy_name"]


def test_tasks_tab_maps_pipeline(client, auth_headers):
    post_inbound(client, headers=auth_headers)
    body = client.get("/api/queues/tasks", headers=UI).json()
    assert body["items"][0]["status"] == "new"
    resp = client.post("/api/queues/tasks/1/status", headers=UI, json={"status": "done"})
    assert resp.status_code == 200
    assert resp.json()["item"]["pipeline_stage"] == "won"


def test_chat_send_creates_turn_and_message(client):
    resp = client.post(
        "/api/chat/send", headers=UI, json={"channel": "sales", "text": "Привет"}
    )
    assert resp.status_code == 200
    assert resp.json()["message"]["direction"] == "in"
    with session() as c:
        turn = c.execute("SELECT channel, status FROM agent_turns").fetchone()
    assert turn["channel"] == "sales" and turn["status"] == "pending"


def test_chat_channels_demo_slugs(client):
    body = client.get("/api/chat/channels", headers=UI).json()
    assert [c["slug"] for c in body["channels"]] == ["general", "sales"]


def test_usage_includes_suggestions(client, auth_headers):
    post_inbound(client, headers=auth_headers)
    client.post("/api/conversations/1/suggest-reply")
    body = client.get("/api/usage?period=today", headers=UI).json()
    assert body["aggregate"]["event_count"] == 1
    assert body["categories"][0]["label"] == "Подсказка LLM"


def test_settings_patch_whitelist(client):
    resp = client.patch(
        "/api/settings", headers=UI, json={"values": {"LLM_MODEL": "gpt-x"}}
    )
    assert resp.status_code == 200
    bad = client.patch("/api/settings", headers=UI, json={"values": {"NOPE": "1"}})
    assert bad.status_code == 400


@pytest.mark.parametrize("path", ["/api/status", "/api/agents", "/api/settings"])
def test_status_family_ok(client, path):
    assert client.get(path, headers=UI).status_code == 200
