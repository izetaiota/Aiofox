"""Where the cached responses are kept."""
from __future__ import annotations

import os
import pickle
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from aiofox.http import TextResponse
from aiofox.utils.headers import get_all

# the flags the middleware adds to a response it serves: they are not part of the cached response
_CACHE_FLAGS = ('cached', 'fresh')


def _plain_headers(headers) -> dict:
    """*headers* as a plain dict of bytes: independent of the library that produced it."""
    return {
        str(name).encode('utf-8'): ', '.join(get_all(headers, name)).encode('utf-8')
        for name in headers.keys()
    }


class FileSystemCacheStorage:
    """One pickled file per response, under ``HTTPCACHE_DIR/<spider>/<aa>/<rest of the key>``.

    Each file is written to a temporary name first and renamed into place, so
    an interrupted write never leaves a half response behind.
    """

    def __init__(self, settings):
        self.basedir = Path(settings.get('HTTPCACHE_DIR') or 'httpcache')

    def _path(self, spider, key) -> Path:
        return self.basedir / spider.name / key[:2] / key[2:]

    def retrieve_response(self, spider, key):
        """The cached response for *key*, or ``None`` when there is none.

        Whether it may still be used is not decided here: that is the policy's
        job, with the ``cached_at`` attribute of the response.
        """
        try:
            with open(self._path(spider, key), 'rb') as f:
                entry = pickle.load(f)
        except (OSError, pickle.PickleError, EOFError, AttributeError, ImportError, IndexError,
                KeyError, TypeError):
            return None
        try:
            response = TextResponse(url=entry['url'], status=entry['status'],
                                    headers=entry['headers'], body=entry['body'],
                                    flags=entry['flags'])
        except (TypeError, ValueError, KeyError):
            return None
        # when it was stored: the policy tells fresh responses from stale ones with it
        response.cached_at = entry['created']
        return response

    def store_response(self, spider, key, response) -> None:
        """Write *response* under *key*."""
        path = self._path(spider, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            'status': response.status,
            'url': response.url,
            'headers': _plain_headers(response.headers),
            'body': response.body,
            'flags': [flag for flag in response.flags if flag not in _CACHE_FLAGS],
            'created': time.time(),
        }
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=f'{key}.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'wb') as f:
                pickle.dump(entry, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_path, path)
        except BaseException:
            with suppress(OSError):
                os.remove(tmp_path)
            raise
