"""Pace every domain by the latency of its responses (setting ``AUTOTHROTTLE_ENABLED``).

See ``doc/middlewares.md``.
"""
from __future__ import annotations

import time
import weakref

from collections import defaultdict, deque
from typing import TYPE_CHECKING, Self

from aiofox import signals
from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.core.downloader import Downloader, Slot
    from aiofox.http import Response
    from aiofox.spider import Spider

# kept as module attributes so tests can replace the clock
_monotonic = time.monotonic

# the share of its delay a slot gives up after a healthy window
RELAX = 0.1
# the shortest delay the downloader keeps to when it is not at hand yet
DEFAULT_RESOLUTION = 0.005


class AutoThrottleMiddleware:
    """Pace every domain by the latency of its responses.

    Every downloader slot (a domain, by default) keeps the latencies of its
    last ``AUTOTHROTTLE_WINDOW_SIZE`` responses. From their average the slot's
    delay is set, the pause between two request starts. With ``N =
    AUTOTHROTTLE_TARGET_CONCURRENCY`` requests wanted in flight and a latency
    of ``L`` seconds, one request starts every ``L / N`` seconds; ``L`` counts
    as at least ``AUTOTHROTTLE_TARGET_LATENCY``. So a domain is never asked
    more than ``N / AUTOTHROTTLE_TARGET_LATENCY`` times a second (8 by
    default), however fast it answers, and a slower one is asked for less in
    proportion: a site answering in twice the target latency gets half of that.

    A request the site refused or failed to answer costs a pause: the delay
    is multiplied by ``AUTOTHROTTLE_PENALTY``, at once. That is the case for a
    status in ``AUTOTHROTTLE_PENALTY_STATUS_CODES``, a response the ban
    detection marked, a request it handed back to be fetched another way, and
    a transport error. After every healthy window the delay then goes back by
    a tenth.

    ``DOWNLOAD_DELAY`` stays the floor of the delay and ``AUTOTHROTTLE_MAX_DELAY``
    its ceiling. Browser requests are left alone (a page render is slow by
    nature and bounded by ``PLAYWRIGHT_MAX_PAGES``), and so is a response
    served from the HTTP cache.

    ``AdaptiveConcurrencyMiddleware`` decides how many requests may be in
    flight in the whole crawl; this middleware decides how fast each domain is
    asked. Both may be on.

    Stats at the end of the crawl, per slot: ``autothrottle/<slot>/delay``,
    ``autothrottle/<slot>/latency`` (the last average, in seconds) and
    ``autothrottle/<slot>/penalties``.
    """

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        self.stats = crawler.stats
        self.logger = getattr(self, 'logger', None) or _module_logger

        if not self.settings.getbool('AUTOTHROTTLE_ENABLED'):
            raise NotConfigured

        settings = self.settings
        self.target_concurrency = max(1.0, settings.getfloat('AUTOTHROTTLE_TARGET_CONCURRENCY'))
        self.target_latency = max(0.0, settings.getfloat('AUTOTHROTTLE_TARGET_LATENCY'))
        # what the user asked for in DOWNLOAD_DELAY is never gone below
        self.min_delay = max(settings.getfloat('DOWNLOAD_DELAY'), settings.getfloat('AUTOTHROTTLE_MIN_DELAY'))
        self.max_delay = max(self.min_delay, settings.getfloat('AUTOTHROTTLE_MAX_DELAY'))
        self.window_size = max(1, settings.getint('AUTOTHROTTLE_WINDOW_SIZE'))
        self.penalty = max(1.0, settings.getfloat('AUTOTHROTTLE_PENALTY'))
        self.penalty_statuses = {int(code) for code in settings.getlist('AUTOTHROTTLE_PENALTY_STATUS_CODES')}
        self.debug = settings.getbool('AUTOTHROTTLE_DEBUG')

        # slot key -> the latencies counted since the last adjustment
        self._latencies: defaultdict[str, deque[float]] = defaultdict(lambda: deque(maxlen=self.window_size))
        self._averages: dict[str, float] = {}
        self._delays: dict[str, float] = {}
        self._penalties: defaultdict[str, int] = defaultdict(int)
        # Request -> when it left for the site, until its response or its
        # failure comes back. Weak keys: a request that never comes back must
        # not be kept alive here.
        self._started: weakref.WeakKeyDictionary[Request, float] = weakref.WeakKeyDictionary()
        crawler.signals.connect(self.spider_closed, signal=signals.spider_closed)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler)

    @property
    def downloader(self) -> Downloader | None:
        """The live downloader, or ``None`` before the engine is created."""
        return getattr(getattr(self.crawler, 'engine', None), 'downloader', None)

    # -- the middleware ------------------------------------------------------

    async def process_request(self, request: Request, spider: Spider) -> None:
        if not request.meta.get('playwright', False):
            self._started[request] = _monotonic()
        return None

    async def process_response(self, request: Request, response: Response | Request,
                               spider: Spider) -> Response | Request:
        slot, started = self._slot_and_start(request)
        if slot is None:
            return response
        if isinstance(response, Request):
            # the ban detection sends the request another way: the site did not answer it
            self._penalise(slot, spider, 'the request was handed back to be fetched another way')
        elif 'banned' in response.flags:
            self._penalise(slot, spider, 'the response is marked as banned')
        elif response.status in self.penalty_statuses:
            self._penalise(slot, spider, f'status {response.status}')
        elif 'cached' not in response.flags:
            self._healthy(slot, _monotonic() - started, spider)
        return response

    async def process_exception(self, request: Request, exception: Exception, spider: Spider) -> None:
        slot, _ = self._slot_and_start(request)
        if slot is not None:
            self._penalise(slot, spider, type(exception).__name__)
        return None

    def spider_closed(self, spider: Spider, reason: str) -> None:
        """Write down what the slots ended up with."""
        if not self.stats:
            return
        for key in sorted(self._delays):
            self.stats.set_value(f'autothrottle/{key}/delay', self._delays[key], spider=spider)
            if key in self._averages:
                self.stats.set_value(f'autothrottle/{key}/latency', self._averages[key], spider=spider)
            if self._penalties[key]:
                self.stats.set_value(f'autothrottle/{key}/penalties', self._penalties[key], spider=spider)

    # -- adjusting -----------------------------------------------------------

    def _slot_and_start(self, request: Request) -> tuple[Slot | None, float]:
        """The slot *request* belongs to and when it left, or ``(None, 0.0)``
        when this middleware did not see it leave (a response from the cache,
        a failure before it got here, a browser request)."""
        started = self._started.pop(request, None)
        if started is None:
            return None, 0.0
        downloader = self.downloader
        if downloader is None:
            return None, 0.0
        return downloader.slot_of(request), started

    def _resolution(self) -> float:
        """The shortest delay the downloader keeps to: a shorter one is not worth asking for."""
        downloader = self.downloader
        return DEFAULT_RESOLUTION if downloader is None else float(downloader.MIN_POLL_INTERVAL)

    def _interval(self, latency: float) -> float:
        """The delay a response time of *latency* seconds calls for, within the bounds."""
        wanted = max(latency, self.target_latency) / self.target_concurrency
        return self._keepable(min(max(wanted, self.min_delay), self.max_delay))

    def _keepable(self, delay: float) -> float:
        """*delay*, or the floor when it is too short for the downloader to keep to."""
        return self.min_delay if delay < self._resolution() else delay

    def _healthy(self, slot: Slot, latency: float, spider: Spider) -> None:
        """Count a response that came in *latency* seconds, and adjust the
        slot once its window is full."""
        key = slot.key or ''
        latencies = self._latencies[key]
        latencies.append(latency)
        if len(latencies) < self.window_size:
            return
        average = sum(latencies) / len(latencies)
        latencies.clear()
        self._averages[key] = average
        wanted = self._interval(average)
        if wanted < slot.delay:
            # the site keeps up now: give the delay up by shares, not all at once
            wanted = self._keepable(max(wanted, slot.delay * (1 - RELAX)))
        self._set(slot, wanted, spider, f'{average:.3f} s average latency')

    def _penalise(self, slot: Slot, spider: Spider, reason: str) -> None:
        """The site refused or failed to answer: slow down at once."""
        self._penalties[slot.key or ''] += 1
        # never from zero: a pause is owed even to a site that was answered in no time
        base = max(slot.delay, self.min_delay, self._resolution(),
                   self.target_latency / self.target_concurrency)
        self._set(slot, min(base * self.penalty, self.max_delay), spider, reason)

    def _set(self, slot: Slot, delay: float, spider: Spider, reason: str) -> None:
        key = slot.key or ''
        previous, slot.delay = slot.delay, delay
        self._delays[key] = delay
        if delay != previous:
            self.logger.log('INFO' if self.debug else 'DEBUG',
                            "Slot {key}: delay {previous:.3f} s -> {delay:.3f} s ({reason})",
                            **{'key': key, 'previous': previous, 'delay': delay, 'reason': reason},
                            extra={'spider': spider})
