"""Each node of a crawl says how it is doing, in Redis, for ``aiofox nodes`` to show.

A node writes one small hash, ``<NODE_STATUS_KEY><node id>``, every
``NODE_STATUS_INTERVAL`` seconds: its host, pid, shard, status and what it
scraped so far. The hash lives three intervals and is refreshed each time, so
a node that stops writing (it crashed) leaves the list by itself; a node that
finished writes one last time and is kept for ``NODE_STATUS_TTL`` seconds.

Off unless ``NODE_STATUS_ENABLED`` is set. See ``doc/distributed.md``.
"""
from __future__ import annotations

import asyncio
import math
import os
import socket
import uuid

from contextlib import suppress
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from aiofox import signals
from aiofox.exceptions import NotConfigured
from aiofox.queue.redis import create_redis_client
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from typing import Self

    from aiofox.crawler import Crawler
    from aiofox.spider import Spider

RUNNING = 'running'
SPIDER = '%(spider)s'  # the spider's name in NODE_STATUS_KEY
# what is stored as text and read back as a number
NUMBERS = ('pid', 'elapsed', 'pages', 'items', 'failed')


def default_node_id() -> str:
    """Tell this node apart from the others of the crawl: host, process, a random suffix."""
    return f'{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}'


def node_key(base: str, node_id: str) -> str:
    """The Redis key of the status of node *node_id*, under the prefix *base*."""
    return f'{base}{node_id}'


def base_of(template: str, spider: str) -> str:
    """The key prefix of the nodes of *spider*: the template with its name in it."""
    return template % {'spider': spider}


def spider_of(base: str, template: str) -> str:
    """The name of the spider whose nodes are under *base*.

    With ``%(spider)s`` in the template it is what precedes, in *base*, what
    follows the name in the template; a template without it is one prefix for
    every spider, and then so is the name.
    """
    name, marker, rest = template.partition(SPIDER)
    return base[:-len(rest)] if marker and rest else (base[len(name):] if marker else name)


def bases_in(server: Any, template: str) -> list[str]:
    """The key prefix of every spider that has a node in Redis, sorted.

    The nodes are found by what follows the spider's name in the template
    (``:nodes:`` with the default ``NODE_STATUS_KEY``): every key that has it
    is a node's, and what precedes it is a spider.
    """
    _, marker, rest = template.partition(SPIDER)
    if not marker or not rest:
        # one prefix for every spider, or nothing to tell a node's key by
        return [template] if not marker else []
    bases: set[str] = set()
    for key in server.scan_iter(match=f'*{rest}*'):
        key = _text(key)
        at = key.rfind(rest)
        if at >= 0:
            bases.add(key[:at + len(rest)])
    return sorted(bases)


def nodes_in(server: Any, base: str) -> list[dict[str, Any]]:
    """The nodes whose key starts with *base*, by node id; empty when there is none."""
    keys = sorted(_text(key) for key in server.scan_iter(match=f'{base}*'))
    if not keys:
        return []
    pipe = server.pipeline()
    for key in keys:
        pipe.hgetall(key)
    nodes: list[dict[str, Any]] = []
    for key, fields in zip(keys, pipe.execute()):
        if not fields:
            # it expired between the scan and the read
            continue
        node: dict[str, Any] = {_text(name): _text(value) for name, value in fields.items()}
        for name in NUMBERS:
            node[name] = int(node.get(name) or 0)
        shard = node.get('shard')
        node['shard'] = int(shard) if shard not in (None, '') else None
        nodes.append(node)
    return nodes


def read_nodes(server: Any, template: str, spider: str | None = None) -> list[tuple[str, list[dict[str, Any]]]]:
    """``(spider, its nodes)`` for the spider named, or for every spider that has nodes."""
    if spider is not None:
        return [(spider, nodes_in(server, base_of(template, spider)))]
    return [(spider_of(base, template), nodes_in(server, base)) for base in bases_in(server, template)]


def _text(value: Any) -> str:
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else str(value)


def _count(stats: dict[str, Any], name: str) -> int:
    value = stats.get(name)
    return value if isinstance(value, int) else 0


