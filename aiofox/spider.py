from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aiofox import signals
from aiofox import call_grace_instance

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from aiofox.crawler import Crawler
    from aiofox.http import Request, Response
    from aiofox.settings import Settings


class Spider:
    name: str | None = None
    custom_settings: dict[str, Any] | None = None
    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any
    di: Any

    def __init__(self, name: str | None = None, **kwargs: Any) -> None:
        if name is not None:
            self.name = name
        self.__dict__.update(kwargs)
        if not hasattr(self, 'start_urls'):
            self.start_urls: list[str] = []

    def log(self, message: str, level: str | int = 'DEBUG', **kw: Any) -> None:
        self.logger.log(level, message, **kw)

    @classmethod
    def from_crawler(cls, crawler: Crawler, *args: Any, **kwargs: Any) -> Spider:
        spider = cls(*args, **kwargs)
        spider._set_crawler(crawler)
        return spider

    def _set_crawler(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        crawler.signals.connect(self.close, signals.spider_closed)
        crawler.signals.connect(self.spider_idle, signal=signals.spider_idle)

    async def start_requests(self) -> AsyncIterator[Request]:
        for url in self.start_urls:
            yield self.di.get('request')(url, dont_filter=True)

    async def _parse(self, response: Response, **kwargs: Any) -> Any:
        return self.parse(response, **kwargs)

    async def parse(self, response: Response) -> None:
        raise NotImplementedError(f'{self.__class__.__name__}.parse callback is not defined')

    @classmethod
    def update_settings(cls, settings: Settings) -> None:
        settings.setdict(cls.custom_settings or {}, priority='spider')

    @staticmethod
    def close(spider: Spider, reason: str) -> Any:
        closed = getattr(spider, 'closed', None)
        if callable(closed):
            return closed(reason)

    @classmethod
    def start(cls) -> None:
        from aiofox.crawler import CrawlerProcess
        from aiofox.utils.tools import get_project_settings

        process = call_grace_instance(CrawlerProcess, get_project_settings())
        process.crawl(cls)
        process.start()

    def spider_idle(self) -> None:
        if self.settings.get("SPIDER_IDLE", True):
            raise self.di.get('exceptions').DontCloseSpider

    def __str__(self) -> str:
        return "<%s %r at 0x%0x>" % (type(self).__name__, self.name, id(self))

    __repr__ = __str__


# the metaclass-built subclass replaces the module-level Spider: every import
# of aiofox.spider.Spider gets the instrumented class from then on
Spider = call_grace_instance('spider', only_instance=True)  # type: ignore[misc]  # noqa: F811
