from __future__ import annotations

import asyncio
import random
import time

from datetime import datetime
from collections import OrderedDict, deque
from typing import TYPE_CHECKING, Any

from aiofox import signals
from aiofox import call_grace_instance
from aiofox.inject import load_object
from aiofox.utils.othtypes import urlparse_cached

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.core.engine import ExecutionEngine
    from aiofox.http import Request, TextResponse
    from aiofox.spider import Spider


class Slot:
    """Downloader slot.

    A concurrency and delay limiter shared by every request that maps to the
    same slot key (one per domain by default). ``base_concurrency`` is the
    value derived from the settings, ``concurrency`` the effective value that
    :class:`Downloader` may rescale at runtime.
    """

    def __init__(self, concurrency: int, randomize_delay: bool, delay: float = 0, key: str | None = None) -> None:
        self.key = key
        self.base_concurrency = concurrency
        self.concurrency = concurrency
        self.delay = delay
        self.randomize_delay = randomize_delay

        self.active: set[Request] = set()
        self.queue: deque[Request] = deque()
        self.transferring: set[Request] = set()
        self.lastseen = 0
        # monotonic time before which no further request may start on this slot
        self.next_start_time = 0.0
        self.delay_run = False

    def free_transfer_slots(self) -> int:
        return self.concurrency - len(self.transferring)

    def download_delay(self) -> float:
        if self.randomize_delay:
            return random.uniform(0.5 * self.delay, 1.5 * self.delay)
        return self.delay

    def is_idle(self, now: float | None = None) -> bool:
        """True when nothing is queued or in flight and the delay window is over."""
        now = time.monotonic() if now is None else now
        return not (self.active or self.queue or self.transferring) and self.next_start_time <= now

    def close(self) -> None:
        self.delay_run = True

    def __repr__(self) -> str:
        cls_name = self.__class__.__name__
        return "%s(key=%r, concurrency=%r, delay=%0.2f, randomize_delay=%r)" % (
            cls_name, self.key, self.concurrency, self.delay, self.randomize_delay)

    def __str__(self) -> str:
        return (
                "<downloader.Slot key=%r concurrency=%r delay=%0.2f randomize_delay=%r "
                "len(active)=%d len(queue)=%d len(transferring)=%d lastseen=%s>" % (
                    self.key, self.concurrency, self.delay, self.randomize_delay,
                    len(self.active), len(self.queue), len(self.transferring),
                    datetime.fromtimestamp(self.lastseen).isoformat()
                )
        )


