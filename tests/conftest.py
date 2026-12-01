"""Shared fixtures for messenger-inbox-llm-demo tests."""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("HOOK_TOKEN", "test-token")

from inbox_demo.api import app  # noqa: E402
from inbox_demo.db import init_db  # noqa: E402

from tests.helpers import HOOK  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("DEMO_DB_PATH", str(db))
    monkeypatch.setenv("HOOK_TOKEN", HOOK)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth_headers():
    return {"X-Hook-Token": HOOK}
