"""Export scraped items to feeds (files or stdout) configured by ``FEEDS``.

``FEEDS`` maps a URI to its options::

    FEEDS = {
        'items.jsonl': {'format': 'jsonlines'},
        'items-%(name)s.csv': {'format': 'csv', 'overwrite': True, 'fields': ['url', 'title']},
    }

Supported URIs are local file paths and ``-`` (standard output). The CLI
options ``-o`` / ``-O`` / ``-t`` write into the same setting.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

from typing import TYPE_CHECKING, Any

from aiofox import signals
from aiofox.exceptions import NotConfigured, UsageError
from aiofox.exporters import CsvItemExporter, JsonLinesItemExporter
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.spider import Spider

FEED_FORMAT_EXPORTERS = {
    'jsonlines': JsonLinesItemExporter,
    'csv': CsvItemExporter,
}
FEED_FORMAT_ALIASES = {
    'json': 'jsonlines',
    'jl': 'jsonlines',
    'jsonl': 'jsonlines',
    'jsonlines': 'jsonlines',
    'ndjson': 'jsonlines',
    'csv': 'csv',
}
FEED_EXTENSION_FORMATS = {
    '.json': 'jsonlines',
    '.jl': 'jsonlines',
    '.jsonl': 'jsonlines',
    '.ndjson': 'jsonlines',
    '.csv': 'csv',
}


def feed_supports_uri(uri: str) -> bool:
    return uri == '-' or not _split_scheme(uri)


def feed_format_from_file_uri(uri: str) -> str | None:
    """Format inferred from a file extension, or ``None`` when unknown."""
    return FEED_EXTENSION_FORMATS.get(os.path.splitext(uri)[1].lower())


def normalize_feed_format(feed_format: str) -> str:
    """Map a format name (including aliases such as ``json``) to a canonical one."""
    feed_format = feed_format.lower()
    if feed_format not in FEED_FORMAT_ALIASES:
        raise UsageError(
            f"Unrecognized output format '{feed_format}', expected one of: "
            f"{', '.join(sorted(FEED_FORMAT_ALIASES))}")
    return FEED_FORMAT_ALIASES[feed_format]


def _split_scheme(uri: str) -> str | None:
    return uri.split('://', 1)[0].lower() if '://' in uri else None


class _Feed:
    __slots__ = ('uri', 'format', 'file', 'exporter', 'itemcount', 'path', 'remove_if_empty', 'stdout')

    def __init__(self, uri: str, feed_format: str) -> None:
        self.uri = uri
        self.format = feed_format
        self.file: Any = None
        self.exporter: Any = None
        self.itemcount = 0
        self.path: Any = None
        self.remove_if_empty = False
        self.stdout = False


class FeedExporter:
    """Extension feeding every scraped item into the exporters named by ``FEEDS``.

    Listens to the ``item_scraped`` signal, so items dropped by a pipeline are
    never exported.
    """

    def __init__(self, crawler: Crawler) -> None:
        self.settings = crawler.settings
        self.stats = crawler.stats
        self.logger = getattr(self, 'logger', None) or _module_logger
        self.feeds: dict[str, _Feed] = {}

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        if not crawler.settings.getbool('FEED_ENABLED'):
            raise NotConfigured
        o = cls(crawler)
        crawler.signals.connect(o.open_spider, signal=signals.spider_opened)
        crawler.signals.connect(o.close_spider, signal=signals.spider_closed)
        crawler.signals.connect(o.item_scraped, signal=signals.item_scraped)
        return o

    # -- feeds ---------------------------------------------------------------

    def _feed_format(self, uri: str, options: dict[str, Any]) -> str:
        feed_format = options.get('format')
        if not feed_format:
            feed_format = feed_format_from_file_uri(uri)
            if feed_format is None:
                raise UsageError(
                    f"Unrecognized output format for feed '{uri}'; set its 'format' option "
                    f"(or use -t on the command line)")
        return normalize_feed_format(feed_format)

    @staticmethod
    def _apply_uri_params(uri: str, spider: Spider) -> str:
        if '%(' in uri:
            uri = uri % {'name': spider.name, 'time': datetime.now().strftime('%Y-%m-%dT%H-%M-%S')}
        return uri

    def _open_feed(self, uri: str, options: dict[str, Any], spider: Spider) -> _Feed:
        if uri in self.feeds:
            raise UsageError(f"Feed '{uri}' is configured more than once")
        feed_format = self._feed_format(uri, options)
        feed = _Feed(uri, feed_format)
        feed.stdout = uri == '-'
        exporter_kwargs: dict[str, Any] = {
            'encoding': options.get('encoding', 'utf-8'),
            'fields': options.get('fields'),
            'export_empty_fields': options.get('export_empty_fields', False),
        }
        exporter_kwargs = {k: v for k, v in exporter_kwargs.items() if v is not None}

        if feed.stdout:
            for opened in self.feeds.values():
                if opened.stdout:
                    raise UsageError('Only one feed can write to standard output ("-")')
            feed.file = sys.stdout.buffer
        else:
            feed.path = uri
            existed = os.path.exists(feed.path) and os.path.getsize(feed.path) > 0
            feed.remove_if_empty = not options.get('store_empty', True) and not existed
            feed.file = open(feed.path, 'wb' if options.get('overwrite', False) else 'ab')
        feed.exporter = FEED_FORMAT_EXPORTERS[feed_format](feed.file, **exporter_kwargs)
        feed.exporter.start_exporting()
        self.feeds[uri] = feed
        self.logger.info(
            "Exporting scraped items to {uri} (format: {format})",
            **{'uri': uri, 'format': feed_format}, extra={'spider': spider})
        return feed

    # -- signal handlers -------------------------------------------------------

    def open_spider(self, spider: Spider) -> None:
        for uri, options in self.settings.getdict('FEEDS').items():
            uri = self._apply_uri_params(uri, spider)
            if not feed_supports_uri(uri):
                raise UsageError(
                    f"Unsupported feed URI '{uri}': only local files and '-' (stdout) are supported")
            self._open_feed(uri, options if isinstance(options, dict) else {}, spider)

    def item_scraped(self, item: Any, spider: Spider) -> None:
        for feed in self.feeds.values():
            feed.exporter.export_item(item)
            feed.itemcount += 1
            self.stats.inc_value(f'feedexport/success_count/{feed.uri}', spider=spider)

    def close_spider(self, spider: Spider, reason: str) -> None:
        for uri, feed in self.feeds.items():
            feed.exporter.finish_exporting()
            if not feed.stdout:
                feed.file.close()
                if feed.remove_if_empty and feed.itemcount == 0:
                    os.remove(feed.path)
            self.logger.info(
                "Feed exporter finished: exported {count} items to {uri}",
                **{'count': feed.itemcount, 'uri': uri}, extra={'spider': spider})
        self.feeds.clear()
