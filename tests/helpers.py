"""Small helpers shared across test modules."""
from __future__ import annotations

from fastapi.testclient import TestClient

HOOK = "test-token"


def post_inbound(
    client: TestClient,
    *,
    channel="vk",
    customer_id="u1",
    text="Привет",
    external_id=None,
    headers=None,
):
    payload = {"channel": channel, "customer_id": customer_id, "text": text}
    if external_id is not None:
        payload["external_id"] = external_id
    return client.post(
        "/hooks/inbound-message",
        headers=headers or {"X-Hook-Token": HOOK},
        json=payload,
    )
