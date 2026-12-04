"""A copy of every exchange on disk (setting ``SNAPSHOT_DIR``).

Each response is saved with the request that got it, as one pickle file.
``aiofox shell --snapshot FILE`` opens such a file offline, to try selectors
and XPath expressions on a page that was crawled earlier, without touching
the site again.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import pickle
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from anti_header import Headers

from aiofox.exceptions import NotConfigured
from aiofox.http import Request
from aiofox.http.response import Response
from aiofox.http.response.text import TextResponse
from aiofox.utils.headers import plain_headers

# the flags that describe what became of a response since it was downloaded:
# they say nothing about the exchange itself
_TRANSIENT_FLAGS = ('cached', 'fresh', 'snapshot')


def snapshot_name(request: Request) -> str:
    """The file name of the snapshot of *request* (one per method and URL)."""
    digest = hashlib.sha1(f'{request.method} {request.url}'.encode('utf-8')).hexdigest()[:16]
    return f'{digest}.pickle'


def save_snapshot(path: os.PathLike[str] | str, request: Request, response: Response) -> Path:
    """Write *request* and *response* to *path*; a file there already is replaced."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        'request': {'url': request.url, 'method': request.method,
                    'headers': plain_headers(request.headers)},
        'response': {
            'url': response.url, 'status': response.status,
            'headers': plain_headers(response.headers), 'body': response.body,
            'flags': [flag for flag in response.flags if flag not in _TRANSIENT_FLAGS],
        },
    }
    fd, tmp_path = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.', suffix='.part')
    try:
        with os.fdopen(fd, 'wb') as f:
            pickle.dump(entry, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp_path, target)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp_path)
        raise
    return target


def load_snapshot(path: os.PathLike[str] | str) -> TextResponse:
    """The response a snapshot holds, its request attached (``response.request``).

    The response carries the ``snapshot`` flag. Only open snapshots made by a
    crawl you trust: a pickle file runs whatever code it contains.
    """
    with open(path, 'rb') as f:
        entry = pickle.load(f)
    saved = entry['response']
    response = TextResponse(
        url=saved['url'], status=saved['status'], headers=saved['headers'], body=saved['body'],
        flags=[*saved.get('flags', []), 'snapshot'])
    request = entry.get('request') or {}
    response.request = Request(
        request.get('url', saved['url']), method=request.get('method', 'GET'),
        headers=Headers(request.get('headers') or {}))
    return response


class SnapshotMiddleware:
    """Save every response, with its request, under ``SNAPSHOT_DIR``.

    One file per method and URL, named after a hash of both; read them back
    with :func:`load_snapshot`. ``meta["dont_snapshot"] = True`` keeps a
    request out.
    """

    def __init__(self, directory: os.PathLike[str] | str) -> None:
        self.directory = Path(directory)
        self.logger = getattr(self, 'logger', None)

    @classmethod
    def from_crawler(cls, crawler: Any) -> SnapshotMiddleware:
        directory = crawler.settings.get('SNAPSHOT_DIR')
        if not directory:
            raise NotConfigured
        return cls(directory)

    def path_of(self, request: Request) -> Path:
        return self.directory / snapshot_name(request)

    async def process_response(self, request: Request, response: Response, spider: Any) -> Response:
        if request.meta.get('dont_snapshot') or 'snapshot' in response.flags:
            return response
        await asyncio.to_thread(save_snapshot, self.path_of(request), request, response)
        return response
