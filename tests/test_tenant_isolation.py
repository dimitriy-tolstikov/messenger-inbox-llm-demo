"""Изоляция тенантов по гостю портала (owner_id): гости A/B/demo/оператор."""
from __future__ import annotations

import hashlib
import hmac
import sqlite3

import pytest

from inbox_demo.db import init_db, session
from inbox_demo.tenancy import verify_guest_signature
from tests.helpers import HOOK

UI = {"Authorization": "Bearer dev-secret"}
A = {"X-Auth-User-Id": "guest-a"}
B = {"X-Auth-User-Id": "guest-b"}


def _inbound(client, *, owner=None, customer="cust-1", text="Привет"):
    payload = {"channel": "vk", "customer_id": customer, "text": text}
    if owner is not None:
        payload["owner_id"] = owner
    return client.post("/hooks/inbound-message", headers={"X-Hook-Token": HOOK}, json=payload)


def _ids(body):
    return {i["id"] for i in body["items"]}


def test_guest_isolation_conversations(client):
    ra = _inbound(client, owner="guest-a", customer="shared-cust", text="от A")
    rb = _inbound(client, owner="guest-b", customer="shared-cust", text="от B")
    assert ra.status_code == rb.status_code == 200
    conv_a, conv_b = ra.json()["conversation_id"], rb.json()["conversation_id"]
    assert conv_a != conv_b  # тот же (channel, customer) у разных владельцев

    list_a = client.get("/api/conversations", headers=A).json()
    list_b = client.get("/api/conversations", headers=B).json()
    assert conv_a in _ids(list_a) and conv_b not in _ids(list_a)
    assert conv_b in _ids(list_b) and conv_a not in _ids(list_b)

    # Чужой id у B → 404 везде, существование не утекает
    assert client.get(f"/api/conversations/{conv_a}", headers=B).status_code == 404
    assert client.get(f"/api/conversations/{conv_a}/messages", headers=B).status_code == 404
    assert client.post(f"/api/conversations/{conv_a}/suggest-reply", headers=B).status_code == 404
    assert client.patch(
        f"/api/conversations/{conv_a}/pipeline", headers=B, json={"stage": "won"}
    ).status_code == 404
    # Свой — доступен
    assert client.get(f"/api/conversations/{conv_a}", headers=A).status_code == 200
    msgs = client.get(f"/api/conversations/{conv_a}/messages", headers=A).json()
    assert msgs["items"][0]["text"] == "от A"


def test_queue_scoped_per_guest(client):
    _inbound(client, owner="guest-a", customer="qa", text="A вопрос?")
    _inbound(client, owner="guest-b", customer="qb", text="B вопрос?")
    qa = client.get("/api/queue", headers=A).json()
    qb = client.get("/api/queue", headers=B).json()
    assert qa["total"] == 1 and qb["total"] == 1
    assert qa["items"][0]["customer_id"] == "qa"
    assert qb["items"][0]["customer_id"] == "qb"
    ctrl = client.get("/api/queues/vacancy", headers=A).json()
    assert ctrl["total"] == 1 and ctrl["items"][0]["employer_name"] == "qa"
    metrics = client.get("/api/metrics", headers=A).json()
    assert metrics["conversations"] == 1 and metrics["queue"]["pending"] == 1


def test_chat_scoped_per_guest(client):
    def insert(owner, text):
        with session() as c:
            c.execute(
                "INSERT INTO chat_messages (owner_id, channel, direction, text)"
                " VALUES (?, 'general', 'in', ?)",
                (owner, text),
            )

    insert("guest-a", "секрет A")
    insert("guest-b", "секрет B")
    a = client.get("/api/chat/messages?channel=general", headers=A).json()
    b = client.get("/api/chat/messages?channel=general", headers=B).json()
    assert [i["text"] for i in a["items"]] == ["секрет A"]
    assert [i["text"] for i in b["items"]] == ["секрет B"]
    unread_a = client.get("/api/chat/unread", headers=A).json()
    unread_b = client.get("/api/chat/unread", headers=B).json()
    assert unread_a["total"] == 1 and unread_b["total"] == 1


