from __future__ import annotations

import asyncio
import inspect
import traceback

from collections import deque

from typing import TYPE_CHECKING, Any

from aiofox import signals, call_grace_instance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.spider import Spider


class Slot:
    MIN_RESPONSE_SIZE = 1024

    def __init__(self, max_active_size: int = 5000) -> None:
        self.max_active_size = max_active_size
        self.queue: deque[tuple[Any, Request, Request]] = deque()
        self.active: set[Request] = set()
        self.active_size = 0
        self.itemproc_size = 0
        self.closing_future = None
        self.closing_lock = True
        # set whenever a result is queued: wakes up the loop that starts the scrapes
        self.wakeup = asyncio.Event()

    def add_response_request(self, response: Any, request: Request, original: Request | None = None) -> None:
        """Queue *response* (or the download failure) received for *request*.

        ``original`` is the request as the engine scheduled it, the one the
        engine keeps track of; it is ``request`` unless a middleware replaced it.
        """
        original = request if original is None else original
        self.queue.append((response, request, original))
        self.active.add(original)
        if hasattr(response, 'body') and response.body is not None:
            self.active_size += max(len(response.body), self.MIN_RESPONSE_SIZE)
        self.wakeup.set()

    def next_response_request_deferred(self) -> tuple[Any, Request, Request]:
        return self.queue.popleft()

    def finish_response(self, request: Any, response: Any) -> None:
        self.active.discard(request)
        # self.logger.warning(f'start finish response active del: {self.active_size}, active: {len(self.active)}, response: {len(response.body)}')
        if hasattr(response, 'body') and response.body is not None:
            self.active_size -= max(len(response.body), self.MIN_RESPONSE_SIZE)
        request, response = None, None

    def is_idle(self) -> deque[tuple[Any, Request, Request]] | set[Request]:
        return self.queue or self.active

    def needs_backout(self) -> bool:
        return self.active_size > self.max_active_size


