"""Shards: which queue of a crawl split in shards a request belongs to.

A crawl run on several nodes can be split in *shards*: one queue per shard in
Redis, each served by one node (``aiofox.core.scheduler.redis.ShardedRedisScheduler``).
Every node puts each request it finds into the queue of the request's shard, and
finds that shard the way every other node does: from the request alone, with a
hash that is the same on every machine. No node has to ask another, and the
duplicate filter is one for the whole crawl, as it is without shards.

Whoever feeds the queues from outside a crawl uses the same two functions.

See ``doc/distributed.md``.
"""
from __future__ import annotations

import hashlib

from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from aiofox.dupefilters import request_fingerprint

if TYPE_CHECKING:
    from aiofox.http import Request

# what may decide the shard of a request (``SHARD_BY``)
SHARD_BY = ('domain', 'request')


class _AsRequest:
    """What ``request_fingerprint`` reads of a request, for one given as a
    mapping (the way a producer outside a crawl gives it)."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.method = data.get('method', 'GET')
        self.url = data.get('url') or ''
        self.json = data.get('json')
        self.body = data.get('body')


def shard_key(request: Any, by: str = 'domain') -> str:
    """What decides the shard of *request*: with ``'domain'`` the key of its
    download slot (``meta['download_slot']``, or else its host name), with
    ``'request'`` its fingerprint (method, URL and payload).

    *request* is a ``Request`` or the mapping a producer gives the queue.
    """
    if by == 'request':
        return request_fingerprint(cast('Request', _AsRequest(request) if isinstance(request, dict) else request))
    if by != 'domain':
        raise ValueError(f'SHARD_BY must be one of {", ".join(repr(choice) for choice in SHARD_BY)}, not {by!r}')
    if isinstance(request, dict):
        url, meta = request.get('url') or '', request.get('meta') or {}
    else:
        url, meta = request.url, request.meta
    # the key of the downloader's slot: one host keeps one shard, so also one
    # concurrency and one delay
    return meta.get('download_slot') or (urlsplit(url).hostname or '').lower()


def shard_of(request: Any, count: int, by: str = 'domain') -> int:
    """The shard, in ``range(count)``, that *request* belongs to.

    The hash is ``hashlib``'s, not Python's ``hash()``: the latter differs from
    one process to the next, and every node must find the same shard.
    """
    if count <= 1:
        return 0
    digest = hashlib.blake2b(shard_key(request, by).encode('utf-8'), digest_size=8).digest()
    return int.from_bytes(digest, 'big') % count


def shard_queue_key(key: str, shard: int, count: int) -> str:
    """The Redis key of the queue of shard *shard* among *count*: ``<key>:<shard>``.

    With a single shard the crawl is not split, and the key is *key* itself:
    the queues are then the ones ``RedisScheduler`` uses.
    """
    return key if count <= 1 else f'{key}:{shard}'