class Downloader:
    DOWNLOAD_SLOT = 'download_slot'
    BROWSER_SLOT_PREFIX = 'playwright'
    # period of the queue pump loop; the downloader itself never sleeps longer
    # than this before looking for startable requests
    QUEUE_POLL_INTERVAL = 0.1
    # ...and never shorter: a slot whose delay runs out earlier wakes the pump
    # up, so that a delay is kept to about this precision
    MIN_POLL_INTERVAL = 0.005
    MAX_SLOT_DELAYS = 4096

    di: Any

    def __init__(self, crawler: Crawler) -> None:
        self.settings = crawler.settings
        self.crawler = crawler
        self.slots: dict[str, Slot] = {}
        self.active: set[Request] = set()
        self.call_helper = self.di.get("tools").call_helper
        # the handler follows DOWNLOAD_HANDLER as this crawler ended up with it
        # (custom_settings, -s, code), not the value the settings were loaded with
        handler_path = self.settings.get('DOWNLOAD_HANDLER')
        handler_cls = load_object(handler_path) if handler_path else 'downloader_handler'
        self.handlers = call_grace_instance(handler_cls, self.settings, crawler)
        # browser handler is created lazily, on the first meta["playwright"] request
        self.browser_handler: Any = None
        self.initial_total_concurrency = self.settings.getint('CONCURRENT_REQUESTS')
        # mutable at runtime (see set_total_concurrency); never written back to the frozen Settings
        self.total_concurrency = self.initial_total_concurrency
        self.concurrency_scale = 1.0
        self.domain_concurrency = self.settings.getint('CONCURRENT_REQUESTS_PER_DOMAIN')
        self.ip_concurrency = self.settings.getint('CONCURRENT_REQUESTS_PER_IP')
        self.randomize_delay = self.settings.getbool('RANDOMIZE_DOWNLOAD_DELAY')
        self.delay = self.settings.getfloat('DOWNLOAD_DELAY')
        # the delay each slot key was last paced with. The queue pump drops a slot once it is
        # idle, and the slot made anew for the key's next request continues with this delay
        # instead of the setting: a pause the AutoThrottle middleware or the spider set is not
        # forgotten while the key has no slot (between a refused response and its retry, say)
        self.slot_delays: OrderedDict[str, float] = OrderedDict()
        # browser pages in flight across every browser slot
        self.browser_max_pages = self.settings.getint('PLAYWRIGHT_MAX_PAGES', 4)
        self.browser_active: set[Request] = set()
        self.middleware = call_grace_instance(self.di.get('downloader_middleware'), only_instance=True).from_crawler(crawler)
        self.process_queue_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        self.engine: Any = None

        crawler.signals.connect(self.close, signals.engine_stopped)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Downloader:
        return cls(crawler)

    async def open(self, spider: Spider, engine: ExecutionEngine) -> None:
        self.engine = engine
        self.process_queue_task = asyncio.create_task(self._process_queue(spider))

    async def fetch(self, request: Request) -> None:
        slot = self._get_slot(request)
        self.active.add(request)
        slot.active.add(request)
        slot.queue.append(request)

    # -- slots ---------------------------------------------------------------

    def _slot_concurrency(self) -> int:
        return self.ip_concurrency if self.ip_concurrency else self.domain_concurrency

    @staticmethod
    def _is_browser_request(request: Request) -> bool:
        return bool(request.meta.get('playwright', False))

    @staticmethod
    def _get_slot_key(request: Request) -> str:
        if Downloader.DOWNLOAD_SLOT in request.meta:
            return request.meta[Downloader.DOWNLOAD_SLOT]
        return urlparse_cached(request).hostname or ''

    @classmethod
    def _slot_key(cls, request: Request) -> str:
        key = cls._get_slot_key(request)
        if cls._is_browser_request(request):
            # browser requests never share a slot with HTTP ones: a slow page
            # render must not eat the HTTP concurrency of the same domain
            key = f'{cls.BROWSER_SLOT_PREFIX}:{key}'
        return key

    def slot_of(self, request: Request) -> Slot | None:
        """The slot *request* belongs to, or ``None`` while it has none (it is
        neither waiting nor in flight). Nothing is created here."""
        return self.slots.get(self._slot_key(request))

    def _get_slot(self, request: Request) -> Slot:
        """The slot *request* belongs to, made if the key has none: a slot that was dropped
        while idle starts again with the delay its key was last given."""
        key = self._slot_key(request)
        slot = self.slots.get(key)
        if slot is None:
            concurrency = self._slot_concurrency()
            if self._is_browser_request(request):
                concurrency = min(concurrency, self.browser_max_pages)
            slot = Slot(max(1, concurrency), self.randomize_delay,
                        self.slot_delays.get(key, self.delay), key)
            self._apply_concurrency_scale(slot)
            self.slots[key] = slot
        return slot

    def set_total_concurrency(self, value: int) -> None:
        """Set the global concurrency at runtime and rescale every slot.

        ``value`` is used directly for engine backpressure (``needs_backout``);
        slot limits are scaled by ``value / CONCURRENT_REQUESTS`` so that the
        change is also visible on single-domain crawls.
        """
        self.total_concurrency = max(1, int(value))
        base = self.initial_total_concurrency or self.total_concurrency
        self.concurrency_scale = self.total_concurrency / base
        for slot in self.slots.values():
            self._apply_concurrency_scale(slot)

    def _apply_concurrency_scale(self, slot: Slot) -> None:
        slot.concurrency = max(1, int(round(slot.base_concurrency * self.concurrency_scale)))

    def transferring_count(self) -> int:
        return sum(len(slot.transferring) for slot in self.slots.values())

    def queue_count(self) -> int:
        return sum(len(slot.queue) for slot in self.slots.values())

    # -- queue pump ----------------------------------------------------------

    def _pause(self) -> float:
        """How long the pump may sleep before another look: until the delay of
        the first slot with a request waiting for it runs out, between
        ``MIN_POLL_INTERVAL`` and ``QUEUE_POLL_INTERVAL``.

        A start sets a slot's delay, so there is at most one early wake-up per
        start; a slot that cannot start anything when woken up is left to the
        regular turns.
        """
        now = time.monotonic()
        due = [slot.next_start_time for slot in self.slots.values()
               if slot.queue and slot.next_start_time > now]
        if not due:
            return self.QUEUE_POLL_INTERVAL
        return max(self.MIN_POLL_INTERVAL, min(self.QUEUE_POLL_INTERVAL, min(due) - now))

    async def _process_queue(self, spider: Spider) -> None:
        while True:
            await asyncio.sleep(self._pause())
            now = time.monotonic()
            for key in list(self.slots):
                slot = self.slots[key]
                self._process_slot(slot, spider, now)
                if slot.is_idle(now):
                    # dropped, but what its delay was stays with its key (see _get_slot)
                    self.slot_delays[key] = slot.delay
                    self.slot_delays.move_to_end(key)
                    while len(self.slot_delays) > self.MAX_SLOT_DELAYS:
                        self.slot_delays.popitem(last=False)
                    del self.slots[key]

    def _process_slot(self, slot: Slot, spider: Spider, now: float) -> None:
        while slot.queue:
            if slot.free_transfer_slots() <= 0:
                break
            if slot.next_start_time > now:
                break
            request = slot.queue[0]
            if self._is_browser_request(request) and len(self.browser_active) >= self.browser_max_pages:
                break
            slot.queue.popleft()
            slot.active.discard(request)
            self.active.discard(request)
            slot.transferring.add(request)
            if self._is_browser_request(request):
                self.browser_active.add(request)
            task = asyncio.create_task(self._download(slot, request, spider))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            delay = slot.download_delay()
            if delay:
                slot.next_start_time = now + delay

    # -- downloading ---------------------------------------------------------

    def _get_handler(self, request: Request) -> Any:
        if not self._is_browser_request(request):
            return self.handlers
        if self.browser_handler is None:
            handler_cls = load_object(self.settings['PLAYWRIGHT_HANDLER'])
            self.browser_handler = call_grace_instance(handler_cls, self.settings, self.crawler)
        return self.browser_handler

    async def _download_request(self, request: Request, spider: Spider) -> TextResponse:
        handler = self._get_handler(request)
        return await handler.download_request(request, spider)

    async def _download(self, slot: Slot, request: Request, spider: Spider) -> None:
        queued_request = request
        try:
            response = None
            # the request has left the waiting queue of its slot and goes through the
            # downloader middlewares now
            await self.crawler.signals.send_catch_log_coroutine(
                signal=signals.request_reached_downloader, request=request, spider=spider)
            response = await self.middleware.process_request(spider, request)
            if response is None:
                process_request_method = getattr(spider, "process_request", None)
                if process_request_method:
                    response = await self.call_helper(process_request_method, request)
            if response is None or isinstance(response, self.di.get('request')):
                request = response or request
                response = await self._download_request(request, spider)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            response = await self.middleware.process_exception(spider, request, exc)
            if not isinstance(response, (self.di.get('request'), self.di.get('response'))):
                # no middleware turned the failure into a retry or a response
                # (the chain returned the exception itself): let the spider decide
                process_exception_method = getattr(spider, "process_exception", None)
                if process_exception_method:
                    response = await self.call_helper(process_exception_method, request, exc)
        else:
            try:
                response = await self.middleware.process_response(spider, request, response)
                if isinstance(response, self.di.get('request')):
                    # a middleware turned the response into a new request (e.g. a
                    # retry): it is not a response, so spider hooks must not see it
                    pass
                else:
                    process_response_method = getattr(spider, "process_response", None)
                    if process_response_method:
                        response = await self.call_helper(process_response_method, request, response)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                response = exc
        finally:
            slot.transferring.discard(queued_request)
            self.browser_active.discard(queued_request)
            if isinstance(response, self.di.get('response')):
                response.request = request
                # the download is over, whichever produced the response: the handler, or
                # a middleware (e.g. the HTTP cache, or one answering a failed request)
                await self.crawler.signals.send_catch_log_coroutine(
                    signal=signals.response_downloaded, response=response, request=request,
                    spider=spider)
            if not (self._closed and response is None):
                await self.engine._handle_downloader_output(response, request, spider, queued_request)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for slot in self.slots.values():
            slot.close()
        self.slots.clear()
        if self.process_queue_task:
            self.process_queue_task.cancel()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for component in (self.handlers, self.browser_handler):
            if component is None:
                continue
            try:
                await component.close()
            except Exception:
                pass

    def needs_backout(self) -> bool:
        return len(self.active) + self.transferring_count() >= self.total_concurrency
