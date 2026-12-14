from __future__ import annotations

import heapq
from typing import TYPE_CHECKING, Any

from aiofox.queue import BaseQueue

if TYPE_CHECKING:
    from aiofox.spider import Spider


class PriorityQueue(BaseQueue):

    def __init__(self, server: Any, spider: Spider | None, serializer: str = "pickle") -> None:
        super().__init__(server, spider)
        self.serializer = self.__compat__[serializer]
        self._heap: list[tuple[float, int, Any]] = []
        self._seq = 0

    @staticmethod
    def _score(request: Any) -> float:
        """Heap key for *request*: higher priority pops first."""
        priority = getattr(request, 'priority', None)
        if priority is None and isinstance(request, dict):
            priority = request.get('priority', 0)
        return -float(priority or 0)

    def _push_encoded(self, data: Any, score: float = 0.0) -> None:
        self._seq += 1
        heapq.heappush(self._heap, (score, self._seq, data))

    def qsize(self) -> int:
        """Return the length of the queue"""
        return len(self._heap)

    async def push(self, request: Any) -> None:
        data = self._encode_request(request)
        self._push_encoded(data, self._score(request))

    async def pop(self, timeout: int = 0, count: int = 0) -> list:
        limit = max(int(count or 1), 1)
        items: list[Any] = []
        while self._heap and len(items) < limit:
            _, _, data = heapq.heappop(self._heap)
            items.append(self._decode_request(data))
        return items

    def peek_all(self) -> list:
        """Every queued item, encoded, in the order ``pop`` returns them."""
        return [entry[2] for entry in sorted(self._heap)]

    def extend(self, items: list[bytes]) -> None:
        """Add encoded items (as returned by :meth:`peek_all`) to the queue."""
        for item in items:
            try:
                score = self._score(self._decode_request(item))
            except Exception:
                score = 0.0
            self._push_encoded(item, score)


def memory_queue(spider: Spider) -> PriorityQueue:
    """Create an in-memory priority queue for *spider*."""
    return PriorityQueue(server=None, spider=spider)


spider_queue = memory_queue
