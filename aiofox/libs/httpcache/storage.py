"""Where the cached responses are kept."""
from __future__ import annotations

import os
import pickle
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiofox.http import TextResponse
from aiofox.utils.headers import plain_headers

if TYPE_CHECKING:
    from aiofox.http.response import Response
    from aiofox.settings import Settings
    from aiofox.spider import Spider

# the flags the middleware adds to a response it serves: they are not part of the cached response
_CACHE_FLAGS = ('cached', 'fresh')


def cache_entry(response: Response) -> dict[str, Any]:
    """What is stored of *response*: its status, URL, headers (a dict of bytes),
    body and flags, and when it is stored. The flags the cache itself adds are left out."""
    return {
        'status': response.status,
        'url': response.url,
        'headers': plain_headers(response.headers),
        'body': response.body,
        'flags': [flag for flag in response.flags if flag not in _CACHE_FLAGS],
        'created': time.time(),
    }


def response_from_entry(entry: dict[str, Any]) -> TextResponse | None:
    """The response an entry describes, or ``None`` when it does not describe one
    (not written by a cache storage, or damaged). ``cached_at`` says when it was stored."""
    try:
        response = TextResponse(url=entry['url'], status=entry['status'],
                                headers=entry['headers'], body=entry['body'],
                                flags=entry['flags'])
        # when it was stored: the policy tells fresh responses from stale ones with it
        response.cached_at = float(entry['created'])
    except (TypeError, ValueError, KeyError, AttributeError):
        return None
    return response


class CacheStorage:
    """Keep the cached responses: the storage hook of the cache.

    ``HTTPCACHE_STORAGE`` may name any class that takes the settings in its
    constructor and implements the two methods below, as
    :class:`FileSystemCacheStorage` and :class:`RedisCacheStorage` do. Both
    are called from a worker thread, so they may block and must not touch the
    event loop.

    A storage that cannot do its work may say so in ``errors`` (how many times
    it could not): the middleware counts that in the ``httpcache/error`` stat
    and the crawl goes on.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def retrieve_response(self, spider: Spider, key: str) -> TextResponse | None:
        """The cached response for *key*, or ``None`` when there is none.

        Whether it may still be used is not decided here: that is the policy's
        job, with the ``cached_at`` attribute of the response.
        """
        raise NotImplementedError

    def store_response(self, spider: Spider, key: str, response: Response) -> None:
        """Store *response* under *key*."""
        raise NotImplementedError

    def close(self) -> None:
        """Let go of what the storage holds: called when the spider closes."""


class FileSystemCacheStorage(CacheStorage):
    """One pickled file per response, under ``HTTPCACHE_DIR/<spider>/<aa>/<rest of the key>``.

    Each file is written to a temporary name first and renamed into place, so
    an interrupted write never leaves a half response behind.
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.basedir = Path(settings.get('HTTPCACHE_DIR') or 'httpcache')

    def _path(self, spider: Any, key: str) -> Path:
        return self.basedir / spider.name / key[:2] / key[2:]

    def retrieve_response(self, spider: Spider, key: str) -> TextResponse | None:
        try:
            with open(self._path(spider, key), 'rb') as f:
                entry = pickle.load(f)
        except (OSError, pickle.PickleError, EOFError, AttributeError, ImportError, IndexError,
                KeyError, TypeError):
            return None
        return response_from_entry(entry)

    def store_response(self, spider: Spider, key: str, response: Response) -> None:
        """Write *response* under *key*."""
        path = self._path(spider, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = cache_entry(response)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f'{key}.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'wb') as f:
                pickle.dump(entry, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_path, path)
        except BaseException:
            with suppress(OSError):
                os.remove(tmp_path)
            raise
