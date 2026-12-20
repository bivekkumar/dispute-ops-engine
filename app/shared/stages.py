"""Lets email threads overlap: one thread is parsed while another is being extracted.

    Parsing:    [thread 1][thread 2][thread 3]
    Extractor:            [thread 1][thread 2][thread 3]
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any


class Stages:
    """One turn for parsing and one for the extractor, shared by the threads of a batch.

    A lock lets one thread in at a time; the others wait their turn.
    """

    def __init__(self) -> None:
        """Both start free."""
        self.parsing = asyncio.Lock()
        self.extractor = asyncio.Lock()


async def together(jobs: list[Coroutine[Any, Any, Any]]) -> list[Any]:
    """Run jobs at the same time and return their answers in order.

    If one fails, the others are stopped before the error is passed on.
    """
    tasks = [asyncio.create_task(job) for job in jobs]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
