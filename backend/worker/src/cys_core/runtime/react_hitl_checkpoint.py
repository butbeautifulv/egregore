"""MinimalReact HITL pause checkpoint (MSP §87 / MICROSERVICES_SPLIT_PLAN §1.2).

Subprocess agent-runtime children cannot keep in-process message state across
pause → resume. Persist a JSON blob keyed by session_id (Redis in prod;
InMemory for unit tests).
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol, runtime_checkable

from langchain_core.messages import messages_from_dict, messages_to_dict

_KEY_PREFIX = "react_hitl:"
_DEFAULT_TTL_SECONDS = 3600


def redis_url_from_env() -> str:
    if url := (os.environ.get("REDIS_URL") or "").strip():
        return url
    host = os.environ.get("REDIS_HOST", "localhost")
    port = os.environ.get("REDIS_PORT", "6379")
    password = os.environ.get("REDIS_PASSWORD", "password")
    db = os.environ.get("REDIS_DB", "0")
    return f"redis://:{password}@{host}:{port}/{db}"


def ttl_seconds_from_env() -> int:
    raw = (os.environ.get("WORKER_JOB_TIMEOUT") or "").strip()
    if raw:
        try:
            return max(60, int(float(raw)))
        except ValueError:
            pass
    return _DEFAULT_TTL_SECONDS


def checkpoint_key(session_id: str) -> str:
    return f"{_KEY_PREFIX}{session_id}"


def serialize_messages(messages: list[Any]) -> list[dict[str, Any]]:
    return messages_to_dict(messages)


def deserialize_messages(raw: list[dict[str, Any]]) -> list[Any]:
    return list(messages_from_dict(raw))


@runtime_checkable
class ReactHitlCheckpoint(Protocol):
    def save(self, session_id: str, payload: dict[str, Any]) -> None: ...

    def load(self, session_id: str) -> dict[str, Any] | None: ...

    def clear(self, session_id: str) -> None: ...


class InMemoryReactHitlCheckpoint:
    """Process-local store for unit tests."""

    def __init__(self) -> None:
        self._store: dict[str, dict[str, Any]] = {}

    def save(self, session_id: str, payload: dict[str, Any]) -> None:
        self._store[session_id] = dict(payload)

    def load(self, session_id: str) -> dict[str, Any] | None:
        blob = self._store.get(session_id)
        return dict(blob) if blob is not None else None

    def clear(self, session_id: str) -> None:
        self._store.pop(session_id, None)


class RedisReactHitlCheckpoint:
    """Redis-backed checkpoint for dispatcher-split / subprocess resume."""

    def __init__(
        self,
        redis_url: str | None = None,
        *,
        ttl_seconds: int | None = None,
        client: Any | None = None,
    ) -> None:
        self._redis_url = redis_url or redis_url_from_env()
        self._ttl = ttl_seconds if ttl_seconds is not None else ttl_seconds_from_env()
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        from cys_core.infrastructure.redis_client import ResilientRedisClient

        self._client = ResilientRedisClient(self._redis_url, strict=True).client
        return self._client

    def save(self, session_id: str, payload: dict[str, Any]) -> None:
        key = checkpoint_key(session_id)
        self._get_client().set(key, json.dumps(payload, ensure_ascii=False, default=str), ex=self._ttl)

    def load(self, session_id: str) -> dict[str, Any] | None:
        raw = self._get_client().get(checkpoint_key(session_id))
        if raw is None:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None

    def clear(self, session_id: str) -> None:
        self._get_client().delete(checkpoint_key(session_id))


def default_react_hitl_checkpoint() -> ReactHitlCheckpoint:
    """Production default: Redis. Tests inject InMemoryReactHitlCheckpoint."""
    return RedisReactHitlCheckpoint()
