# SPDX-License-Identifier: AGPL-3.0-or-later
"""Priority admission for gateway requests.

Each upstream model server gets a number of concurrent slots. When all are taken, waiting requests are admitted
by priority, then arrival order:

  P0  inline autocomplete (fill-in-the-middle)
  P1  interactive chat from an IDE or coding agent
  P2  coding agents running on their own (Virelo agent sessions)
  P3  background work (research, indexing, evaluations)

Image and video generation never pass through here: they run on the media GPU with their own queues, so they
cannot hold up completions. A request waits at most its priority's timeout, then gets 503 with Retry-After
(back-pressure instead of an unbounded queue). One user may hold at most `per_user` slots of an upstream, so a
single busy client cannot starve everyone else.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

WAIT_S = {0: 2.0, 1: 60.0, 2: 120.0, 3: 300.0}


class Busy(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("busy")
        self.retry_after = retry_after


@dataclass(order=True)
class _Waiter:
    priority: int
    seq: int
    user: str = field(compare=False)
    fut: asyncio.Future = field(compare=False)


class PriorityLimiter:
    def __init__(self, slots: int, per_user: int) -> None:
        self.slots = max(1, slots)
        self.per_user = max(1, per_user)
        self.active = 0
        self.by_user: dict[str, int] = defaultdict(int)
        self.queue: list[_Waiter] = []
        self._seq = itertools.count()

    def _can_run(self, user: str) -> bool:
        return self.active < self.slots and self.by_user[user] < self.per_user

    def _take(self, user: str) -> None:
        self.active += 1
        self.by_user[user] += 1

    def _wake(self) -> None:
        """Admit waiters in priority order; a waiter whose user is at their cap lets later ones go first."""
        if not self.queue:
            return
        held = []
        while self.queue and self.active < self.slots:
            w = heapq.heappop(self.queue)
            if w.fut.done():
                continue
            if self.by_user[w.user] >= self.per_user:
                held.append(w)
                continue
            self._take(w.user)
            w.fut.set_result(True)
        for w in held:
            heapq.heappush(self.queue, w)

    def release(self, user: str) -> None:
        self.active -= 1
        self.by_user[user] -= 1
        if self.by_user[user] <= 0:
            self.by_user.pop(user, None)
        self._wake()

    async def acquire(self, user: str, priority: int, timeout: float | None = None) -> float:
        """Wait for a slot; returns seconds waited. Raises Busy when the wait would exceed `timeout`."""
        start = time.monotonic()
        if self._can_run(user) and not any(w.priority <= priority for w in self.queue if not w.fut.done()):
            self._take(user)
            return 0.0
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        heapq.heappush(self.queue, _Waiter(priority, next(self._seq), user, fut))
        self._wake()
        try:
            await asyncio.wait_for(
                asyncio.shield(fut), timeout if timeout is not None else WAIT_S.get(priority, 60)
            )
        except TimeoutError:
            if fut.done() and not fut.cancelled():  # admitted at the last moment
                return time.monotonic() - start
            fut.cancel()
            raise Busy(retry_after=max(1, int(WAIT_S.get(priority, 60) / 4))) from None
        except asyncio.CancelledError:  # the client went away while waiting
            if fut.done() and not fut.cancelled():
                self.release(user)
            else:
                fut.cancel()
            raise
        return time.monotonic() - start

    @asynccontextmanager
    async def slot(self, user: str, priority: int, timeout: float | None = None):
        waited = await self.acquire(user, priority, timeout)
        try:
            yield waited
        finally:
            self.release(user)

    def stats(self) -> dict[str, int]:
        return {
            "slots": self.slots,
            "active": self.active,
            "waiting": sum(1 for w in self.queue if not w.fut.done()),
        }
