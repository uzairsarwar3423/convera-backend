"""Real-time job stage event publisher and cancellation checker backed by Redis."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Protocol

import redis.asyncio as aioredis

JOB_EVENTS_CHANNEL = "convera:job-events"
CANCEL_KEY_PREFIX = "convera:cancel:"
OUTPUT_CACHE_KEY_PREFIX = "convera:output:v1:bytes:"


class EventPublisher(Protocol):
    """Abstraction for publishing genuine stage updates and checking cancellation."""

    async def publish_stage(
        self,
        job_id: str,
        device_id: str,
        stage: str,
        message: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None: ...

    async def is_cancelled(self, job_id: str) -> bool: ...

    async def close(self) -> None: ...


class RedisEventPublisher:
    """Publishes JSON stage updates to `convera:job-events` over Redis Pub/Sub."""

    def __init__(self, redis_url: str) -> None:
        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        self._bin_redis = aioredis.from_url(redis_url, decode_responses=False)

    async def publish_stage(
        self,
        job_id: str,
        device_id: str,
        stage: str,
        message: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "jobId": job_id,
            "deviceId": device_id,
            "stage": stage,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if message:
            payload["message"] = message
        if extra:
            payload.update(extra)

        await self._redis.publish(JOB_EVENTS_CHANNEL, json.dumps(payload))

    async def is_cancelled(self, job_id: str) -> bool:
        val = await self._redis.get(f"{CANCEL_KEY_PREFIX}{job_id}")
        return val is not None

    async def cache_output_bytes(
        self, job_id: str, data: bytes, ttl_seconds: int = 1800
    ) -> None:
        if not data:
            return
        await self._bin_redis.set(f"{OUTPUT_CACHE_KEY_PREFIX}{job_id}", data, ex=ttl_seconds)

    async def close(self) -> None:
        await self._redis.aclose()
        await self._bin_redis.aclose()

    async def publish_preview_result(
        self,
        *,
        job_id: str,
        reply_key: str,
        manifest_key: str | None,
        manifest: dict[str, Any] | None,
        page_blobs: dict[int, bytes] | None = None,
        reply_payload: dict[str, Any],
        ttl_seconds: int = 3600,
    ) -> None:
        if page_blobs:
            bin_pipe = self._bin_redis.pipeline()
            for page_num, blob in page_blobs.items():
                bin_pipe.set(f"convera:preview:v2:bytes:{job_id}:{page_num}", blob, ex=ttl_seconds)
            await bin_pipe.execute()

        merged_manifest = manifest
        if manifest_key and manifest is not None:
            existing_raw = await self._redis.get(manifest_key)
            if existing_raw:
                try:
                    prev = json.loads(existing_raw)
                    by_num: dict[int, dict[str, Any]] = {
                        int(p["pageNumber"]): p for p in prev.get("pages", [])
                    }
                    for p in manifest.get("pages", []):
                        by_num[int(p["pageNumber"])] = p
                    sorted_pages = [by_num[k] for k in sorted(by_num)]
                    total_pages = max(
                        int(prev.get("totalPages", 0) or 0),
                        int(manifest.get("totalPages", 0) or 0),
                        len(sorted_pages),
                    )
                    max_rendered = sorted_pages[-1]["pageNumber"] if sorted_pages else 0
                    merged_manifest = {
                        "kind": "pages",
                        "pageCount": len(sorted_pages),
                        "totalPages": total_pages,
                        "hasMore": max_rendered < total_pages and bool(manifest.get("hasMore")),
                        "truncated": bool(manifest.get("truncated")),
                        "pages": sorted_pages,
                    }
                    if reply_payload.get("ok") is True:
                        reply_payload = {"ok": True, "manifest": merged_manifest}
                except Exception:
                    merged_manifest = manifest

        pipe = self._redis.pipeline()
        if manifest_key and merged_manifest is not None:
            pipe.set(manifest_key, json.dumps(merged_manifest), ex=ttl_seconds)
        if reply_key:
            pipe.lpush(reply_key, json.dumps(reply_payload))
            pipe.expire(reply_key, 90)
        await pipe.execute()
