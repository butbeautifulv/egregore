"""Unit tests for MinimalReact HITL checkpoint store (MSP §87)."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from cys_core.runtime.react_hitl_checkpoint import (
    InMemoryReactHitlCheckpoint,
    RedisReactHitlCheckpoint,
    checkpoint_key,
    deserialize_messages,
    serialize_messages,
)


@pytest.mark.unit
def test_inmemory_round_trip_and_clear():
    store = InMemoryReactHitlCheckpoint()
    payload = {"pause_kind": "persona", "messages": [], "pending_call": {"name": "t"}}
    store.save("s1", payload)
    loaded = store.load("s1")
    assert loaded == payload
    store.clear("s1")
    assert store.load("s1") is None


@pytest.mark.unit
def test_message_serde_preserves_tool_calls():
    messages = [
        HumanMessage(content="hi"),
        AIMessage(content="", tool_calls=[{"name": "python_sandbox", "args": {"code": "1"}, "id": "c1"}]),
    ]
    raw = serialize_messages(messages)
    restored = deserialize_messages(raw)
    assert restored[0].content == "hi"
    assert restored[1].tool_calls[0]["name"] == "python_sandbox"
    assert restored[1].tool_calls[0]["id"] == "c1"


@pytest.mark.unit
def test_redis_checkpoint_round_trip_or_skip():
    try:
        store = RedisReactHitlCheckpoint(ttl_seconds=60)
        store._get_client().ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"redis unavailable: {exc}")

    sid = "react-hitl-unit-test"
    store.clear(sid)
    payload = {"pause_kind": "gateway", "approval_token": "tok", "messages": []}
    store.save(sid, payload)
    assert store.load(sid) == payload
    assert checkpoint_key(sid).startswith("react_hitl:")
    store.clear(sid)
    assert store.load(sid) is None
