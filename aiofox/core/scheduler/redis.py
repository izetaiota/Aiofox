from __future__ import annotations

import time

from typing import TYPE_CHECKING, Any

from aiofox.core.scheduler import Scheduler
from aiofox.queue.redis import aio_priority_queue

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.spider import Spider


class RedisScheduler(Scheduler):
    """Scheduler reading the requests from a Redis queue shared by every worker.

    A worker that dies leaves its in-flight requests behind. The other workers
    (or the next run) put them back into the queue as soon as its heartbeat
    expires, see ``aiofox.queue.redis._queue_async``. A worker whose own work
    is done stays open while other live workers still have requests in flight,
    since those may schedule new ones.
    """

    # the recover pass runs at most this often, unless asked for a decision
    RECOVER_INTERVAL = 10.0

    def __init__(self, _queue_df: Any, spider: Spider, stats: Any, dupefilter: Any | None = None,
                 inflight_timeout: float = 600.0) -> None:
        super().__init__(_queue_df, spider, stats, dupefilter)
        self.inflight_timeout = float(inflight_timeout)
        self._last_recover = float('-inf')

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> RedisScheduler:
        settings = crawler.settings
        redis_tcp = settings.get('REDIS_URI') or settings.get('REDIS_TCP')
        queue_key = settings.get('QUEUE_KEY') % {'spider': crawler.spider.name}
        return cls(_queue_df=aio_priority_queue(queue_key, redis_tcp, crawler.spider,
                                                worker_ttl=settings.getfloat('REDIS_WORKER_TTL', 30)),
                   spider=crawler.spider, stats=crawler.stats,
                   dupefilter=cls.dupefilter_from_crawler(crawler),
                   inflight_timeout=settings.getfloat('REDIS_INFLIGHT_TIMEOUT', 600))

    async def heartbeat(self) -> None:
        """Called by the engine on every heartbeat."""
        await self.recover()

    async def recover(self, force: bool = False) -> None:
        """Refresh this worker's heartbeat, and give the in-flight requests of
        dead (or stuck) workers back to the queue.

        The recover pass itself runs at most every ``RECOVER_INTERVAL`` seconds,
        unless *force* is set (when the scheduler is asked whether the spider
        is done, the answer must not rest on a ten seconds old picture).
        """
        try:
            await self.queue.heartbeat()
        except Exception as exc:
            # best effort: a Redis outage must not take the worker down
            self._warn_unavailable(exc)
            return
        now = time.monotonic()
        if not force and now - self._last_recover < self.RECOVER_INTERVAL:
            return
        self._last_recover = now
        try:
            recovered = await self.queue.recover(self.inflight_timeout)
        except Exception as exc:
            self._warn_unavailable(exc)
            return
        if recovered:
            if self.stats:
                self.stats.inc_value('scheduler/inflight/recovered', count=recovered, spider=self.spider)
            self.logger.warning(
                "Put {recovered} request(s) of {key} back into the queue: taken by a dead or "
                "stuck worker and never acknowledged",
                **{'recovered': recovered, 'key': self.queue.key},
                extra={'spider': self.spider})

    def _warn_unavailable(self, exc: Exception) -> None:
        self.logger.warning("Could not reach Redis for the queue {key}: {exc}",
                            **{'key': self.queue.key, 'exc': exc}, extra={'spider': self.spider})

    async def has_pending_requests(self) -> bool:
        """Whether more work can still come: requests waiting in the queue, or
        in the hands of another worker that is alive."""
        await self.recover(force=True)
        if await self.queue.qsize() > 0:
            return True
        return await self.queue.others_inflight_size() > 0

    async def close(self, slot: Any) -> None:
        await self._unregister()
        await super().close(slot)

    async def _unregister(self) -> None:
        """Tell the other workers that nothing is in flight here any more.

        The requests still in flight go back into the queue by ``close``; a
        worker still registered would keep the others waiting for nothing.
        """
        try:
            await self.queue.unregister()
        except Exception as exc:
            self._warn_unavailable(exc)
