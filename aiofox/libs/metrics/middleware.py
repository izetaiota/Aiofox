"""Runtime metrics of the downloads (setting ``METRICS_ENABLED``).

The middleware sits next to ``DownloaderStats``, on the engine side, so every
attempt passes through it: its request on the way to the handler, its
response or its failure on the way back.
"""
from __future__ import annotations

import time

from weakref import WeakKeyDictionary
from typing import TYPE_CHECKING, Any

from aiofox import signals
from aiofox.exceptions import IgnoreRequest, NotConfigured
from aiofox.libs.metrics import registry
from aiofox.utils.othtypes import urlparse_cached

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Request
    from aiofox.libs.metrics import Gauge, Metrics, Reader

ATTEMPTS = 'aiofox_download_attempts_total'
FAILURES = 'aiofox_download_failures_total'
LATENCY = 'aiofox_download_latency_seconds'
RESPONSES = 'aiofox_responses_total'
ITEMS = 'aiofox_items_total'
ACTIVE = 'aiofox_downloader_active'
QUEUED = 'aiofox_downloader_queued'
TRANSFERRING = 'aiofox_downloader_transferring'
CONCURRENCY = 'aiofox_downloader_concurrency'
# the label of the domains beyond METRICS_MAX_DOMAINS
OTHER = 'other'


