import asyncio
import random
import time

from datetime import datetime
from collections import deque

from aiofox import signals
from aiofox import call_grace_instance
from aiofox.inject import load_object
from aiofox.utils.othtypes import urlparse_cached


class Slot:
    """Downloader slot.

    A concurrency and delay limiter shared by every request that maps to the
    same slot key (one per domain by default). ``base_concurrency`` is the
    value derived from the settings, ``concurrency`` the effective value that
    :class:`Downloader` may rescale at runtime.
    """

    def __init__(self, concurrency, randomize_delay, delay=0, key=None):
        self.key = key
        self.base_concurrency = concurrency
        self.concurrency = concurrency
        self.delay = delay
        self.randomize_delay = randomize_delay

        self.active = set()
        self.queue = deque()
        self.transferring = set()
        self.lastseen = 0
        # monotonic time before which no further request may start on this slot
        self.next_start_time = 0.0
        self.delay_run = False

    def free_transfer_slots(self):
        return self.concurrency - len(self.transferring)

    def download_delay(self):
        if self.randomize_delay:
            return random.uniform(0.5 * self.delay, 1.5 * self.delay)
        return self.delay

    def is_idle(self, now=None):
        """True when nothing is queued or in flight and the delay window is over."""
        now = time.monotonic() if now is None else now
        return not (self.active or self.queue or self.transferring) and self.next_start_time <= now

    def close(self):
        self.delay_run = True

    def __repr__(self):
        cls_name = self.__class__.__name__
        return "%s(key=%r, concurrency=%r, delay=%0.2f, randomize_delay=%r)" % (
            cls_name, self.key, self.concurrency, self.delay, self.randomize_delay)

    def __str__(self):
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

    def __init__(self, crawler):
        self.settings = crawler.settings
        self.crawler = crawler
        self.slots = {}
        self.active = set()
        self.call_helper = self.di.get("tools").call_helper
        # the handler follows DOWNLOAD_HANDLER as this crawler ended up with it
        # (custom_settings, -s, code), not the value the settings were loaded with
        handler_path = self.settings.get('DOWNLOAD_HANDLER')
        handler_cls = load_object(handler_path) if handler_path else 'downloader_handler'
        self.handlers = call_grace_instance(handler_cls, self.settings, crawler)
        # browser handler is created lazily, on the first meta["playwright"] request
        self.browser_handler = None
        self.initial_total_concurrency = self.settings.getint('CONCURRENT_REQUESTS')
        # mutable at runtime (see set_total_concurrency); never written back to the frozen Settings
        self.total_concurrency = self.initial_total_concurrency
        self.concurrency_scale = 1.0
        self.domain_concurrency = self.settings.getint('CONCURRENT_REQUESTS_PER_DOMAIN')
        self.ip_concurrency = self.settings.getint('CONCURRENT_REQUESTS_PER_IP')
        self.randomize_delay = self.settings.getbool('RANDOMIZE_DOWNLOAD_DELAY')
        self.delay = self.settings.getfloat('DOWNLOAD_DELAY')
        # browser pages in flight across every browser slot
        self.browser_max_pages = self.settings.getint('PLAYWRIGHT_MAX_PAGES', 4)
        self.browser_active = set()
        self.middleware = call_grace_instance(self.di.get('downloader_middleware'), only_instance=True).from_crawler(crawler)
        self.process_queue_task = None
        self.engine = None

        crawler.signals.connect(self.close, signals.engine_stopped)

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    async def open(self, spider, engine):
        self.engine = engine
        self.process_queue_task = asyncio.create_task(self._process_queue(spider))

    async def fetch(self, request):
        slot = self._get_slot(request)
        self.active.add(request)
        slot.active.add(request)
        slot.queue.append(request)

    # -- slots ---------------------------------------------------------------

    def _slot_concurrency(self):
        return self.ip_concurrency if self.ip_concurrency else self.domain_concurrency

    @staticmethod
    def _is_browser_request(request):
        return bool(request.meta.get('playwright', False))

    @staticmethod
    def _get_slot_key(request):
        if Downloader.DOWNLOAD_SLOT in request.meta:
            return request.meta[Downloader.DOWNLOAD_SLOT]
        return urlparse_cached(request).hostname or ''

    def _get_slot(self, request):
        key = self._get_slot_key(request)
        if self._is_browser_request(request):
            # browser requests never share a slot with HTTP ones: a slow page
            # render must not eat the HTTP concurrency of the same domain
            key = f'{self.BROWSER_SLOT_PREFIX}:{key}'
        slot = self.slots.get(key)
        if slot is None:
            concurrency = self._slot_concurrency()
            if self._is_browser_request(request):
                concurrency = min(concurrency, self.browser_max_pages)
            slot = Slot(max(1, concurrency), self.randomize_delay, self.delay, key)
            self._apply_concurrency_scale(slot)
            self.slots[key] = slot
        return slot

    def set_total_concurrency(self, value):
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

    def _apply_concurrency_scale(self, slot):
        slot.concurrency = max(1, int(round(slot.base_concurrency * self.concurrency_scale)))

    def transferring_count(self):
        return sum(len(slot.transferring) for slot in self.slots.values())

    def queue_count(self):
        return sum(len(slot.queue) for slot in self.slots.values())

    # -- queue pump ----------------------------------------------------------

    async def _process_queue(self, spider):
        while True:
            await asyncio.sleep(self.QUEUE_POLL_INTERVAL)
            now = time.monotonic()
            for key in list(self.slots):
                slot = self.slots[key]
                self._process_slot(slot, spider, now)
                if slot.is_idle(now):
                    del self.slots[key]

    def _process_slot(self, slot, spider, now):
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
            asyncio.create_task(self._download(slot, request, spider))
            delay = slot.download_delay()
            if delay:
                slot.next_start_time = now + delay

    # -- downloading ---------------------------------------------------------

    def _get_handler(self, request):
        if not self._is_browser_request(request):
            return self.handlers
        if self.browser_handler is None:
            handler_cls = load_object(self.settings['PLAYWRIGHT_HANDLER'])
            self.browser_handler = call_grace_instance(handler_cls, self.settings, self.crawler)
        return self.browser_handler

    async def _download_request(self, request, spider):
        handler = self._get_handler(request)
        return await handler.download_request(request, spider)

    async def _download(self, slot, request, spider):
        queued_request = request
        try:
            response = None
            response = await self.middleware.process_request(spider, request)
            process_request_method = getattr(spider, "process_request", None)
            if process_request_method:
                response = await self.call_helper(process_request_method, request)
            if response is None or isinstance(response, self.di.get('request')):
                request = response or request
                response = await self._download_request(request, spider)
        except (Exception, BaseException, asyncio.TimeoutError) as exc:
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
            except (Exception, BaseException) as exc:
                response = exc
        finally:
            slot.transferring.discard(queued_request)
            self.browser_active.discard(queued_request)
            if isinstance(response, self.di.get('response')):
                response.request = request
            await self.engine._handle_downloader_output(response, request, spider, queued_request)

    async def close(self):
        for slot in self.slots.values():
            slot.close()
        self.slots.clear()
        if self.process_queue_task:
            self.process_queue_task.cancel()
        for component in (self.handlers, self.browser_handler):
            if component is None:
                continue
            try:
                await component.close()
            except (asyncio.CancelledError, Exception, BaseException) as exc:
                pass

    def needs_backout(self):
        return len(self.active) >= self.total_concurrency
