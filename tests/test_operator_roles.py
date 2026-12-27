"""Роли control-API: гость портала (gateway SSO) — read-only, оператор (UI-токен) — мутации."""
from __future__ import annotations

import pytest

from tests.helpers import post_inbound

UI = {"Authorization": "Bearer dev-secret"}
GUEST = {"X-Auth-User-Id": "guest-123"}
# Фронт гостя шлёт плейсхолдер Bearer gateway-sso (token() в app.js) + заголовок SSO.
GUEST_WITH_PLACEHOLDER = {**GUEST, "Authorization": "Bearer gateway-sso"}

FORBIDDEN = (401, 403)


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/api/chat/send", {"json": {"channel": "general", "text": "hi"}}),
        ("post", "/api/agent/stop", {}),
        ("post", "/api/queues/vacancy/1/status", {"json": {"status": "skipped"}}),
        ("post", "/api/queues/inbox/1/mark-processed", {}),
        ("post", "/api/queues/tasks/1/status", {"json": {"status": "done"}}),
        ("post", "/api/queues/reminders/1/status", {"json": {"status": "done"}}),
        ("post", "/api/queues/scheduled-jobs/1/cancel", {}),
        ("patch", "/api/settings", {"json": {"values": {"LLM_MODEL": "x"}}}),
        ("patch", "/api/settings/models", {"json": {"scenario": "harness", "primary": "m"}}),
        ("post", "/api/services/harness-worker/restart", {"json": {"force": False}}),
        ("get", "/api/logs/harness", {}),
        ("get", "/api/settings", {}),
        ("get", "/api/settings/models", {}),
        ("get", "/api/settings/mcp-status", {}),
        ("get", "/api/status", {}),
    ],
)
def test_guest_blocked_from_operator_routes(client, method, path, kwargs):
    assert getattr(client, method)(path, headers=GUEST, **kwargs).status_code in FORBIDDEN
    assert (
        getattr(client, method)(path, headers=GUEST_WITH_PLACEHOLDER, **kwargs).status_code
        in FORBIDDEN
    )


def test_operator_token_passes_dangerous_routes(client):
    r = client.post("/api/chat/send", headers=UI, json={"channel": "general", "text": "hi"})
    assert r.status_code == 200
    assert client.post("/api/agent/stop", headers=UI).status_code == 200
    assert client.patch(
        "/api/settings", headers=UI, json={"values": {"LLM_MODEL": "gpt-x"}}
    ).status_code == 200
    assert client.get("/api/settings", headers=UI).status_code == 200
    assert client.get("/api/status", headers=UI).status_code == 200


def test_opencode_bin_not_writable_via_settings(client):
    # Даже оператор не меняет бинарь через UI: ключ вне writable-списка.
    r = client.patch(
        "/api/settings", headers=UI, json={"values": {"INBOX_OPENCODE_BIN": "/tmp/evil"}}
    )
    assert r.status_code == 400
    body = client.get("/api/settings", headers=UI).json()
    assert "INBOX_OPENCODE_BIN" in body["readonly"]
    editable = {f["key"] for g in body["groups"] for f in g["fields"]}
    assert "INBOX_OPENCODE_BIN" not in editable


def test_guest_still_reads_main_page_data(client, auth_headers):
    post_inbound(client, headers=auth_headers)
    for path in (
        "/api/queues/summary",
        "/api/queues/vacancy",
        "/api/queues/tasks",
        "/api/queues/inbox",
        "/api/queues/reminders",
        "/api/queues/scheduled-jobs",
        "/api/queues/apply-attention",
        "/api/chat/channels",
        "/api/chat/messages",
        "/api/chat/unread",
        "/api/agents",
        "/api/conversations",
        "/api/usage",
    ):
        r = client.get(path, headers=GUEST_WITH_PLACEHOLDER)
        assert r.status_code == 200, path
    # Гостевой UX не упирается в гейт на чтении и без плейсхолдерного Bearer.
    assert client.get("/api/conversations", headers=GUEST).status_code == 200
    assert client.get("/api/queues/summary", headers=GUEST).status_code == 200
