from __future__ import annotations

import time

from typing import TYPE_CHECKING, Any

from aiofox.core.scheduler import UNENCODEABLE, Scheduler
from aiofox.dupefilters import MemoryDupeFilter
from aiofox.exceptions import UsageError
from aiofox.queue.redis import aio_priority_queue, create_redis_client
from aiofox.queue.redis._queue_async import PriorityQueue, STARTS_SUFFIX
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

    Every worker runs ``start_requests()``, and the duplicate filter leaves
    those requests alone (a later run has to crawl its start pages again). So
    the workers keep in Redis which start requests of the crawl were taken
    already: the first worker to get to one puts it into the queue, the others
    leave it to that one. What was taken is forgotten when the crawl is over,
    and expires with the last heartbeat when every worker dies.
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
        # how many start requests this worker left to the worker that took them first
        self.skipped_starts = 0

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
        await self._release_starts(slot)
        await super().close(slot)

    async def _release_starts(self, slot: Any) -> None:
        """A crawl that is over leaves its start requests to the next one.

        Over is: finished (a crawl stopped on the way keeps them taken, so that
        the workers which take it up do not ask for its start pages again) and
        served by nobody any more, this worker having just left. Workers that
        die leave what they took to expire with their heartbeat.
        """
        if getattr(slot, 'close_reason', None) not in (None, 'finished'):
            return
        try:
            # a crawl split in shards: every queue of it; else the one queue this worker serves
            for queue in getattr(self, 'queues', None) or [self.queue]:
                if await queue.live_workers_size() > 0:
                    return
            await self.queue.release_starts()
        except Exception as exc:
            # best effort: the taken start requests expire by themselves
            self._warn_unavailable(exc)

    async def enqueue_start_request(self, request: Request) -> None:
        # every worker of the crawl runs start_requests(), and the duplicate filter does not see
        # these (dont_filter): the first worker to get to one puts it into the queue, the others
        # leave it to that one, or the start page would be fetched once per late worker
        if await self._is_duplicate(request):
            return
        try:
            # into the queue and taken for the crawl in one step on the server: a worker that
            # dies on the way cannot leave the request taken and missing from the queue
            pushed = await self.queue_for(request).push_start(request)
        except UNENCODEABLE as exc:
            # counted the way any request the queue cannot encode is
            if self.stats:
                self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)
            self._say_dropped(request, exc)
            return
        if not pushed:
            self.skipped_starts += 1
            if self.stats:
                self.stats.inc_value('scheduler/start_requests/skipped', spider=self.spider)
            return
        if self.stats:
            self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)

    async def open(self, start_requests: Any) -> None:
        await super().open(start_requests)
        if self.skipped_starts:
            self.logger.info(
                "Left {count} start request(s) of {spider} to the worker that took them first",
                **{'count': self.skipped_starts, 'spider': self.spider.name}, extra={'spider': self.spider})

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

    The start requests of the crawl are taken once for all the shards, whichever
    queue they go to: a node that starts while another is alive does not ask for
    them again.
    """

    def __init__(self, queues: list[Any], shard: int, spider: Spider, stats: Any, dupefilter: Any | None = None,
                 inflight_timeout: float = 600.0, key: str | None = None, by: str = 'domain') -> None:
        super().__init__(queues[shard], spider, stats, dupefilter, inflight_timeout, key)
        self.queues = list(queues)
        # the start requests the crawl took are kept under one key for all the shards
        self.starts_key = f'{self.key}{STARTS_SUFFIX}'
        for queue in self.queues:
            queue.starts_key = self.starts_key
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