class MetricsMiddleware:
    """Counts what the downloader does, by spider and by domain.

    An attempt is counted when its request reaches the downloader, its
    response by status, its failure by exception: whatever a middleware
    inside answers or turns into a new request (a redirect, a retry on a
    status code) came back through here first. A response that
    ``HttpErrorMiddleware`` drops was counted as one already and is no
    failure. The time an attempt took is kept in a histogram.

    The gauges of the downloader (active, queued, transferring, the
    concurrency limit) are read from it when the metrics are collected, as
    long as the spider runs. When it closes, the domains with the most
    attempts go into the stats as ``metrics/<domain>/attempts``,
    ``metrics/<domain>/failures`` and ``metrics/<domain>/latency_avg``.
    """

    def __init__(self, metrics: Metrics, stats: Any = None, max_domains: int = 1000,
                 top_domains: int = 20) -> None:
        self.metrics = metrics
        self.stats = stats
        self.max_domains = max(0, int(max_domains))
        self.top_domains = top_domains
        self.crawler: Any = None
        self.attempts = metrics.counter(
            ATTEMPTS, ('spider', 'domain'), 'Requests that reached the downloader, one per attempt')
        self.failures = metrics.counter(
            FAILURES, ('spider', 'domain', 'exception'), 'Attempts that ended in an exception')
        self.latency = metrics.histogram(
            LATENCY, ('spider', 'domain'), 'Time an attempt took, in seconds, answered or failed')
        self.responses = metrics.counter(
            RESPONSES, ('spider', 'domain', 'status'), 'Responses by HTTP status code')
        self.items = metrics.counter(
            ITEMS, ('spider', 'outcome'), 'Items scraped, dropped by a pipeline, or failed in one')
        self.downloader_gauges: tuple[Gauge, ...] = (
            metrics.gauge(ACTIVE, ('spider',), 'Requests the downloader has taken and not finished with'),
            metrics.gauge(QUEUED, ('spider',), 'Requests waiting in the downloader for their turn'),
            metrics.gauge(TRANSFERRING, ('spider',), 'Requests being downloaded'),
            metrics.gauge(CONCURRENCY, ('spider',), 'Requests the crawler may have in the downloader'),
        )
        # the hostname of a request and the label it counts under
        self._domains: dict[str, str] = {}
        # when an attempt started, by request: gone when the request is
        self._started: WeakKeyDictionary[Any, float] = WeakKeyDictionary()
        # by (spider, domain): attempts, failures, attempts over, the time they took
        self._totals: dict[tuple[str, str], list[float]] = {}

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> MetricsMiddleware:
        if not crawler.settings.getbool('METRICS_ENABLED'):
            raise NotConfigured
        o = cls(getattr(crawler, 'metrics', None) or registry, getattr(crawler, 'stats', None),
                max_domains=crawler.settings.getint('METRICS_MAX_DOMAINS'))
        o.crawler = crawler
        crawler.signals.connect(o.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        crawler.signals.connect(o.item_scraped, signal=signals.item_scraped)
        crawler.signals.connect(o.item_dropped, signal=signals.item_dropped)
        crawler.signals.connect(o.item_error, signal=signals.item_error)
        return o

    def _key(self, request: Request, spider: Any) -> tuple[str, str]:
        host = urlparse_cached(request).hostname or ''
        label = self._domains.get(host)
        if label is None:
            # a label of its own for the first domains, one for all the others
            if len(self._domains) < self.max_domains:
                label = host
                self._domains[host] = label
            else:
                label = OTHER
        return spider.name, label

    def _totals_of(self, key: tuple[str, str]) -> list[float]:
        return self._totals.setdefault(key, [0.0, 0.0, 0.0, 0.0])

    def process_request(self, request: Request, spider: Any) -> None:
        key = self._key(request, spider)
        self._started[request] = time.monotonic()
        self.attempts.inc(*key)
        self._totals_of(key)[0] += 1

    def process_response(self, request: Request, response: Any, spider: Any) -> Any:
        # a middleware outside turned the response into a request: there is nothing to count
        if not hasattr(response, 'status'):
            return response
        self._over(request, spider, status=str(response.status))
        return response

    def process_exception(self, request: Request, exception: BaseException, spider: Any) -> None:
        if isinstance(exception, IgnoreRequest):
            # a response a middleware inside dropped: counted with its response already
            self._started.pop(request, None)
            return None
        self._over(request, spider, failure=type(exception).__name__)

    def _over(self, request: Request, spider: Any, status: str | None = None,
              failure: str | None = None) -> None:
        """An attempt is over: it answered (``status``) or failed (``failure``)."""
        key = self._key(request, spider)
        totals = self._totals_of(key)
        started = self._started.pop(request, None)
        if started is not None:
            elapsed = time.monotonic() - started
            self.latency.observe(*key, value=elapsed)
            totals[2] += 1
            totals[3] += elapsed
        if failure is None:
            self.responses.inc(*key, status or '')
        else:
            self.failures.inc(*key, failure)
            totals[1] += 1

    def item_scraped(self, item: Any, spider: Any) -> None:
        self.items.inc(spider.name, 'scraped')

    def item_dropped(self, item: Any, spider: Any, exception: BaseException) -> None:
        self.items.inc(spider.name, 'dropped')

    def item_error(self, item: Any, spider: Any, failure: BaseException) -> None:
        self.items.inc(spider.name, 'error')

    def spider_opened(self, spider: Any) -> None:
        """The gauges of the downloader are read from it while the spider runs."""
        downloader = self.crawler.engine.downloader
        readers: tuple[Reader, ...] = (
            lambda: float(len(downloader.active)),
            downloader.queue_count,
            downloader.transferring_count,
            lambda: float(downloader.total_concurrency),
        )
        for gauge, read in zip(self.downloader_gauges, readers):
            gauge.set_callback(read, spider.name)

    def spider_closed(self, spider: Any, reason: str) -> None:
        for gauge in self.downloader_gauges:
            gauge.clear_callback(spider.name)
        if not self.stats:
            return
        rows = [(domain, totals) for (name, domain), totals in self._totals.items() if name == spider.name]
        for domain, totals in sorted(rows, key=lambda row: -row[1][0])[:self.top_domains]:
            self.stats.set_value(f'metrics/{domain}/attempts', int(totals[0]), spider=spider)
            self.stats.set_value(f'metrics/{domain}/failures', int(totals[1]), spider=spider)
            over = totals[3] / totals[2] if totals[2] else 0.0
            self.stats.set_value(f'metrics/{domain}/latency_avg', over, spider=spider)
