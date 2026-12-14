"""Download the files an item lists (setting ``FILES_STORE``).

:class:`FilesPipeline` is registered in ``ITEM_PIPELINES``. For every item
it reads the URLs in its ``FILES_URLS_FIELD`` field, downloads them through
the engine (so the downloader middlewares apply) and stores each file under
``FILES_STORE``, named after a hash of its content. The item then holds a
record per stored file in its ``FILES_RESULT_FIELD`` field::

    {
        'url': 'https://example.com/a.pdf',
        'path': 'ab/cd/abcd...ef.pdf',   # relative to FILES_STORE
        'checksum': 'abcd...ef',         # SHA-1 of the content
        'status': 'downloaded',          # or 'uptodate': the file was there already
    }

A file that fails to download is reported and counted; the item goes on
without it.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import mimetypes
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path
from urllib.parse import unquote, urlparse
from typing import TYPE_CHECKING, Any, Self

from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.settings import Settings
from aiofox.utils.headers import get_header
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.http import Response

# content types that say nothing about the file: the URL knows better
_GENERIC_TYPES = {'application/octet-stream', 'binary/octet-stream', 'text/plain'}
_WRITE_ATTEMPTS = 6
_SAFE_EXTENSION = re.compile(r'\.[a-z0-9]{1,10}')
_MAX_STORED = 10000


class FileException(Exception):
    """The download cannot be kept as a file: a bad status code, nothing to store, ..."""


def file_extension(response: Response) -> str:
    """The extension of the downloaded file: after its Content-Type, else after its URL."""
    content_type = get_header(response.headers, 'Content-Type', '').split(';')[0].strip().lower()
    guessed = mimetypes.guess_extension(content_type) if content_type else None
    if guessed and content_type not in _GENERIC_TYPES:
        return guessed if _SAFE_EXTENSION.fullmatch(guessed) else ''
    ext = Path(unquote(urlparse(response.url).path)).suffix.lower()
    if ext and _SAFE_EXTENSION.fullmatch(ext):
        return ext
    return guessed if (guessed and _SAFE_EXTENSION.fullmatch(guessed)) else ''


def _replace(tmp_path: str, target: Path) -> None:
    """Move the temporary file onto *target*, waiting out a file that is busy for an instant.

    On Windows a file is briefly untouchable while another process looks at it
    (an antivirus reading the new file, a second crawler writing the same content).
    """
    for attempt in range(_WRITE_ATTEMPTS):
        try:
            os.replace(tmp_path, target)
            return
        except PermissionError:
            if attempt == _WRITE_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


class FilesPipeline:
    """Store the files an item lists, one file per content.

    Every file goes to ``<store>/<ab>/<cd>/<sha1>.<ext>``: two URLs serving
    the same content share one file, and a file that is there already is not
    written again. A URL downloaded earlier in the crawl is not downloaded
    again either. A file that fails is logged and counted (``file_error_count``),
    the item goes on without it.

    Settings: ``FILES_STORE`` (required), ``FILES_URLS_FIELD``,
    ``FILES_RESULT_FIELD``, ``CONCURRENT_MEDIA_REQUESTS``. An ``Item`` class
    must declare the result field (``files = Field(py_type=list)``).

    The hooks may be overridden. A URL is downloaded once for every item
    listing it, so a hook that looks at the item sees the first one that
    asked for the URL.
    """

    media_name = 'file'
    store_setting = 'FILES_STORE'
    urls_setting = 'FILES_URLS_FIELD'
    result_setting = 'FILES_RESULT_FIELD'
    DEFAULT_URLS_FIELD = 'file_urls'
    DEFAULT_RESULT_FIELD = 'files'

    def __init__(self, store: str | Path, crawler: Crawler | None = None, download_func: Any = None) -> None:
        self.store = Path(store)
        # typed loose: ``crawler.engine`` only exists once the crawl has started
        self.crawler: Any = crawler
        # resolved when needed: the engine does not exist while pipelines are built
        self.download_func = download_func
        self.settings = settings = crawler.settings if crawler is not None else Settings()
        self.urls_field = settings.get(self.urls_setting) or self.DEFAULT_URLS_FIELD
        self.result_field = settings.get(self.result_setting) or self.DEFAULT_RESULT_FIELD
        self.logger = getattr(self, 'logger', None) or _module_logger
        self._limit = asyncio.Semaphore(max(1, settings.getint('CONCURRENT_MEDIA_REQUESTS', 16)))
        self._tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}   # url -> the download in flight, shared by every item asking for it
        self._stored: OrderedDict[str, dict[str, Any]] = OrderedDict()  # url -> the record of the download that succeeded in this crawl
        self._write_lock = threading.Lock()  # one file written at a time, by this pipeline

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        store = crawler.settings.get(cls.store_setting)
        if not store:
            raise NotConfigured(f'{cls.store_setting} is not set')
        return cls(store, crawler=crawler)

    # -- the pipeline --------------------------------------------------------

    async def process_item(self, item: Any, spider: Any) -> Any:
        raw_listed = item.get(self.urls_field) or ()
        listed = (raw_listed,) if isinstance(raw_listed, (str, bytes)) else raw_listed
        self._count(f'{self.media_name}_dupe_count', len(listed) - len(set(listed)), spider)
        requests = self.get_media_requests(item, spider) or []
        results = await asyncio.gather(*(self._result(request, item, spider) for request in requests))
        if not results:
            return item
        self._count(f'{self.media_name}_count', len(results), spider)
        return self.item_completed(list(results), item, spider)

    async def close_spider(self, spider: Any) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- hooks ---------------------------------------------------------------

    def get_media_requests(self, item: Any, spider: Any) -> list[Request]:
        """The requests for the files of *item*: one per distinct URL, in order."""
        raw_listed = item.get(self.urls_field) or ()
        listed = (raw_listed,) if isinstance(raw_listed, (str, bytes)) else raw_listed
        return [Request(url) for url in dict.fromkeys(listed)]

    def media_content(self, request: Request, response: Response, item: Any = None) -> bytes:
        """The bytes to store for *response*; raise :class:`FileException` to refuse it."""
        return response.body

    def file_path(self, request: Request, response: Response, item: Any = None) -> str:
        """Where the downloaded file goes, relative to the store."""
        checksum = hashlib.sha1(response.body).hexdigest()
        return f'{checksum[:2]}/{checksum[2:4]}/{checksum}{file_extension(response)}'

    def media_downloaded(self, result: dict[str, Any], request: Request, response: Response,
                         item: Any = None) -> dict[str, Any]:
        """Adjust the *result* record once the file is stored (add thumbnails, ...)."""
        return result

    def item_completed(self, results: list[tuple[Any, bool]], item: Any, spider: Any) -> Any:
        """Add the stored files to *item*.

        *results* holds one ``(record, True)`` per stored file and one
        ``(exception, False)`` per failure, in the order of the requests.
        """
        records = [record for record, ok in results if ok]
        try:
            item[self.result_field] = records
        except KeyError as exc:
            raise KeyError(
                f'{type(item).__name__} has no field for the downloaded files: declare '
                f'`{self.result_field} = Field(py_type=list)` on it, or change '
                f'{self.result_setting}') from exc
        return item

    # -- downloading ---------------------------------------------------------

    async def _result(self, request: Request, item: Any, spider: Any) -> tuple[Any, bool]:
        try:
            record = await self._record(request, item, spider)
        except Exception as exc:
            self._count(f'{self.media_name}_error_count', 1, spider)
            self.logger.warning(
                "{Media} (download-error): Error downloading {request} - {error}",
                **{'Media': self.media_name.capitalize(), 'request': request, 'error': exc},
                extra={'spider': spider})
            return exc, False
        # every item gets its own copy: a pipeline may add to the record afterwards
        return dict(record), True

    async def _record(self, request: Request, item: Any, spider: Any) -> dict[str, Any]:
        """The record for the file of *request*, downloaded once for every item wanting it."""
        url = request.url
        done = self._stored.get(url)
        if done is not None:
            self._stored.move_to_end(url)
            if (self.store / done['path']).exists():
                self._count(f'{self.media_name}_uptodate_count', 1, spider)
                return {**done, 'status': 'uptodate'}
        task = self._tasks.get(url)
        if task is None:
            task = asyncio.create_task(self._download(request, item, spider))
            self._tasks[url] = task
            # shielded below: an item giving up must not cancel a download other items share
            task.add_done_callback(functools.partial(self._forget, url))
        return await asyncio.shield(task)

    def _forget(self, url: str, task: asyncio.Task[dict[str, Any]]) -> None:
        self._tasks.pop(url, None)

    async def _download(self, request: Request, item: Any, spider: Any) -> dict[str, Any]:
        download = self.download_func or self.crawler.engine.download
        async with self._limit:
            response = await download(request, spider)
        record = await asyncio.to_thread(self._store, request, response, item)
        self._stored[request.url] = record
        self._stored.move_to_end(request.url)
        if len(self._stored) > _MAX_STORED:
            self._stored.popitem(last=False)
        self._count(f'{self.media_name}_{record["status"]}_count', 1, spider)
        self.logger.debug("{Media} ({status}): {path} from {request}",
                          **{'Media': self.media_name.capitalize(), 'status': record['status'],
                             'path': record['path'], 'request': request},
                          extra={'spider': spider})
        return record

    def _store(self, request: Request, response: Response, item: Any) -> dict[str, Any]:
        """Store what *response* holds; runs in a worker thread."""
        if not 200 <= response.status < 300:
            raise FileException(f'HTTP status {response.status}')
        content = self.media_content(request, response, item)
        if not content:
            raise FileException('empty response')
        checksum = hashlib.sha1(content).hexdigest()
        path = self.file_path(request, response=response, item=item)
        written = self._write(path, content)
        result = {
            'url': request.url,
            'path': path,
            'checksum': checksum,
            'status': 'downloaded' if written else 'uptodate',
        }
        result = self.media_downloaded(result, request, response, item)
        return result

    def _write(self, path: str, data: bytes) -> bool:
        """Write *data* to ``<store>/<path>``; ``False`` when the file was there already.

        The data goes to a temporary name first: an interrupted write never
        leaves a half file under the name of its content. Two threads of this
        pipeline never write the same file at once (another process might).
        """
        target = self.store / path
        with self._write_lock:
            if target.exists():
                return False
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.part')
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(data)
                _replace(tmp_path, target)
            except BaseException:
                with suppress(OSError):
                    os.remove(tmp_path)
                raise
            return True

    def _count(self, key: str, count: int, spider: Any) -> None:
        stats = getattr(self.crawler, 'stats', None)
        if count and stats is not None:
            stats.inc_value(key, count=count, spider=spider)

    def __repr__(self) -> str:
        return f'<{type(self).__name__}: {self.store}>'
