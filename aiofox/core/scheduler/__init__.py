from __future__ import annotations

import asyncio
import inspect
import pickle

from typing import TYPE_CHECKING, Any

from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.spider import Spider


async def _resolve(value: Any) -> Any:
    """Return *value*, awaiting it when a hook gave an awaitable instead.

    Dupefilter hooks may be plain methods or coroutines (``RedisDupeFilter``).
    """
    if inspect.isawaitable(value):
        return await value
    return value


# What a queue raises for a request it cannot encode (a meta value that cannot be serialized)
UNENCODEABLE = (TypeError, ValueError, AttributeError, pickle.PickleError)


class Scheduler:
    """Base scheduler: a queue of requests and the dupefilter guarding it.

    A request leaves the queue through :meth:`async_next_request` and is
    ``release``d by the engine once its response (or its download failure) is
    processed. When the spider closes, the requests that were not finished go
    back into the queue, so that a persistent queue can serve them again.
    """

    def __init__(self, _queue_df: Any, spider: Spider, stats: Any, dupefilter: Any | None = None) -> None:
        self.queue = _queue_df
        self.stats = stats
        self.spider = spider
        self.dupefilter = dupefilter
        self.logger = getattr(self, 'logger', None) or _module_logger
        # set by open() when a saved crawl state was restored: the start
        # requests are then skipped, the restored queue replaces them
        self.resumed = False

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Scheduler:
        raise NotImplementedError(
            '{} from_crawler method must define'.format(cls.__class__.__name__))

    @staticmethod
    def dupefilter_from_crawler(crawler: Crawler) -> Any | None:
        """Build the duplicate filter named by ``DUPEFILTER_CLASS``.

        Setting ``DUPEFILTER_CLASS = None`` disables duplicate filtering.
        """
        path = crawler.settings.get('DUPEFILTER_CLASS')
        if not path:
            return None
        dupefilter_cls = crawler.DI.load_object(path)
        return crawler.DI.create_instance(dupefilter_cls, crawler.settings, crawler)

    def queue_for(self, request: Request) -> Any:
        """The queue *request* goes to: the scheduler's own, unless a scheduler
        keeps several and finds the right one from the request."""
        return self.queue

    async def enqueue_request(self, request: Request) -> bool:
        if await self._is_duplicate(request):
            return False
        if self.stats:
            self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)
        try:
            await self.queue_for(request).push(request)
        except UNENCODEABLE as exc:
            self._say_dropped(request, exc)
            return False
        return True

    async def _is_duplicate(self, request: Request) -> bool:
        """Whether the duplicate filter has seen *request* already. It does not
        look at requests that come with ``dont_filter``."""
        if request.dont_filter or self.dupefilter is None \
                or not await _resolve(self.dupefilter.request_seen(request)):
            return False
        if self.stats:
            self.stats.inc_value('dupefilter/filtered', spider=self.spider)
        await _resolve(self.dupefilter.log(request, self.spider))
        return True

    def _say_dropped(self, request: Request, exc: Exception) -> None:
        # a meta value the queue cannot serialize (a lambda, a closure...): one
        # request is lost, which must not take the whole crawl down with it
        self.logger.error(
            "Dropping {request}: the queue cannot encode it ({exc})",
            **{'request': request, 'exc': exc}, extra={'spider': self.spider})
        if self.stats:
            self.stats.inc_value('scheduler/enqueued/error', spider=self.spider)

    async def async_next_request(self, count: int | None = None) -> list[Request]:
        # Use the provided count or get from settings
        if count is None:
            count = getattr(self.spider, 'settings', {}).get('TASK_BEAT_BATCH_SIZE', 100)

        _results = await self.queue.pop(count=count)
        if self.stats and _results:
            self.stats.inc_value('scheduler/dequeued/redis', count=len(_results), spider=self.spider)
        elif not _results:
            # an idle worker is the right moment to take back what a dead worker never finished
            await self.recover()
        return _results

    async def open(self, start_requests: AsyncIterator[Request]) -> None:
        if asyncio.iscoroutine(self.queue):
            self.queue = await self.queue
        if self.dupefilter is not None:
            await _resolve(self.dupefilter.open())
        self.resumed = await self.restore()
        if self.resumed:
            # the saved queue already holds the start requests that were not crawled
            return
        await self.recover()
        async for request in start_requests:
            await self.enqueue_start_request(request)

    async def enqueue_start_request(self, request: Request) -> None:
        """A request of ``start_requests()``: it waits its turn with the others.

        These requests come with ``dont_filter`` (a later run has to crawl its
        start pages again), so the duplicate filter leaves them alone; a
        scheduler whose queue several workers share says which of them puts it in.
        """
        await self.enqueue_request(request)

    async def restore(self) -> bool:
        """Load a saved crawl state into the queue.

        Return ``True`` when the crawl resumes from a saved state.
        """
        return False

    async def release(self, request: Request) -> None:
        """Tell the queue that *request*, taken by :meth:`async_next_request`, is done."""
        finish = getattr(self.queue, 'finish', None)
        if finish is not None:
            await finish(request)

    async def recover(self) -> None:
        """Give the requests a dead worker never released back to the queue."""

    async def heartbeat(self) -> None:
        """Called by the engine on every heartbeat while the spider is open."""

    async def persist(self, slot: Any, reason: str | None = None, force: bool = False) -> None:
        """Write the crawl state to its storage. Only called with a reason (and
        ``force``) when the spider closes."""

    async def close(self, slot: Any) -> None:
        reason = getattr(slot, 'close_reason', None) or 'finished'
        for request in list(getattr(slot, 'inprogress', None) or ()):
            # Requests still in flight go straight back into the queue, bypassing
            # the dupefilter that has already seen them, so that a persistent
            # queue can resume them in a later run.
            if self.stats:
                self.stats.inc_value('scheduler/enqueued/redis', spider=self.spider)
            await self.queue_for(request).push(request)
            await self.release(request)
            remove_request = getattr(slot, 'remove_request', None)
            if remove_request is not None:
                remove_request(request)
        await self.persist(slot, reason=reason, force=True)
        await self.queue.close()
        if self.dupefilter is not None:
            await _resolve(self.dupefilter.close(reason))

    def __len__(self) -> int:
        return self.queue.qsize()

    async def has_pending_requests(self) -> bool:
        return len(self) > 0
