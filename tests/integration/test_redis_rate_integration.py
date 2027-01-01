"""The rate limiter's Lua script against a real Redis (fakeredis has no Lua).

Skipped unless ``SPECTRA_CACHE_REDIS`` is set, like the cache test.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid

import pytest

from spectra.infrastructure.redis_rate_adapter import RedisRateAdapter

_REDIS_URL = os.environ.get("SPECTRA_CACHE_REDIS", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _REDIS_URL, reason="set SPECTRA_CACHE_REDIS to run"),
]


@pytest.mark.asyncio
async def test_two_processes_share_one_bucket() -> None:
    tag = f"test-{uuid.uuid4().hex}"
    first = RedisRateAdapter.from_url(_REDIS_URL, rate_per_minute=600, tag=tag)
    second = RedisRateAdapter.from_url(_REDIS_URL, rate_per_minute=600, tag=tag)
    try:
        start = time.monotonic()
        # 10 are free, the other 10 wait for a refill of 10 per second.
        await asyncio.gather(*(limiter.acquire() for limiter in (first, second) for _ in range(10)))
        waited = time.monotonic() - start
    finally:
        await first.aclose()
        await second.aclose()
    assert 0.8 < waited < 5
    assert not first._fallback_active
    assert not second._fallback_active
