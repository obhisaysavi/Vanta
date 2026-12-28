"""
Real-Time Job Event Bus for Vanta RaaS SSE Streaming.

Publishes structured progress events (`stage.changed`, `plan.ready`,
`subagent.dispatched`, `subagent.completed`, `gap.analyzed`, `audit.completed`,
`cost.updated`, `report.completed`) to:
1. Redis Pub/Sub channel `vanta:events:{job_id}` (for multi-process API + ARQ workers).
2. In-process asyncio.Queue subscribers (for single-process / local / unit-test mode).
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self, redis_url: Optional[str] = None):
        self._redis_url = redis_url
        self._local_subs: dict[str, list[asyncio.Queue]] = defaultdict(list)

    def _channel(self, job_id: str) -> str:
        return f"vanta:events:{job_id}"

    async def publish(self, job_id: str, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        envelope = {
            "job_id": job_id,
            "event": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        # 1. Local subscribers (always instant, zero network overhead)
        for q in list(self._local_subs.get(job_id, [])):
            try:
                q.put_nowait(envelope)
            except asyncio.QueueFull:
                pass

        # 2. Redis Pub/Sub (best-effort for multi-process API <-> Worker streaming)
        if self._redis_url:
            try:
                import redis.asyncio as aioredis
                client = aioredis.from_url(self._redis_url, decode_responses=True)
                try:
                    await client.publish(self._channel(job_id), json.dumps(envelope))
                finally:
                    await client.aclose()
            except Exception as exc:
                logger.debug("Redis Pub/Sub publish skipped for %s: %s", job_id, exc)

        return envelope

    async def subscribe_local(self, job_id: str, timeout_s: float = 5.0) -> AsyncIterator[dict[str, Any]]:
        """Subscribe to in-process events for a job (used in local dev & tests)."""
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._local_subs[job_id].append(q)
        try:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=timeout_s)
                    yield item
                except asyncio.TimeoutError:
                    yield {"job_id": job_id, "event": "heartbeat", "data": {}}
        finally:
            if q in self._local_subs.get(job_id, []):
                self._local_subs[job_id].remove(q)


_default_bus: Optional[EventBus] = None


def get_event_bus() -> EventBus:
    global _default_bus
    if _default_bus is None:
        redis_url = None
        try:
            from core.config import settings
            redis_url = settings.redis_url
        except Exception:
            pass
        _default_bus = EventBus(redis_url=redis_url)
    return _default_bus


async def publish_job_event(job_id: Optional[str], event_type: str, data: dict[str, Any]) -> None:
    """Safe fire-and-forget helper for engine & worker instrumentation."""
    if not job_id:
        return
    try:
        await get_event_bus().publish(job_id, event_type, data)
    except Exception as exc:
        logger.debug("EventBus publish error (%s): %s", event_type, exc)
