from __future__ import annotations

import pprint

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.spider import Spider


class StatsCollector:

    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler)

    def __init__(self, crawler: Crawler) -> None:
        self._dump = crawler.settings.getbool('STATS_DUMP')
        self._stats: dict[str, Any] = {}

    def get_value(self, key: str, default: Any = None, spider: Spider | None = None) -> Any:
        return self._stats.get(key, default)

    def get_stats(self, spider: Spider | None = None) -> dict[str, Any]:
        return self._stats

    def set_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        self._stats[key] = value

    def set_stats(self, stats: dict[str, Any], spider: Spider | None = None) -> None:
        self._stats = stats

    def inc_value(self, key: str, count: int = 1, start: Any = 0, spider: Spider | None = None) -> None:
        d = self._stats
        d[key] = d.setdefault(key, start) + count

    def max_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        self._stats[key] = max(self._stats.setdefault(key, value), value)

    def min_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        self._stats[key] = min(self._stats.setdefault(key, value), value)

    def clear_stats(self, spider: Spider | None = None) -> None:
        self._stats.clear()

    def open_spider(self, spider: Spider) -> None:
        pass

    def close_spider(self, spider: Spider, reason: str) -> None:
        if self._dump:
            self.logger.info("Dumping Aiofox stats:\n {stats}", **{'stats': pprint.pformat(self._stats)},
                        extra={'spider': spider})
        self._persist_stats(self._stats, spider)

    def _persist_stats(self, stats: dict[str, Any], spider: Spider) -> None:
        pass


class MemoryStatsCollector(StatsCollector):

    def __init__(self, crawler: Crawler) -> None:
        super().__init__(crawler)
        self.spider_stats: dict[str | None, dict[str, Any]] = {}

    def _persist_stats(self, stats: dict[str, Any], spider: Spider) -> None:
        self.spider_stats[spider.name] = stats


class DummyStatsCollector(StatsCollector):

    def get_value(self, key: str, default: Any = None, spider: Spider | None = None) -> Any:
        return default

    def set_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        pass

    def set_stats(self, stats: dict[str, Any], spider: Spider | None = None) -> None:
        pass

    def inc_value(self, key: str, count: int = 1, start: Any = 0, spider: Spider | None = None) -> None:
        pass

    def max_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        pass

    def min_value(self, key: str, value: Any, spider: Spider | None = None) -> None:
        pass
