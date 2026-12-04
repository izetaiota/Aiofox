from __future__ import annotations

import asyncio
import inspect
import traceback
import gc
import os

from time import time

from typing import TYPE_CHECKING, Any

from aiofox import signals, call_grace_instance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.spider import Spider


class Slot:
    """State of the one spider an engine runs.

    ``inprogress`` holds every request taken from the scheduler whose response
    (or download failure) is not fully processed yet.
    """

    def __init__(self, start_requests: AsyncIterator[Request] | None, close_if_idle: bool,
                 scheduler: Any, crawler: Crawler) -> None:
        self.closing: bool | None = None
        self.close_reason: str | None = None
        self.inprogress: set[Request] = set()

        self.start_requests = start_requests
        self.close_if_idle = close_if_idle
        self.scheduler = scheduler
        self.crawler = crawler
        self.heartbeat = None
        self.closing_wait = None

    def add_request(self, request: Request) -> None:
        self.inprogress.add(request)

    def remove_request(self, request: Request) -> None:
        self.inprogress.discard(request)

    async def close(self, reason: str | None = None) -> None:
        self.closing = True
        self.close_reason = reason


class ExecutionEngine:
    # injected by the object_ref metaclass (aiofox.inject)
    di: Any
    logger: Any

    def __init__(self, crawler: Crawler, spider_closed_callback: Callable[[], Awaitable[None]]) -> None:
        self.start_time = time()
        self.crawler = crawler
        self.settings = crawler.settings
        self.slot: Any = None
        self.spider: Spider | None = None
        self.scheduler: Any = None
        self.running = False
        self._heart_beat: asyncio.Task[None] | None = None
        self._task_beat: asyncio.Task[None] | None = None
        self.signals = crawler.signals
        self.logformatter = crawler.load("log_formatter")
        self.scheduler = crawler.load("scheduler")
        self.downloader = call_grace_instance('downloader', crawler)
        self.scraper = call_grace_instance("scraper", crawler)
        self.call_helper = self.di.get("tools").call_helper
        self.lock = asyncio.Lock()
        # the requests sent by download(): each maps to the future its caller awaits
        self._pending_downloads: dict[Request, asyncio.Future[Any]] = {}
        self._spider_closed_callback = spider_closed_callback

    async def start(self, spider: Spider, start_requests: AsyncIterator[Request] | None = None) -> None:
        self.start_time = time()
        await self.signals.send_catch_log_coroutine(signal=signals.engine_started)
        self.running = True
        await self.open_spider(spider, start_requests, close_if_idle=True)

    async def stop(self) -> None:
        self.running = False
        # await self._close_all_spiders()
        await self.signals.send_catch_log_coroutine(signal=signals.engine_stopped)

    async def start_spider_request(self, spider: Spider) -> None:
        if self.slot.start_requests and not self._needs_backout():
            try:
                request = await self.slot.start_requests.__anext__()
            except StopAsyncIteration:
                self.slot.start_requests = None
            except Exception:
                self.slot.start_requests = None
                self.logger.error('Error while obtaining start requests',
                                    exc_info=True, extra={'spider': spider})
            else:
                await self.crawl(request, spider)

    def _needs_backout(self) -> bool:
        return (
            not self.running
            or self.slot.closing
            or self.downloader.needs_backout()
            or self.scraper.slot.needs_backout()
        )

    async def _handle_downloader_output(self, result: Any, request: Request, spider: Spider,
                                        original: Request | None = None) -> None:
        """Handle what the downloader produced for *request*.

        ``original`` is the request as the engine handed it to the downloader;
        a ``process_request`` middleware may have replaced it by *request*.
        """
        original = request if original is None else original
        pending = self._pending_downloads.pop(original, None)
        if isinstance(result, self.di.get('request')):
            if pending is not None:
                # the request of a direct download was replaced (a retry, ...):
                # the download follows its replacement
                if not pending.cancelled():
                    await self._fetch_direct(result, spider, pending)
                return
            # a middleware replaced the request: the replacement is tracked from
            # now on, the original one is finished
            try:
                await self.crawl(result, spider)
            except Exception as e:
                self.logger.error(f"crawl replaced request: {traceback.format_exc()}")
            await self.request_finished(original)
            return
        try:
            if isinstance(result, self.di.get('response')):
                result.request = request
                logkws = self.logformatter.crawled(request, result, spider)
                level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
                if logkws is not None:
                    self.logger.log(level, message, **kwargs)
                await self.signals.send_catch_log(signals.response_received,
                                                  response=result, request=request, spider=spider)
        except Exception as e:
            self.logger.error(f"enqueue_scrape: {traceback.format_exc()}")
        if pending is not None:
            # a direct download: its caller, not a callback, gets the outcome
            if not pending.done():
                pending.set_result(result)
            return
        try:
            # the request stays in progress until the scraper is done with the result
            await self.scraper.enqueue_scrape(result, request, spider, original)
        except Exception as e:
            self.logger.error(f"enqueue_scrape: {traceback.format_exc()}")
            await self.request_finished(original)

    async def download(self, request: Request, spider: Spider) -> Any:
        """Download *request* and return its response.

        The request does not go through the scheduler: it is handed to the
        downloader right away, with every downloader middleware on the way,
        and its outcome comes back here instead of to a callback. The download
        error is raised when the request failed. The media pipelines use it
        for the files an item lists.
        """
        future = asyncio.get_running_loop().create_future()
        await self._fetch_direct(request, spider, future)
        result = await future
        if isinstance(result, BaseException):
            raise result
        return result

    async def _fetch_direct(self, request: Request, spider: Spider, future: asyncio.Future[Any]) -> None:
        """Send *request* through the downloader for a caller of :meth:`download`."""
        if self.slot is None or self.slot.closing:
            if not future.done():
                future.set_exception(RuntimeError(
                    f'Cannot download {request}: the spider is not open'))
            return
        self._pending_downloads[request] = future
        try:
            await self.downloader.fetch(request)
        except Exception as exc:
            self._pending_downloads.pop(request, None)
            if not future.done():
                future.set_exception(exc)

    async def request_finished(self, request: Request) -> None:
        """*request* was taken from the scheduler and its result is processed:
        stop tracking it and release it in the scheduler."""
        slot = self.slot
        if slot is None:
            return
        slot.remove_request(request)
        release = getattr(getattr(slot, 'scheduler', None), 'release', None)
        if release is not None:
            try:
                await release(request)
            except Exception:
                # the request is done; a queue that cannot record it must not break the crawl
                self.logger.error('Could not release request {request} in the scheduler',
                                  **{'request': request}, exc_info=True,
                                  extra={'spider': self.spider})

    async def spider_is_idle(self, spider: Spider) -> bool:
        if self.scraper.slot.is_idle():
            # scraper is not idle
            return False

        if self.downloader.active:
            # downloader has pending requests
            return False

        if self._pending_downloads:
            # a download asked for by a pipeline (engine.download) is in flight
            return False

        if self.slot.start_requests is not None:
            # not all start requests are handled
            return False

        if self.slot.inprogress:
            # not all start requests are handled
            return False

        if await self.call_helper(self.slot.scheduler.has_pending_requests):
            # scheduler has pending requests
            return False

        return True

    @property
    def open_spiders(self) -> set[Spider] | tuple[Spider, ...]:
        return (self.spider,) if self.spider else set()

    def has_capacity(self) -> bool:
        return not bool(self.slot)

    async def crawl(self, request: Request, spider: Spider) -> None:  # 将网址 请求加入队列
        if spider not in self.open_spiders:
            raise RuntimeError("Spider %r not opened when crawling: %s" % (spider.name, request))

        await self.signals.send_catch_log(signals.request_scheduled, request=request, spider=spider)
        if not await self.call_helper(self.slot.scheduler.enqueue_request, request):
            await self.signals.send_catch_log(signals.request_dropped, request=request, spider=spider)

    async def open_spider(self, spider: Spider, start_requests: AsyncIterator[Request] | None = None,
                          close_if_idle: bool = True) -> None:
        if not self.has_capacity():
            raise RuntimeError("No free spider slot when opening %r" % spider.name)
        self.logger.info("Spider opened({name})", **{"name": spider.name}, extra={'spider': spider})

        self.slot = Slot(start_requests, close_if_idle, self.scheduler, self.crawler)
        self.spider = spider
        await self.call_helper(self.scheduler.open, start_requests)
        if getattr(self.scheduler, 'resumed', False):
            # the crawl resumes a saved state: the start requests are either in
            # the saved queue or were already crawled
            await self._discard_start_requests(start_requests)
        await self.call_helper(self.downloader.open, spider, self)
        await self.call_helper(self.scraper.open_spider, spider)
        await self.call_helper(self.crawler.stats.open_spider, spider)
        await self.signals.send_catch_log_coroutine(signals.spider_opened, spider=spider)
        await self.start_spider_request(spider)
        if self.slot is None:
            self.logger.warning("Spider ({name}) to running not found task! please check task is be generated.",
                                **{"name": spider.name})
            return
        self._heart_beat = asyncio.create_task(self.heart_beat(5, spider, self.slot))
        self._task_beat = asyncio.create_task(self.task_beat())

    async def _discard_start_requests(self, start_requests: AsyncIterator[Request] | None) -> None:
        self.slot.start_requests = None
        aclose = getattr(start_requests, 'aclose', None)
        if callable(aclose):
            try:
                await aclose()
            except Exception:
                pass

    async def _close_all_spiders(self) -> None:
        dfds = [self.close_spider(s, reason='shutdown') for s in self.open_spiders]
        await asyncio.gather(*dfds)

    async def close_spider(self, spider: Spider, reason: str = 'cancelled') -> Any:
        """Close (cancel) spider and clear all its outstanding requests"""
        slot = self.slot
        if slot.closing:
            return slot.closing

        self.logger.info("Closing spider({name}) ({reason})",
                         **{'reason': reason, 'name': spider.name},
                         extra={'spider': spider})

        await slot.close(reason)

        async def close_handler(callback: Callable[..., Any], *args: Any, errmsg: str = '', **kwargs: Any) -> None:
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(*args, **kwargs)
                else:
                    callback(*args, **kwargs)
            except (Exception, BaseException) as e:
                self.logger.error(
                    errmsg + ': {exc_info}',
                    exc_info=e,
                )

        await close_handler(self.downloader.close, errmsg='Downloader close failure')

        # whoever waits for a direct download gets an answer instead of never waking up
        for future in list(self._pending_downloads.values()):
            if not future.done():
                future.set_exception(RuntimeError(
                    f'The spider was closed ({reason}) before the request finished'))

        await close_handler(self.scraper.close_spider, spider, errmsg='Scraper close failure')

        # responses the scraper did not get to process belong to unfinished
        # requests: the scheduler gets them back with the in-flight ones
        for request in self.scraper.pending_requests():
            slot.add_request(request)
        await close_handler(slot.scheduler.close, slot, errmsg='Scheduler close failure')

        await close_handler(self.signals.send_catch_log_coroutine, signal=signals.spider_closed, spider=spider,
                            reason=reason, errmsg='Error while sending spider_close signal')

        await close_handler(self.crawler.stats.close_spider, spider, reason=reason, errmsg='Stats close failure')

        self.logger.info("Spider({name}) closed ({reason})", **
                         {'reason': reason, "name": spider.name}, extra={'spider': spider})

        await self._spider_closed_callback()
        if self._heart_beat:
            self._heart_beat.cancel()
        if self._task_beat:
            self._task_beat.cancel()

    async def _spider_idle(self, spider: Spider) -> None:
        res = await self.signals.send_catch_log(signals.spider_idle, spider=spider, dont_log=self.di.get("exceptions").DontCloseSpider)
        if any(isinstance(x, self.di.get("exceptions").DontCloseSpider) for _, x in res):
            return
        if await self.spider_is_idle(spider):
            await self.close_spider(spider, reason='finished')

    async def heart_beat(self, delay: float, spider: Spider, slot: Slot) -> None:
        # Initialize GC counter and frequency from settings
        gc_counter = 0
        gc_frequency = self.settings.getint('GC_FREQUENCY', 10)  # Default: every 10 heartbeats
        gc_enabled = self.settings.getbool('GC_ENABLED', True)   # Default: enabled

        while True:
            await asyncio.sleep(delay)
            if self.running and await self.spider_is_idle(spider) and slot.close_if_idle:
                await self._spider_idle(spider)

            # schedulers with a persistent crawl state snapshot it from time to time;
            # distributed ones refresh their worker heartbeat
            persist = getattr(slot.scheduler, 'persist', None)
            if not slot.closing and inspect.iscoroutinefunction(persist):
                try:
                    await self.call_helper(persist, slot)
                except Exception:
                    self.logger.error('Could not save the crawl state', exc_info=True,
                                      extra={'spider': spider})
            heartbeat = getattr(slot.scheduler, 'heartbeat', None)
            if not slot.closing and inspect.iscoroutinefunction(heartbeat):
                try:
                    await self.call_helper(heartbeat)
                except Exception:
                    self.logger.error('Scheduler heartbeat failed', exc_info=True,
                                      extra={'spider': spider})

            # Log statistics
            co = '<logstats: %(spname)s> pid: %(pid)s, transferring: %(transfer)s, queue: %(queue)s, active: %(active)s, ingress: %(ingress)s, scraper-active: %(sactive)s, scraper-queue: %(squeue)s, scraper-size: %(size)s' % {
                'spname': spider.name,
                'pid': os.getpid(),
                'transfer': self.downloader.transferring_count(),
                'queue': self.downloader.queue_count(),
                'active': len(self.downloader.active),
                'ingress': len(self.slot.inprogress),
                'sactive': len(self.scraper.slot.active),
                'squeue': len(self.scraper.slot.queue),
                'size': self.scraper.slot.active_size,
            }
            self.logger.debug(co)

            # Run garbage collection periodically if enabled
            if gc_enabled:
                gc_counter += 1
                if gc_counter >= gc_frequency:
                    try:
                        gc.collect()
                        gc_counter = 0
                        self.logger.debug(f'Garbage collection performed')
                    except Exception as e:
                        self.logger.warning(f'Garbage collection failed: {str(e)}')


    async def task_beat(self) -> None:
        # Get task beat settings
        active_sleep = self.settings.getfloat('TASK_BEAT_ACTIVE_SLEEP', 0.2)  # Sleep when active
        idle_sleep = self.settings.getfloat('TASK_BEAT_IDLE_SLEEP', 1.0)      # Sleep when idle
        batch_size = self.settings.getint('TASK_BEAT_BATCH_SIZE', 100)        # Max requests per batch

        while True:
            if not self._needs_backout():
                # Process a batch of requests
                requests = await self.slot.scheduler.async_next_request(count=batch_size)
                if requests:
                    for request in requests:
                        self.slot.add_request(request)
                        await self.downloader.fetch(request)
                    await asyncio.sleep(active_sleep)  # Short sleep when active
                else:
                    await asyncio.sleep(idle_sleep)    # Longer sleep when no requests
            else:
                await asyncio.sleep(idle_sleep)        # Longer sleep when backout needed
