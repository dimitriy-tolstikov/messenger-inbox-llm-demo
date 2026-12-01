"""Seed fixture loading and --no-enqueue behaviour."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from inbox_demo.db import session
from inbox_demo.message_queue import count_pending
from inbox_demo.seed import DEFAULT_FIXTURE, load_fixture, seed_dialogs


def test_load_fixture_default():
    dialogs = load_fixture(DEFAULT_FIXTURE)
    assert isinstance(dialogs, list)
    assert len(dialogs) >= 4
    assert "channel" in dialogs[0]
    assert "messages" in dialogs[0]


def test_load_fixture_rejects_non_array(tmp_path: Path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"not": "list"}), encoding="utf-8")
    try:
        load_fixture(bad)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "array" in str(exc)


def test_seed_creates_dialogs_and_messages(client: TestClient):
    summary = seed_dialogs()
    assert summary["dialogs"] >= 4
    assert summary["messages"] >= 4
    assert summary["enqueue"] is True
    assert Path(summary["fixture"]).name == "sample_dialogs.json"
    listed = client.get("/api/conversations").json()
    assert listed["total"] >= 4
    assert count_pending() >= 1


def test_seed_no_enqueue(client: TestClient):
    summary = seed_dialogs(enqueue=False)
    assert summary["enqueue"] is False
    assert summary["dialogs"] >= 4
    assert summary["messages"] >= 4
    assert count_pending() == 0
    with session() as c:
        n = c.execute("SELECT COUNT(*) FROM messages WHERE direction = 'inbound'").fetchone()[0]
    assert int(n) >= 1


def test_seed_custom_fixture(client: TestClient, tmp_path: Path):
    fixture = tmp_path / "tiny.json"
    fixture.write_text(
        json.dumps(
            [
                {
                    "channel": "vk",
                    "customer_id": "seed-tiny",
                    "pipeline_stage": "new",
                    "messages": [
                        {"direction": "inbound", "external_id": "t-1", "text": "Привет"},
                        {"direction": "outbound", "text": "Здравствуйте!"},
                    ],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    summary = seed_dialogs(fixture, enqueue=True)
    assert summary["dialogs"] == 1
    assert summary["messages"] == 2
    convs = client.get("/api/conversations").json()
    assert any(i["customer_id"] == "seed-tiny" for i in convs["items"])