def _dropped(stats: dict[str, Any]) -> int:
    """The responses the HTTP error filter dropped: exceptions in the stats, not failures."""
    return sum(value for key, value in stats.items() if key.startswith('httperror/ignore/') and isinstance(value, int))


class NodeStatus:
    """Writes the status of this node while the spider is open, and once more when it closes.

    Best effort: when Redis cannot be reached the crawl goes on, and one warning
    says so per outage.
    """

    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any

    def __init__(self, server: Any, base: str, stats: Any = None, node_id: str | None = None,
                 shard: int | None = None, interval: float = 5.0, ttl: float = 3600.0) -> None:
        self.server = server
        self.base = base
        self.stats = stats
        self.node_id = node_id or default_node_id()
        self.shard = shard
        self.interval = float(interval)
        self.ttl = float(ttl)
        self.key = node_key(base, self.node_id)
        self.task: asyncio.Task[None] | None = None
        self.started: datetime | None = None
        self._warned = False

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        settings = crawler.settings
        if not settings.getbool('NODE_STATUS_ENABLED'):
            raise NotConfigured
        interval = settings.getfloat('NODE_STATUS_INTERVAL', 5)
        if not interval or interval <= 0:
            raise NotConfigured
        redis_tcp = settings.get('REDIS_URI') or settings.get('REDIS_TCP')
        node = cls(create_redis_client(redis_tcp),
                   settings.get('NODE_STATUS_KEY') % {'spider': crawler.spider.name},
                   stats=crawler.stats, shard=settings.get('SHARD_ID'),
                   interval=interval, ttl=settings.getfloat('NODE_STATUS_TTL', 3600))
        crawler.signals.connect(node.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(node.spider_closed, signal=signals.spider_closed)
        return node

    def spider_opened(self, spider: Spider) -> None:
        self.started = datetime.now(timezone.utc)
        self.task = asyncio.create_task(self._keep_posting(spider))

    async def _keep_posting(self, spider: Spider) -> None:
        while True:
            await self.post(spider, RUNNING, live_for=3 * self.interval)
            await asyncio.sleep(self.interval)

    async def post(self, spider: Spider, status: str, live_for: float) -> bool:
        """Write the status of this node and make it live *live_for* seconds.

        Returns whether Redis took it.
        """
        try:
            await self.server.hset(self.key, mapping=self.status(spider, status))
            # rounded up: an interval under a second still gets a whole one
            await self.server.expire(self.key, math.ceil(live_for))
        except Exception as exc:
            if not self._warned:
                self._say("Could not write the node status to Redis: {exc}", spider, exc=exc)
                self._warned = True
            return False
        self._warned = False
        return True

    def status(self, spider: Spider, status: str, when: datetime | None = None) -> dict[str, Any]:
        """What is written about this node: what it is, and what it scraped so far."""
        when = when or datetime.now(timezone.utc)
        stats = self.stats.get_stats() if self.stats is not None else {}
        # the responses the HTTP error filter dropped are exceptions in the stats, not failures
        return {
            'node': self.node_id,
            'host': socket.gethostname(),
            'pid': os.getpid(),
            'shard': '' if self.shard is None else self.shard,
            'status': status,
            'started': self.started.isoformat(timespec='seconds') if self.started else '',
            'updated': when.isoformat(timespec='seconds'),
            'elapsed': int((when - self.started).total_seconds()) if self.started else 0,
            'pages': _count(stats, 'response_received_count'),
            'items': _count(stats, 'item_scraped_count'),
            'failed': _count(stats, 'downloader/exception_count') - _dropped(stats),
        }

    async def spider_closed(self, spider: Spider, reason: str | None) -> None:
        if self.task is not None:
            task, self.task = self.task, None
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        # kept for longer: `aiofox nodes` shows how the crawl ended
        await self.post(spider, reason or 'closed', live_for=self.ttl)
        await self.server.aclose()

    def _say(self, message: str, spider: Spider | None, **fields: Any) -> None:
        logger = getattr(self, 'logger', None) or _module_logger
        logger.warning(message, **fields, extra={'spider': spider})
