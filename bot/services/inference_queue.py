from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TypeVar


Result = TypeVar("Result")


class InferenceQueue:
    """Run one synchronous inference at a time, in order of arrival."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def run(self, infer: Callable[[], Result]) -> Result:
        await self._lock.acquire()
        worker = asyncio.create_task(asyncio.to_thread(infer))
        worker.add_done_callback(self._finish)
        # If the caller is cancelled, the thread still owns the slot until it exits.
        return await asyncio.shield(worker)

    def _finish(self, worker: asyncio.Task[Result]) -> None:
        self._lock.release()
        if not worker.cancelled():
            worker.exception()