def test_chat_send_stamps_header_owner(client):
    # Оператор (UI-токен) + заголовок гостя → сообщения штампуются тенантом гостя
    r = client.post(
        "/api/chat/send",
        headers={**UI, **A},
        json={"channel": "general", "text": "от оператора для A"},
    )
    assert r.status_code == 200
    seen_a = client.get("/api/chat/messages?channel=general", headers=A).json()
    seen_b = client.get("/api/chat/messages?channel=general", headers=B).json()
    assert any(i["text"] == "от оператора для A" for i in seen_a["items"])
    assert not any(i["text"] == "от оператора для A" for i in seen_b["items"])
    with session() as c:
        turn_owner = c.execute("SELECT owner_id FROM agent_turns").fetchone()[0]
    assert turn_owner == "guest-a"


def test_lazy_seed_fresh_guest(client):
    c_headers = {"X-Auth-User-Id": "guest-c"}
    body = client.get("/api/conversations", headers=c_headers).json()
    assert body["total"] >= 4
    assert all(i["owner_id"] == "guest-c" for i in body["items"])
    again = client.get("/api/conversations", headers=c_headers).json()
    assert again["total"] == body["total"]  # без дублей
    # demo-тенант не затронут ленивым сидом гостя
    demo = client.get("/api/conversations").json()
    assert demo["total"] == 0


def test_operator_sees_all_tenants(client):
    _inbound(client, owner="guest-a", customer="opa")
    _inbound(client, owner="guest-b", customer="opb")
    _inbound(client, customer="opd")  # без owner_id → demo
    body = client.get("/api/conversations", headers=UI).json()
    owners = {i["owner_id"] for i in body["items"]}
    assert owners == {"guest-a", "guest-b", "demo"}
    # demo по умолчанию (без заголовков) видит только demo
    demo_only = client.get("/api/conversations").json()
    assert {i["owner_id"] for i in demo_only["items"]} == {"demo"}


def test_webhook_without_owner_lands_in_demo(client):
    r = _inbound(client, customer="no-owner")
    assert r.status_code == 200
    with session() as c:
        owner = c.execute(
            "SELECT owner_id FROM conversations WHERE id = ?",
            (r.json()["conversation_id"],),
        ).fetchone()[0]
    assert owner == "demo"


def test_signature_helper_and_http(client, monkeypatch):
    secret = "test-signing-secret"
    monkeypatch.setenv("AUTH_SIGNING_SECRET", secret)
    good = hmac.new(secret.encode(), b"guest-a", hashlib.sha256).hexdigest()
    assert verify_guest_signature("guest-a", good)
    assert not verify_guest_signature("guest-a", "deadbeef")
    assert not verify_guest_signature("guest-a", None)

    _inbound(client, owner="guest-a", customer="sig-cust")
    ok = client.get(
        "/api/conversations",
        headers={**A, "X-Auth-Signature": good},
    )
    assert ok.status_code == 200
    bad = client.get(
        "/api/conversations",
        headers={**A, "X-Auth-Signature": "0" * 64},
    )
    assert bad.status_code == 401
    # И через control-API тоже
    bad2 = client.get("/api/chat/messages", headers={**A, "X-Auth-Signature": "x"})
    assert bad2.status_code == 401


def test_migration_rebuilds_old_conversations(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    monkeypatch.setenv("DEMO_DB_PATH", str(db))
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL,
            customer_id TEXT NOT NULL,
            pipeline_stage TEXT NOT NULL DEFAULT 'new'
                CHECK (pipeline_stage IN ('new', 'qualified', 'offer', 'won', 'lost')),
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(channel, customer_id)
        )
        """
    )
    conn.execute(
        "INSERT INTO conversations (channel, customer_id) VALUES ('vk', 'legacy-1')"
    )
    conn.commit()
    conn.close()

    init_db()
    init_db()  # идемпотентно

    conn = sqlite3.connect(str(db))
    rows = conn.execute("SELECT owner_id, channel, customer_id FROM conversations").fetchall()
    assert rows == [("demo", "vk", "legacy-1")]
    # Тот же (channel, customer) у другого владельца теперь разрешён
    conn.execute(
        "INSERT INTO conversations (owner_id, channel, customer_id)"
        " VALUES ('guest-x', 'vk', 'legacy-1')"
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize("path", ["/api/queues/summary", "/api/queues/tasks", "/api/usage"])
def test_guest_control_reads_scoped(client, path):
    _inbound(client, owner="guest-a", customer="ctl-a")
    _inbound(client, owner="guest-b", customer="ctl-b")
    a = client.get(path, headers=A)
    assert a.status_code == 200
    if path.endswith("summary"):
        assert a.json()["tasks_active"] == 1
    if path.endswith("tasks"):
        assert a.json()["total"] == 1
