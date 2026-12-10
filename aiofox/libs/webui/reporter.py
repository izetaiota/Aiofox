"""A crawl's progress written into a directory, where ``aiofox web`` reads it (setting
``WEB_REPORT_DIR``).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from loguru import logger

from aiofox import signals
from aiofox.exceptions import NotConfigured
from aiofox.libs.webui.files import (
    EXTERNAL_SOURCE, ITEMS_FILE, JOB_FILE, LOG_FILE, STATUS_FILE, STOP_FILE, jsonable, new_job_id,
    now, replace_file, write_json)
from aiofox.utils.log import DEFAULT_LOG_LEVELS, LogFormatter, _strip_level_icon
from aiofox.utils.log import logger as _module_logger
from aiofox.utils.tools import dumps_compact

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.spider import Spider

LEVELS = tuple(level['name'] for level in DEFAULT_LOG_LEVELS)
LOG_ROTATION = '50 MB'
LOG_RETENTION = 3
CHECK_INTERVAL = 0.5  # seconds between two looks for the stop file


def started_with() -> list[str]:
    """How this crawl was started, the way it would be typed: ``aiofox run ...`` from the command
    line, otherwise the interpreter, the script and what followed them. The command line has
    popped the command's name out of ``sys.argv`` by the time a crawl runs, so this goes by
    ``sys.orig_argv``, which is as the interpreter got it."""
    given = sys.orig_argv[1:]
    if given[:2] == ['-m', 'aiofox']:
        return ['aiofox', *given[2:]]
    if given and Path(given[0]).name in ('aiofox', 'aiofox.exe'):  # the aiofox script of an environment
        return ['aiofox', *given[1:]]
    return [sys.executable or 'python', *given]


class WebReporter:
    """Writes what a crawl does into a directory of its own, for ``aiofox web`` to read.

    A snapshot of the crawl (``status.json``) is written when the spider opens, every
    ``WEB_REPORT_INTERVAL`` seconds, and once more with the reason it closed. The latest
    items go to ``items.jsonl``, and with ``WEB_REPORT_LOG`` the log to ``log.txt`` as
    well. A ``STOP`` file laid into the directory ends the crawl the way Ctrl+C does.
    Nothing here stands in the way of the crawl: a file that cannot be written is
    logged once and missed.
    """

    logger: Any

    def __init__(self, root: Path, stats: Any, job_id: str | None = None, interval: float = 1.0,
                 items: int = 200, log: bool = True, level: str = 'DEBUG',
                 file_icons: bool = False) -> None:
        self.root = root
        self.job_id = job_id
        self.stats = stats
        self.interval = interval
        self.limit = max(1, items)
        self.log = log
        self.level = level
        formatter = LogFormatter.simple_formatter
        # the icons are for terminals: the log file has them only when the project's own log has
        self.formatter = formatter if file_icons else _strip_level_icon(formatter)
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.crawler: Any = None
        self.spider: Spider | None = None
        self.directory: Path | None = None
        self.items_file: Path | None = None
        self.started = 0.0
        self.stamp = ''
        self.task: asyncio.Task[None] | None = None
        self.counts: dict[str, int] = dict.fromkeys(LEVELS, 0)
        self.handlers: list[int] = []
        self.lines = 0
        self.closed = False
        self._items: TextIO | None = None
        self._complained: set[str] = set()

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        settings = crawler.settings
        root = settings.get('WEB_REPORT_DIR')
        if not root:
            raise NotConfigured
        o = cls(Path(str(root)), crawler.stats,
                job_id=settings.get('WEB_REPORT_ID'),
                interval=settings.getfloat('WEB_REPORT_INTERVAL'),
                items=settings.getint('WEB_REPORT_ITEMS'),
                log=settings.getbool('WEB_REPORT_LOG'),
                level=settings.get('LOG_LEVEL', 'DEBUG'),
                file_icons=settings.getbool('LOG_FILE_ICON'))
        o.crawler = crawler
        crawler.signals.connect(o.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        crawler.signals.connect(o.item_scraped, signal=signals.item_scraped)
        return o

    def spider_opened(self, spider: Spider) -> None:
        self.spider = spider
        self.started = time.monotonic()
        self.stamp = now()
        directory = self.root / (self.job_id or new_job_id(spider.name or 'spider'))
        self.directory = directory
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._complain('directory', exc, spider)
            self.directory = None
            return
        self.items_file = self.directory / ITEMS_FILE
        # the UI that started this crawl said so already; started anywhere else, this is the
        # only place that does
        if not (self.directory / JOB_FILE).exists():
            self._write_job(spider)
        self.handlers.append(logger.add(self._count, level=0, format='{level.no}'))
        if self.log:
            try:
                self.handlers.append(logger.add(
                    self.directory / LOG_FILE, format=self.formatter, level=self.level,
                    encoding='utf-8', rotation=LOG_ROTATION, retention=LOG_RETENTION))
            except (OSError, ValueError) as exc:
                self._complain(LOG_FILE, exc, spider)
        self.write_status()
        # asleep most of the time: it looks for the stop file, and writes the next snapshot
        self.task = asyncio.create_task(self._keep_writing(directory))

    def spider_closed(self, spider: Spider, reason: str) -> None:
        if self.directory is None:
            return
        self.closed = True
        if self.task is not None:
            # asleep in asyncio.sleep(): it ends there and writes nothing more
            self.task.cancel()
            self.task = None
        self._close_items()
        self.write_status(reason)
        for handler in self.handlers:
            with suppress(ValueError):
                logger.remove(handler)
        self.handlers.clear()

    def item_scraped(self, item: Any, response: Any, spider: Spider) -> None:
        if self.items_file is None or self.closed:
            return
        document = dict(item) if isinstance(item, Mapping) else {'item': item}
        try:
            if self._items is None:
                self._items = open(self.items_file, 'a', encoding='utf-8')
            self._items.write(dumps_compact(document, ensure_ascii=False, default=jsonable) + '\n')
            self._items.flush()  # the UI reads the file while the crawl runs
            self.lines += 1
            if self.lines >= 2 * self.limit:
                self._keep_the_latest()
        except (OSError, TypeError, ValueError) as exc:
            self._complain(ITEMS_FILE, exc, spider)

    def snapshot(self, reason: str | None) -> dict[str, Any]:
        """What the crawl looks like right now."""
        stats = self.stats.get_stats()
        # the responses the HTTP error filter dropped are exceptions in the stats, not failures
        dropped = sum(value for key, value in stats.items()
                      if key.startswith('httperror/ignore/') and isinstance(value, int))
        return {
            'state': 'running' if reason is None else 'closed',
            'spider': self.spider.name if self.spider is not None else None,
            'pid': os.getpid(),
            'started': self.stamp,
            'updated': now(),
            'elapsed': round(time.monotonic() - self.started, 3),
            'reason': reason,
            'log': dict(self.counts),
            'summary': {
                'pages': stats.get('response_received_count', 0),
                'items': stats.get('item_scraped_count', 0),
                'item_dropped': stats.get('item_dropped_count', 0),
                'failed': stats.get('downloader/exception_count', 0) - dropped,
            },
            'stats': stats,
        }

    def write_status(self, reason: str | None = None) -> None:
        if self.directory is None:
            return
        snapshot = self.snapshot(reason)
        try:
            replace_file(self.directory / STATUS_FILE,
                         lambda f: json.dump(snapshot, f, ensure_ascii=False, default=jsonable))
        except OSError as exc:
            self._complain(STATUS_FILE, exc, self.spider)

    async def _keep_writing(self, directory: Path) -> None:
        written = time.monotonic()
        # a look for the stop file every CHECK_INTERVAL seconds at the most, a snapshot every
        # ``interval``: the shorter of the two paces the loop
        pause = min(CHECK_INTERVAL, self.interval) if self.interval > 0 else CHECK_INTERVAL
        while True:
            await asyncio.sleep(pause)
            if (directory / STOP_FILE).exists():
                self._stop_crawl()
                return
            if self.interval > 0 and time.monotonic() - written >= self.interval:
                written = time.monotonic()
                self.write_status()

    def _stop_crawl(self) -> None:
        """End the crawl the way Ctrl+C does: the open spider closes (its in-flight requests
        go back to the scheduler, ``spider_closed`` is sent) and the crawl then ends."""
        engine = getattr(self.crawler, 'engine', None)
        if engine is None:
            return
        spider = getattr(engine, 'spider', None)
        if spider is None:
            return
        self.logger.info("Stopped from the Web UI: found {name} in {directory}",
                         name=STOP_FILE, directory=self.directory, extra={'spider': spider})
        asyncio.create_task(engine.close_spider(spider, reason='shutdown'))

    def _write_job(self, spider: Spider) -> None:
        assert self.directory is not None
        try:
            write_json(self.directory / JOB_FILE, {
                'id': self.directory.name,
                'source': EXTERNAL_SOURCE,
                'spider': spider.name,
                'pid': os.getpid(),
                'started': self.stamp,
                'cwd': os.getcwd(),
                'argv': sys.orig_argv[1:],
                'command': started_with(),
            })
        except OSError as exc:
            self._complain(JOB_FILE, exc, spider)

    def _count(self, message: Any) -> None:
        name = message.record['level'].name
        self.counts[name] = self.counts.get(name, 0) + 1

    def _keep_the_latest(self) -> None:
        """Cut ``items.jsonl`` back to the latest ``limit`` items, so that it stays small
        however long the crawl runs."""
        assert self.items_file is not None
        self._close_items()
        try:
            with open(self.items_file, encoding='utf-8') as f:
                latest = f.readlines()[-self.limit:]
            replace_file(self.items_file, lambda f: f.writelines(latest))
        finally:
            # left closed when it cannot be opened: the next item tries again
            self._open_items()
        self.lines = len(latest)

    def _close_items(self) -> None:
        if self._items is not None:
            with suppress(OSError):
                self._items.close()
            self._items = None

    def _open_items(self) -> None:
        self._close_items()
        if self.items_file is not None:
            try:
                self._items = open(self.items_file, 'a', encoding='utf-8')
            except OSError:
                self._items = None

    def _complain(self, name: str, error: Exception, spider: Spider | None = None) -> None:
        """Say it once: a crawl with thousands of items would say it thousands of times."""
        if name not in self._complained:
            self._complained.add(name)
            self.logger.error("WebReporter could not write {name} in {directory}: {error}",
                              name=name, directory=self.directory, error=error,
                              extra={'spider': spider})
