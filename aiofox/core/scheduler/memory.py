from __future__ import annotations

import asyncio
import threading
import time

from typing import TYPE_CHECKING, Any

from aiofox.core.scheduler import Scheduler
from aiofox.libs.job import JobDir
from aiofox.queue.memory import memory_queue

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.spider import Spider


class MemoryScheduler(Scheduler):
    """Scheduler keeping the queue and the fingerprints in process memory.

    With ``JOBDIR`` set, both are regularly saved to that directory and read
    back by the next run, which resumes the crawl where the previous one
    stopped instead of starting over.
    """

    def __init__(self, _queue_df: Any, spider: Spider, stats: Any, dupefilter: Any | None = None,
                 jobdir: str | None = None, save_interval: float = 30.0) -> None:
        super().__init__(_queue_df, spider, stats, dupefilter)
        self.job: Any = JobDir(jobdir) if jobdir else None
        self.save_interval = float(save_interval)
        self._last_save = float('-inf')
        # set once the crawl ran to completion: nothing is written after that
        self._finished = False
        # serializes the snapshots written from a worker thread with the final clear()
        self._write_lock = threading.Lock()

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> MemoryScheduler:
        return cls(_queue_df=memory_queue(crawler.spider), stats=crawler.stats, spider=crawler.spider,
                   dupefilter=cls.dupefilter_from_crawler(crawler),
                   jobdir=crawler.settings.get('JOBDIR'),
                   save_interval=crawler.settings.getfloat('JOBDIR_SAVE_INTERVAL', 30))

    async def restore(self) -> bool:
        if self.job is None:
            return False
        state = await asyncio.to_thread(self.job.load)
        if state is None:
            return False
        load_fingerprints = getattr(self.dupefilter, 'load_fingerprints', None)
        fingerprints = list(state.get('fingerprints') or ())
        if load_fingerprints is not None:
            load_fingerprints(fingerprints)
        # an item saved by another version of the spider may not decode any more
        items = [item for item in state.get('requests') or () if self._is_decodable(item)]
        self.queue.extend(items)
        self.logger.info(
            "Resuming crawl from {jobdir}: {requests} pending request(s), {seen} seen request(s)",
            **{'jobdir': str(self.job.path), 'requests': len(items), 'seen': len(fingerprints)},
            extra={'spider': self.spider})
        return True

    def _is_decodable(self, item: bytes) -> bool:
        try:
            self.queue._decode_request(item)
        except Exception:
            self.logger.warning(
                "Dropping a saved request of {jobdir} that cannot be decoded: {item!r}",
                **{'jobdir': str(self.job.path), 'item': item}, extra={'spider': self.spider})
            return False
        return True

    def _encode(self, request: Request) -> bytes | None:
        """Encode *request* for the state file, or ``None`` when it cannot be."""
        try:
            return self.queue._encode_request(request)
        except Exception as exc:
            # e.g. a callback that is not a method of the spider
            self.logger.warning(
                "Cannot save request {request} to {jobdir}, it will not be resumed: {exc}",
                **{'request': request, 'jobdir': str(self.job.path), 'exc': exc},
                extra={'spider': self.spider})
            return None

    def _write_state(self, state: dict[str, Any]) -> None:
        """Write *state* to the job directory. Runs in a worker thread."""
        with self._write_lock:
            # a snapshot started before the crawl finished must not bring the state back
            if not self._finished:
                self.job.save(state)

    async def persist(self, slot: Any, reason: str | None = None, force: bool = False) -> None:
        if self.job is None or self._finished:
            return
        if reason == 'finished':
            # the crawl ran to completion: there is nothing left to resume
            with self._write_lock:
                self._finished = True
                self.job.clear()
            return
        now = time.monotonic()
        if not force and now - self._last_save < self.save_interval:
            return
        self._last_save = now
        inprogress = [self._encode(request) for request in getattr(slot, 'inprogress', None) or ()]
        fingerprints = getattr(self.dupefilter, 'fingerprints', None)
        state = {
            'requests': self.queue.peek_all() + [item for item in inprogress if item is not None],
            'fingerprints': sorted(fingerprints) if fingerprints is not None else [],
            'saved': time.time(),
        }
        await asyncio.to_thread(self._write_state, state)
