"""Live Redis Pub/Sub, cancellation flag, and BullMQ Worker integration tests."""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
import redis.asyncio as aioredis
from bullmq import Queue, Worker

from convera_engine.core.events import CANCEL_KEY_PREFIX, JOB_EVENTS_CHANNEL, RedisEventPublisher

REDIS_URL = os.getenv("TEST_REDIS_URL", "")


@pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL not configured")
async def test_redis_pubsub_and_cancellation_flag() -> None:
    publisher = RedisEventPublisher(REDIS_URL)
    sub_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    pubsub = sub_client.pubsub()
    await pubsub.subscribe(JOB_EVENTS_CHANNEL)

    job_id = f"job-{uuid.uuid4().hex[:12]}"
    try:
        # Drain subscription confirmation message
        await pubsub.get_message(ignore_subscribe_messages=False, timeout=2.0)

        await publisher.publish_stage(job_id, "dev-1", "preparing", "Starting test...")
        msg = None
        for _ in range(10):
            candidate = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if candidate and candidate.get("type") == "message":
                msg = json.loads(candidate["data"])
                break

        assert msg is not None
        assert msg["jobId"] == job_id
        assert msg["stage"] == "preparing"

        assert await publisher.is_cancelled(job_id) is False
        await sub_client.set(f"{CANCEL_KEY_PREFIX}{job_id}", "1", ex=30)
        assert await publisher.is_cancelled(job_id) is True
    finally:
        await sub_client.delete(f"{CANCEL_KEY_PREFIX}{job_id}")
        await pubsub.unsubscribe(JOB_EVENTS_CHANNEL)
        await pubsub.aclose()
        await sub_client.aclose()
        await publisher.close()


@pytest.mark.skipif(not REDIS_URL, reason="TEST_REDIS_URL not configured")
async def test_bullmq_python_queue_and_worker_roundtrip() -> None:
    queue_name = f"test:phase4:{uuid.uuid4().hex[:8]}"
    queue = Queue(queue_name, {"connection": REDIS_URL})
    done_event = asyncio.Event()
    received_payload: dict[str, object] = {}

    async def handler(job, _token):
        received_payload.update(job.data or {})
        done_event.set()
        return {"ok": True}

    worker = Worker(queue_name, handler, {"connection": REDIS_URL, "concurrency": 1})
    try:
        await queue.add("smoke", {"jobId": "job-bullmq-01", "toolId": "split-pdf"})
        await asyncio.wait_for(done_event.wait(), timeout=10.0)
        assert received_payload["jobId"] == "job-bullmq-01"
    finally:
        await worker.close()
        await queue.close()
