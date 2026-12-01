"""Message queue: claim, status transitions, stale reclaim, enqueue idempotency."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from inbox_demo.db import session
from inbox_demo.message_queue import (
    claim_queue,
    count_pending,
    enqueue_message,
    list_page,
    requeue_stale_processing,
    set_queue_status,
    status_counts,
)
from tests.helpers import HOOK, post_inbound


def test_claim_batch_limit(client: TestClient):
    for i in range(3):
        post_inbound(client, customer_id=f"claim-{i}", text=f"msg {i}")
    items = claim_queue(limit=2)
    assert len(items) == 2
    assert all(it["status"] == "processing" for it in items)
    assert count_pending() == 1


def test_claim_empty_queue(client: TestClient):
    assert claim_queue(limit=5) == []


def test_status_transitions(client: TestClient):
    r = post_inbound(client, customer_id="st-1", text="hello")
    qid = r.json()["queue_id"]
    claimed = claim_queue(limit=1)
    assert claimed[0]["queue_id"] == qid

    done = set_queue_status(qid, "done", note="ok")
    assert done["status"] == "done"
    assert done["note"] == "ok"

    skipped = set_queue_status(qid, "skipped", note="n/a")
    assert skipped["status"] == "skipped"

    failed = set_queue_status(qid, "failed", note="boom")
    assert failed["status"] == "failed"

    counts = status_counts()
    assert counts["failed"] >= 1


def test_invalid_status_raises(client: TestClient):
    r = post_inbound(client, customer_id="bad-st", text="x")
    qid = r.json()["queue_id"]
    try:
        set_queue_status(qid, "bogus")
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "invalid status" in str(exc)


def test_api_invalid_queue_status(client: TestClient):
    r = post_inbound(client, customer_id="api-bad-st", text="x")
    qid = r.json()["queue_id"]
    resp = client.post(
        f"/api/queue/{qid}/status",
        headers={"X-Hook-Token": HOOK},
        json={"status": "not-a-status"},
    )
    assert resp.status_code == 400


def test_api_queue_status_not_found(client: TestClient):
    resp = client.post(
        "/api/queue/999999/status",
        headers={"X-Hook-Token": HOOK},
        json={"status": "done"},
    )
    assert resp.status_code == 404


def test_stale_processing_reclaim(client: TestClient):
    r = post_inbound(client, customer_id="stale-1", text="stale me")
    qid = r.json()["queue_id"]
    claim_queue(limit=1)
    old = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")
    with session() as c:
        c.execute(
            "UPDATE message_queue SET status = 'processing', updated_at = ? WHERE id = ?",
            (old, qid),
        )
    n = requeue_stale_processing()
    assert n >= 1
    assert count_pending() >= 1
    items = claim_queue(limit=5)
    assert any(it["queue_id"] == qid for it in items)


def test_idempotent_enqueue(client: TestClient):
    r = post_inbound(client, customer_id="enq-1", text="once", external_id="enq-ext")
    conv_id = r.json()["conversation_id"]
    msg_id = r.json()["message_id"]
    q1 = enqueue_message(conv_id, msg_id)
    q2 = enqueue_message(conv_id, msg_id)
    assert q1["id"] == q2["id"]
    page = list_page()
    matching = [
        i for i in page["items"] if i["conversation_id"] == conv_id and i["message_id"] == msg_id
    ]
    assert len(matching) == 1


def test_list_page_filter_and_shape(client: TestClient):
    post_inbound(client, customer_id="lp-1", text="a")
    post_inbound(client, customer_id="lp-2", text="b")
    claim_queue(limit=1)
    page = list_page(status="pending", limit=10, offset=0)
    assert page["status"] == "pending"
    assert page["limit"] == 10
    assert page["offset"] == 0
    assert page["total"] >= 1
    assert isinstance(page["items"], list)
    assert all(i["status"] == "pending" for i in page["items"])


def test_api_queue_invalid_status_filter(client: TestClient):
    resp = client.get("/api/queue", params={"status": "weird"})
    assert resp.status_code == 400


def test_api_claim_returns_items_shape(client: TestClient):
    post_inbound(client, customer_id="shape-1", text="Доставка?")
    resp = client.post(
        "/api/queue/claim",
        headers={"X-Hook-Token": HOOK},
        params={"limit": 1},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    item = body["items"][0]
    for key in ("queue_id", "message_id", "conversation_id", "message_text", "channel", "customer_id"):
        assert key in item
