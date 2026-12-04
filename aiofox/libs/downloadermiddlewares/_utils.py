"""Helpers shared by the built-in downloader middlewares."""
from __future__ import annotations

import inspect
import random
from typing import Any

from anti_header import Headers

from aiofox.utils.othtypes import urlparse_cached

DOWNLOAD_SLOT = 'download_slot'  # the meta key Downloader keys its slots on


def headers_of(request: Any) -> Headers:
    """The headers of *request* as an ``anti_header.Headers``.

    A Request built without headers keeps a plain dict there. The HTTP handlers
    and the downloader stats expect ``Headers`` as soon as a middleware added
    something to them, so the dict is converted first.
    """
    headers = request.headers
    if not hasattr(headers, 'setlist'):
        headers = request.headers = Headers(dict(headers) if headers else None)
    return headers


def slot_key(request: Any) -> str:
    """The download slot a request belongs to.

    Middlewares that rotate a header keep one value per slot, so a site keeps
    seeing the same browser identity during a crawl.
    """
    return request.meta.get(DOWNLOAD_SLOT) or urlparse_cached(request).hostname or ''


async def resolve_value(spec: Any, request: Any, spider: Any, cache: dict[str, Any]) -> Any:
    """The value a rotating header setting gives to *request*.

    ``spec`` is a plain value, a ``callable(request, spider)`` (which may be a
    coroutine function), or a list: one item is then picked per download slot
    and remembered in *cache* for the whole crawl.
    """
    if callable(spec):
        value = spec(request, spider)
        if inspect.isawaitable(value):
            value = await value
        return value
    if isinstance(spec, (list, tuple)):
        key = slot_key(request)
        value = cache.get(key)
        if value is None:
            value = random.choice(spec)
            cache[key] = value
        return value
    return spec
