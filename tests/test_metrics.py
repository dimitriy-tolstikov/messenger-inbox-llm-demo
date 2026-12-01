"""Metrics aggregates: coverage, pipeline counts, latency samples."""
from fastapi.testclient import TestClient

from inbox_demo.conversations import set_pipeline_stage
from inbox_demo.metrics import collect_metrics
from inbox_demo.suggestions import suggest_for_conversation
from inbox_demo.worker import process_batch
from tests.helpers import post_inbound


def test_metrics_empty_db(client: TestClient):
    m = collect_metrics()
    assert m["conversations"] == 0
    assert m["messages"] == 0
    assert m["suggestion_coverage"] == 0.0
    assert m["suggestion_latency_sec"]["samples"] == 0
    assert m["queue"]["pending"] == 0


def test_metrics_after_inbound(client: TestClient):
    post_inbound(client, customer_id="met-1", text="hi")
    post_inbound(client, customer_id="met-2", text="yo")
    m = client.get("/api/metrics").json()
    assert m["conversations"] == 2
    assert m["messages"] == 2
    assert m["queue"]["pending"] == 2
    assert m["suggestion_coverage"] == 0.0


def test_coverage_after_manual_suggest(client: TestClient):
    r = post_inbound(client, customer_id="met-cov", text="Сколько стоит?")
    conv_id = r.json()["conversation_id"]
    suggest_for_conversation(conv_id)
    m = collect_metrics()
    assert m["suggestions_total"] >= 1
    assert m["conversations_with_suggestion"] >= 1
    assert m["suggestion_coverage"] > 0
    assert m["suggestion_latency_sec"]["samples"] >= 1
    assert m["suggestion_latency_sec"]["avg"] is not None


def test_latency_after_worker(client: TestClient):
    post_inbound(client, customer_id="met-lat", text="Доставка?")
    assert process_batch() == 1
    m = collect_metrics()
    assert m["queue"]["done"] >= 1
    assert m["suggestion_latency_sec"]["samples"] >= 1
    assert m["suggestion_latency_sec"]["min"] is not None
    assert m["suggestion_latency_sec"]["max"] is not None


def test_pipeline_counts(client: TestClient):
    r1 = post_inbound(client, customer_id="met-p1", text="a")
    r2 = post_inbound(client, customer_id="met-p2", text="b")
    set_pipeline_stage(r1.json()["conversation_id"], "offer")
    set_pipeline_stage(r2.json()["conversation_id"], "won")
    m = collect_metrics()
    assert m["pipeline"].get("offer", 0) >= 1
    assert m["pipeline"].get("won", 0) >= 1


def test_partial_coverage(client: TestClient):
    r = post_inbound(client, customer_id="met-part-a", text="цена")
    post_inbound(client, customer_id="met-part-b", text="другое")
    suggest_for_conversation(r.json()["conversation_id"])
    m = collect_metrics()
    assert m["conversations"] == 2
    assert m["conversations_with_suggestion"] == 1
    assert m["suggestion_coverage"] == 0.5
