from __future__ import annotations

import time

from typing import TYPE_CHECKING, Any

from aiofox.core.scheduler import Scheduler
from aiofox.dupefilters import MemoryDupeFilter
from aiofox.exceptions import UsageError
from aiofox.queue.redis import aio_priority_queue, create_redis_client
from aiofox.queue.redis._queue_async import PriorityQueue
from aiofox.queue.shards import SHARD_BY, shard_of, shard_queue_key

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request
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
                 inflight_timeout: float = 600.0, key: str | None = None) -> None:
        super().__init__(_queue_df, spider, stats, dupefilter)
        self.inflight_timeout = float(inflight_timeout)
        self._last_recover = float('-inf')
        # what the crawl's queues are called in what is said of them
        self.key = key or getattr(self.queue, 'key', '')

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
        recovered = await self._recover_everywhere()
        if recovered:
            if self.stats:
                self.stats.inc_value('scheduler/inflight/recovered', count=recovered, spider=self.spider)
            self.logger.warning(
                "Put {recovered} request(s) of {key} back into the queue: taken by a dead or "
                "stuck worker and never acknowledged",
                **{'recovered': recovered, 'key': self.key},
                extra={'spider': self.spider})

    async def _recover_everywhere(self) -> int:
        """Run the recover pass wherever this crawl keeps requests in flight;
        how many it gave back."""
        try:
            return int(await self.queue.recover(self.inflight_timeout) or 0)
        except Exception as exc:
            self._warn_unavailable(exc)
            return 0

    def _warn_unavailable(self, exc: Exception) -> None:
        self.logger.warning("Could not reach Redis for the queue {key}: {exc}",
                            **{'key': self.key, 'exc': exc}, extra={'spider': self.spider})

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


class ShardedRedisScheduler(RedisScheduler):
    """A Redis crawl split in shards: one queue per shard, served by one node each.

    ``SHARD_COUNT`` queues are kept in Redis, ``<QUEUE_KEY>:<shard>``, and this
    node takes requests out of the one named by ``SHARD_ID`` only. Every request
    any node finds goes to the queue of its shard, which every node finds from
    the request alone (``aiofox.queue.shards``): nothing is asked of the other
    nodes, and the duplicate filter is one for the whole crawl, as without shards.

    The node is done when its own queue is empty and no other shard that a live
    node serves has requests waiting or in flight, since those may schedule
    more. What waits in the queue of a shard nobody serves stays there for its
    next start; what a dead node left in flight goes back to the queue of its
    shard, by the recover pass of whichever node runs it.
    """

    def __init__(self, queues: list[Any], shard: int, spider: Spider, stats: Any, dupefilter: Any | None = None,
                 inflight_timeout: float = 600.0, key: str | None = None, by: str = 'domain') -> None:
        super().__init__(queues[shard], spider, stats, dupefilter, inflight_timeout, key)
        self.queues = list(queues)
        self.shard = shard
        self.shard_by = by

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> ShardedRedisScheduler:
        settings = crawler.settings
        count = settings.getint('SHARD_COUNT', 1)
        by = settings.get('SHARD_BY', 'domain')
        given = settings.get('SHARD_ID')
        if count < 1:
            raise UsageError(f'SHARD_COUNT must be at least 1, not {count}')
        if by not in SHARD_BY:
            raise UsageError(f'SHARD_BY must be one of {", ".join(repr(choice) for choice in SHARD_BY)}, not {by!r}')
        if given is None:
            if count > 1:
                raise UsageError(f'SHARD_ID is not set: each node of a crawl in {count} shards is given '
                                 f'its own, -s SHARD_ID=<0..{count - 1}>')
            shard = 0
        else:
            try:
                shard = int(given)
            except (TypeError, ValueError):
                raise UsageError(f'SHARD_ID must be a number from 0 to {count - 1}, not {given!r}')
            if not 0 <= shard < count:
                raise UsageError(f'SHARD_ID must be from 0 to {count - 1}, not {shard}')

        redis_tcp = settings.get('REDIS_URI') or settings.get('REDIS_TCP')
        key = settings.get('QUEUE_KEY') % {'spider': crawler.spider.name}
        worker_ttl = settings.getfloat('REDIS_WORKER_TTL', 30)
        # every queue of the crawl on one client
        server = create_redis_client(redis_tcp)
        queues = [PriorityQueue(server=server, spider=crawler.spider, serializer='json', worker_ttl=worker_ttl,
                                key=shard_queue_key(key, number, count))
                  for number in range(count)]
        scheduler = cls(queues, shard, spider=crawler.spider, stats=crawler.stats, key=key, by=by,
                        dupefilter=cls.dupefilter_from_crawler(crawler),
                        inflight_timeout=settings.getfloat('REDIS_INFLIGHT_TIMEOUT', 600))
        if isinstance(scheduler.dupefilter, MemoryDupeFilter):
            scheduler.logger.warning(
                "The memory dupefilter is not shared: a page that two nodes find is fetched twice. "
                "Set DUPEFILTER_CLASS to 'aiofox.dupefilters.RedisDupeFilter' for a crawl in shards",
                extra={'spider': crawler.spider})
        return scheduler

    def queue_for(self, request: Request) -> Any:
        """The queue of the shard *request* belongs to, as every node finds it."""
        return self.queues[shard_of(request, len(self.queues), self.shard_by)]

    async def open(self, start_requests: Any) -> None:
        await super().open(start_requests)
        if len(self.queues) > 1:
            self.logger.info(
                "Shard {shard} of {count} for {spider}: taking requests out of {key}, "
                "requests go to a shard by {by}",
                **{'shard': self.shard, 'count': len(self.queues), 'spider': self.spider.name,
                   'key': self.queue.key, 'by': self.shard_by},
                extra={'spider': self.spider})

    async def _recover_everywhere(self) -> int:
        """Run the recover pass on every shard of the crawl: a dead node's
        requests go back to the queue of their own shard, whoever finds them."""
        recovered = 0
        for queue in self.queues:
            try:
                recovered += int(await queue.recover(self.inflight_timeout) or 0)
            except Exception as exc:
                self._warn_unavailable(exc)
                break
        return recovered

    async def has_pending_requests(self) -> bool:
        """Whether more work can still come: requests in this shard's queue, or
        in the queue or in the hands of a node serving another shard."""
        await self.recover(force=True)
        if await self.queue.qsize() > 0:
            return True
        for shard, queue in enumerate(self.queues):
            if shard == self.shard:
                continue
            # a shard nobody serves holds nobody up: its queue waits for the next start
            if await queue.live_workers_size() == 0:
                continue
            if await queue.qsize() > 0 or await queue.inflight_size() > 0:
                return True
        return False