class Scraper:
    # injected by the object_ref metaclass (aiofox.inject)
    di: Any
    logger: Any

    def __init__(self, crawler: Crawler) -> None:
        self.slot: Any = None
        self.itemproc = call_grace_instance(self.di.get('item_processor'), only_instance=True).from_crawler(crawler)
        self.crawler = crawler
        self.signals = crawler.signals
        self.logformatter = crawler.load("log_formatter")
        self.call_helper = self.di.get("tools").call_helper
        self.concurrent_items_semaphore = asyncio.Semaphore(crawler.settings.getint('CONCURRENT_ITEMS', 100))
        self.task_scrape_next: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def open_spider(self, spider: Spider) -> None:
        self.slot = call_grace_instance(Slot, self.crawler.settings.getint('SCRAPER_SLOT_MAX_ACTIVE_SIZE', 500000))
        await self.itemproc.open_spider(spider)
        self.task_scrape_next = asyncio.create_task(self._scrape_next(spider, self.slot))

    async def close_spider(self, spider: Spider) -> None:
        slot = self.slot
        await self.itemproc.close_spider(spider)
        if self.task_scrape_next is not None:
            self.task_scrape_next.cancel()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._check_if_closing(spider, slot)

    def is_idle(self) -> bool:
        return not self.slot

    def pending_requests(self) -> list[Request]:
        """The engine's requests whose result is queued here or being processed.

        Each request is listed once: a queued result is both in the queue and
        counted as active until it is processed.
        """
        slot = self.slot
        if slot is None:
            return []
        pending = [original for _, _, original in slot.queue]
        seen = set(pending)
        pending += [request for request in slot.active if request not in seen]
        return pending

    def _check_if_closing(self, spider: Spider, slot: Slot) -> None:
        if not slot.closing_future and slot.is_idle() and slot.closing_lock:
            slot.closing_lock = False

    async def enqueue_scrape(self, response: Any, request: Request, spider: Spider,
                             original: Request | None = None) -> None:
        slot = self.slot
        slot.add_response_request(response, request, original)

    async def _scrape_next(self, spider: Spider, slot: Slot) -> None:
        # Start a task per queued result as soon as it arrives; the event is
        # only needed to wait, the queue itself is the source of truth.
        while True:
            while slot.queue:
                response, request, original = slot.next_response_request_deferred()
                task = asyncio.create_task(self._scrape(response, request, spider, original))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            slot.wakeup.clear()
            if not slot.queue:
                await slot.wakeup.wait()

    async def _scrape(self, result: Any, request: Request, spider: Spider,
                      original: Request | None = None) -> tuple[Request, Any]:
        original = request if original is None else original
        try:
            if result is None:
                # nothing reached the scraper (e.g. the download task was cancelled
                # before any middleware, hook or handler produced an output)
                return request, result
            if not isinstance(result, (self.di.get('response'), Exception, BaseException)):
                raise TypeError(f"Incorrect type: expected Response or Failure, got {type(result)}: {result!r}")
            try:
                response = await self._scrape2(result, request, spider)  # returns spider's processed output
                await self.handle_spider_output(response, request, result, spider)
            except (Exception, BaseException) as e:
                await self.handle_spider_error(e, request, result, spider)
            return request, result
        finally:
            # whatever happened, the engine's request is done
            self.slot.finish_response(original, result)
            await self.crawler.engine.request_finished(original)

    async def _scrape2(self, result: Any, request: Request, spider: Spider) -> Any:
        if isinstance(result, self.di.get('exceptions').IgnoreRequest) and request.errback is None:
            # a middleware decided to drop the request (an unwanted status code, ...):
            # this is not a failure, there is nothing to run or to report
            return None
        try:
            return await self.call_spider(result, request, spider)
        except (Exception, BaseException) as e:
            await self._log_download_errors(e, result, request, spider)

    async def call_spider(self, result: Any, request: Request, spider: Spider) -> Any:
        if isinstance(result, self.di.get('response')):
            callback = request.callback or spider._parse
            result.request = request
            return await self.call_helper(callback, result, **result.request.cb_kwargs)
        else:
            if request.errback is None:
                raise result
            return await self.call_helper(request.errback, result)

    async def handle_spider_error(self, exc: BaseException, request: Request, response: Any,
                                  spider: Spider) -> None:
        if isinstance(exc, self.di.get('exceptions').CloseSpider):
            asyncio.create_task(self.crawler.engine.close_spider(spider, exc.reason or 'cancelled'))
            return
        logkws = self.logformatter.spider_error(exc, request, response, spider)
        level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
        if type(exc).__name__ not in ['CancelledError']:
            self.logger.log(level, message, exception=True, depth=2, **kwargs)
            self.logger.error(f"handle_spider_error: {traceback.format_exc()}")
        await self.signals.send_catch_log(
            signal=signals.spider_error,
            failure=exc, response=response,
            spider=spider
        )
        self.crawler.stats.inc_value(
            "spider_exceptions/%s" % exc.__class__.__name__,
            spider=spider
        )

    async def handle_spider_output(self, result: Any, request: Request, response: Any,
                                   spider: Spider) -> None:
        if not result:
            return
        if not hasattr(result, '__anext__'):
            # Not an async generator: the callback is a plain coroutine (no
            # yield) or a sync function. Run it and use its return value as
            # the whole output; iterating a non-generator used to loop forever.
            if inspect.iscoroutine(result):
                result = await result
            result = self._wrap_output(result)

        while True:
            try:
                res = await result.__anext__()
            except StopAsyncIteration:
                break
            except Exception as e:
                # a generator that raised is finished: there is nothing left to iterate
                await self.handle_spider_error(e, request, response, spider)
                break
            else:
                await self._process_spidermw_output(res, request, response, spider)

    def _wrap_output(self, value: Any) -> AsyncIterator[Any]:
        request_cls = self.di.get('request')
        if value is None:
            outputs: list[Any] = []
        elif isinstance(value, (request_cls, dict)):
            outputs = [value]
        elif isinstance(value, (list, tuple)):
            outputs = list(value)
        else:
            raise TypeError(
                f"Spider callback must yield or return a Request, an item or None, "
                f"got {type(value).__name__}")

        async def _outputs() -> AsyncIterator[Any]:
            for output in outputs:
                yield output
        return _outputs()

    async def _process_spidermw_output(self, output: Any, request: Request, response: Any,
                                       spider: Spider) -> None:
        async with self.concurrent_items_semaphore:
            if isinstance(output, self.di.get('request')):
                await self.crawler.engine.crawl(request=output, spider=spider)
            elif isinstance(output, dict):
                self.slot.itemproc_size += 1
                try:
                    item = await self.itemproc.process_item(output, spider)
                    process_item_method = getattr(spider, "process_item", None)
                    if process_item_method:
                        item = await self.call_helper(process_item_method, item)
                except Exception as e:
                    item = e
                finally:
                    self.slot.itemproc_size -= 1
                await self._itemproc_finished(output, item, request, response, spider)
            elif output is None:
                pass
            else:
                typename = type(output).__name__
                self.logger.error(
                    'Spider must return request, item, or None, got {typename!r} in {request}',
                    request=request,
                    typename=typename,
                    extra={'spider': spider},
                )

    async def _log_download_errors(self, spider_exception: BaseException, download_exception: BaseException,
                                   request: Request, spider: Spider) -> None:
        if isinstance(download_exception, (Exception, BaseException)) \
                and not isinstance(download_exception, self.di.get('exceptions').IgnoreRequest):
            logkws = self.logformatter.download_error(download_exception, request, spider)
            level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
            if type(download_exception).__name__ not in ['CancelledError']:
                self.logger.log(level, message, **kwargs)
                self.logger.error(traceback.format_exc())

        if spider_exception is not download_exception:
            raise spider_exception

    async def _itemproc_finished(self, output: Any, item: Any, request: Request, response: Any,
                                 spider: Spider) -> None:
        # ``item`` is the pipeline result: the (possibly modified) item, or the
        # exception raised while processing ``output``
        if isinstance(item, (Exception, BaseException)):
            if isinstance(item, self.di.get("exceptions").DropItem):
                logkws = self.logformatter.dropped(output, item, response, spider)
                if logkws is not None:
                    level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
                    if type(item).__name__ not in ['CancelledError']:
                        self.logger.log(level, message, **kwargs)
                await self.signals.send_catch_log_coroutine(
                    signal=signals.item_dropped, item=output, response=response,
                    spider=spider, exception=item)
            else:
                logkws = self.logformatter.item_error(output, item, response, spider)
                level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
                if type(item).__name__ not in ['CancelledError']:
                    self.logger.log(level, message, **kwargs)
                    self.logger.error(''.join(traceback.format_exception(item)))
                await self.signals.send_catch_log_coroutine(
                    signal=signals.item_error, item=output, response=response,
                    spider=spider, failure=item)
        else:
            logkws = self.logformatter.scraped(item, response, spider)
            if logkws is not None:
                level, message, kwargs = self.di.get("log").logformatter_adapter(logkws)
                self.logger.log(level, message, **kwargs)
            await self.signals.send_catch_log_coroutine(
                signal=signals.item_scraped, item=item, response=response,
                spider=spider)
