from __future__ import annotations

import asyncio

from typing import TYPE_CHECKING, Any

from aiofox.exceptions import NotConfigured
from aiofox import signals

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.spider import Spider


class LogStats:
    """Log basic scraping stats periodically"""

    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any

    def __init__(self, stats: Any, interval: float = 60.0) -> None:
        self.stats = stats
        self.interval = interval
        self.multiplier = 60.0 / self.interval
        self.task: asyncio.Task[None] | None = None
        self._close_stats = 0

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        interval = crawler.settings.getfloat('LOGSTATS_INTERVAL')
        if not interval:
            raise NotConfigured
        o = cls(crawler.stats, interval)
        crawler.signals.connect(o.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        return o

    def spider_opened(self, spider: Spider) -> None:
        self.pagesprev = 0
        self.itemsprev = 0
        self.task = asyncio.create_task(self.log(spider))

    async def log(self, spider: Spider) -> None:
        await asyncio.sleep(self.interval)
        items = self.stats.get_value('item_scraped_count', 0)
        pages = self.stats.get_value('response_received_count', 0)
        irate = (items - self.itemsprev) * self.multiplier
        prate = (pages - self.pagesprev) * self.multiplier
        self.pagesprev, self.itemsprev = pages, items

        msg = ("<{spider_name}> Crawled {pages} pages (at {pagerate} pages/min), "
               "scraped {items} items (at {itemrate} items/min)")
        log_args = {'pages': pages, 'pagerate': prate, 'spider_name': spider.name,
                    'items': items, 'itemrate': irate}
        self.logger.info(msg, **log_args, extra={'spider': spider})
        self.task = asyncio.create_task(self.log(spider))

    def spider_closed(self, spider: Spider, reason: str) -> None:
        if self.task and not self.task.done():
            # the usual end of every crawl, not something to warn about
            self.logger.debug("[{spider_name}] stopped logging stats (reason: {reason})",
                              **{'spider_name': spider.name, 'reason': reason},
                              extra={'spider': spider})
            self.task.cancel()
