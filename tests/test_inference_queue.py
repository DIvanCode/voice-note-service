import asyncio
from threading import Event

import pytest

from bot.services.inference_queue import InferenceQueue


@pytest.mark.asyncio
async def test_cancelled_caller_does_not_release_inference_slot_early():
    queue = InferenceQueue()
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    calls = []

    def first():
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=5)
        calls.append("first")

    task = asyncio.create_task(queue.run(first))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        second = asyncio.create_task(queue.run(lambda: calls.append("second")))
        third = asyncio.create_task(queue.run(lambda: calls.append("third")))
        await asyncio.sleep(0)
        assert not second.done()
        assert not third.done()
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(second, third), timeout=5)
    assert calls == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_failed_inference_releases_slot():
    queue = InferenceQueue()

    def fail():
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        await queue.run(fail)
    assert await asyncio.wait_for(queue.run(lambda: "ok"), timeout=5) == "ok"
