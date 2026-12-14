"""Asynchronous priority queue on a Redis sorted set.

The queue is one ZSET (higher ``Request.priority`` first). A request is not
lost when a worker dies after taking it: :meth:`PriorityQueue.pop` moves the
requests it returns to that worker's own *in-flight* set, and they leave it
only when the worker acknowledges them (:meth:`PriorityQueue.finish`).

Every worker refreshes a heartbeat (:meth:`PriorityQueue.heartbeat`). A worker
whose heartbeat expired is dead, and nothing will acknowledge its requests any
more: :meth:`PriorityQueue.recover` puts all of them back into the queue. The
requests of a living worker are only given back when they stayed in flight
longer than the in-flight timeout (that worker is probably stuck).

Keys, for a queue named ``key``::

    key                     the queue:            request -> -priority
    key:workers             the workers:          worker id -> last heartbeat
    key:inflight:<id>       in flight per worker: request -> time taken
    key:starts              the start requests taken by the workers of the crawl, one field each
"""
from __future__ import annotations

import hashlib
import os
import socket
import time
import uuid
import weakref

from typing import TYPE_CHECKING, Any

from redis.asyncio import BlockingConnectionPool, Redis

from aiofox.queue import BaseQueue
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from aiofox.spider import Spider

INFLIGHT_PREFIX = ':inflight:'
WORKERS_SUFFIX = ':workers'
STARTS_SUFFIX = ':starts'

# Take the first ARGV[1]+1 requests out of the queue, register them as in flight
# for ARGV[3] and refresh that worker's heartbeat. One script, so that no crash
# can happen between the steps.
_POP_SCRIPT = """
local items = redis.call('ZRANGE', KEYS[1], 0, tonumber(ARGV[1]))
if #items > 0 then
    redis.call('ZREMRANGEBYRANK', KEYS[1], 0, tonumber(ARGV[1]))
    for _, item in ipairs(items) do
        redis.call('ZADD', KEYS[2], ARGV[2], item)
    end
end
redis.call('ZADD', KEYS[3], ARGV[2], ARGV[3])
return items
"""

# Give the in-flight requests back to the queue: all those of the workers whose
# heartbeat is older than ARGV[2] seconds (they are dead), and those of the
# living workers taken more than ARGV[3] seconds ago (they are probably stuck).
_RECOVER_SCRIPT = """
local function put_back(inflight, newest)
    local items = redis.call('ZRANGEBYSCORE', inflight, '-inf', newest)
    for _, item in ipairs(items) do
        local score = 0
        local ok, data = pcall(cjson.decode, item)
        if ok then
            local priority = tonumber(data['priority'])
            if priority then score = -priority end
        end
        redis.call('ZADD', KEYS[1], score, item)
    end
    if #items > 0 then
        redis.call('ZREMRANGEBYSCORE', inflight, '-inf', newest)
    end
    return #items
end

local moved = 0
for _, worker in ipairs(redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', ARGV[1] - ARGV[2])) do
    moved = moved + put_back(ARGV[4] .. worker, '+inf')
    redis.call('DEL', ARGV[4] .. worker)
    redis.call('ZREM', KEYS[2], worker)
end
local timeout = tonumber(ARGV[3])
if timeout > 0 then
    for _, worker in ipairs(redis.call('ZRANGE', KEYS[2], 0, -1)) do
        moved = moved + put_back(ARGV[4] .. worker, ARGV[1] - timeout)
    end
end
return moved
"""

# Put the start request ARGV[3] into the queue (KEYS[1], at the score ARGV[1]) and take it for
# the crawl (KEYS[2], told by ARGV[2]), unless a worker of the crawl took it already; ARGV[4]
# is for how long what was taken stays taken without a heartbeat. Every worker of a crawl runs
# start_requests(), so without this the start page would be fetched once per worker that
# starts after the first one took it. One script, so that a worker dying in between cannot
# leave the request taken and not in the queue.
_PUSH_START_SCRIPT = """
if redis.call('HEXISTS', KEYS[2], ARGV[2]) == 1 then
    return 0
end
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[3])
redis.call('HSET', KEYS[2], ARGV[2], 1)
if redis.call('TTL', KEYS[2]) < 0 then
    redis.call('EXPIRE', KEYS[2], ARGV[4])
end
return 1
"""


def default_worker_id() -> str:
    """Tell this worker apart from the others sharing the queue."""
    return f'{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}'


def create_redis_client(redis_tcp: str | dict[str, Any]) -> Redis:
    """Build an async Redis client for the connection described by *redis_tcp*.

    *redis_tcp* is a connection URL (``REDIS_URI``) or a dict of keyword
    arguments for the client (``REDIS_TCP``). Nothing is sent to the server
    here: the connection is established by the first command.
    """
    if isinstance(redis_tcp, str):
        redis_tcp = {'url': redis_tcp}
    kwargs = dict(redis_tcp) if redis_tcp else {}
    url = kwargs.pop('url', None)
    if url:
        pool = BlockingConnectionPool.from_url(url, **kwargs)
    else:
        pool = BlockingConnectionPool(**kwargs)
    return Redis(connection_pool=pool)


class PriorityQueue(BaseQueue):
    def __init__(self, server: Any, spider: Spider, key: str | None = None, serializer: str = "pickle", worker_id: str | None = None, worker_ttl: float = 30.0,
                 starts_key: str | None = None) -> None:
        super().__init__(server, spider, key)
        self.serializer = self.__compat__[serializer]
        self.logger = _module_logger
        self.worker_id = worker_id or default_worker_id()
        # a worker whose last heartbeat is older than this is dead
        self.worker_ttl = float(worker_ttl)
        self.workers_key = f'{self.key}{WORKERS_SUFFIX}'
        self.inflight_key = f'{self.key}{INFLIGHT_PREFIX}{self.worker_id}'
        # the start requests taken by the workers of the crawl: the queues of a crawl split in
        # shards are given one key for all of them
        self.starts_key = starts_key or f'{self.key}{STARTS_SUFFIX}'
        self.starts_ttl = max(int(self.worker_ttl), 1)
        # Request -> the encoded member kept in the in-flight set, until the
        # request is acknowledged. Weak keys: a request dropped without being
        # acknowledged must not be kept alive here.
        self._payloads: weakref.WeakKeyDictionary[Any, bytes] = weakref.WeakKeyDictionary()
        self._pop_script = server.register_script(_POP_SCRIPT)
        self._recover_script = server.register_script(_RECOVER_SCRIPT)
        self._push_start_script = server.register_script(_PUSH_START_SCRIPT)

    def inflight_key_of(self, worker_id: str) -> str:
        return f'{self.key}{INFLIGHT_PREFIX}{worker_id}'

    async def qsize(self) -> int:
        return await self.server.zcard(self.key)

    @staticmethod
    def _score(request: Any) -> float:
        """Sorted-set score of *request*: higher priority comes first."""
        priority = getattr(request, 'priority', None)
        if priority is None:
            # plain mappings, as accepted by the synchronous producer queue
            priority = request.get('priority', 0)
        return -float(priority or 0)

    async def push(self, request: Any) -> None:
        data = self._encode_request(request)
        await self.server.zadd(self.key, {data: self._score(request)})

    async def mpush(self, requests: list) -> None:
        async with self.server.pipeline() as pipe:
            for request in requests:
                data = self._encode_request(request)
                pipe.zadd(self.key, {data: self._score(request)})
            await pipe.execute()

    async def pop(self, timeout: int = 0, count: int = 0) -> list:
        """Take up to *count* requests out of the queue.

        ``count`` 0 means one request. The requests returned are registered in
        this worker's in-flight set; call :meth:`finish` once each of them is
        done. The call also refreshes the worker's heartbeat.
        """
        count = max(int(count or 1), 1)
        items = await self._pop_script(keys=[self.key, self.inflight_key, self.workers_key],
                                       args=[count - 1, time.time(), self.worker_id])
        _results = []
        for item in items or []:
            try:
                request = self._decode_request(item)
            except Exception:
                # it can never be decoded: do not let a recover pass serve it again
                self.logger.error("Dropping a queue item of {key} that cannot be decoded: {item!r}",
                                  **{'key': self.key, 'item': item})
                await self.server.zrem(self.inflight_key, item)
                continue
            self._payloads[request] = item
            _results.append(request)
        return _results

    async def finish(self, request: Any) -> None:
        """Acknowledge *request*: it was taken by :meth:`pop` and its work is done."""
        item = self._payloads.pop(request, None)
        if item is not None:
            await self.server.zrem(self.inflight_key, item)

    async def heartbeat(self) -> None:
        """Tell the other workers that this one is alive; the start requests the
        crawl took stay taken as long as one of them does."""
        async with self.server.pipeline() as pipe:
            pipe.zadd(self.workers_key, {self.worker_id: time.time()})
            pipe.expire(self.starts_key, self.starts_ttl)
            await pipe.execute()

    async def unregister(self) -> None:
        """Leave the worker set (on a normal shutdown)."""
        await self.server.zrem(self.workers_key, self.worker_id)

    async def push_start(self, request: Any) -> bool:
        """Put the start *request* into the queue and take it for the crawl, unless a
        worker of the crawl took it already: whether this worker is the one that
        put it in.

        Every worker of a crawl runs ``start_requests()``, and the duplicate
        filter leaves these requests alone (``dont_filter``: a later run has to
        crawl its start pages again). The first worker to get to one puts it in;
        what is taken is kept under ``starts_key`` while the crawl lives, so
        that the others leave it to that worker. Putting it in and taking it is
        one step on the server, so the request is never taken and missing from
        the queue. A request is told from another by what the queue makes of it,
        so one URL asked for in two ways stays two start requests.
        """
        data = self._encode_request(request)
        if not isinstance(data, bytes):
            data = data.encode('utf-8')
        return bool(await self._push_start_script(
            keys=[self.key, self.starts_key],
            args=[self._score(request), hashlib.sha1(data).hexdigest(), data, self.starts_ttl]))

    async def release_starts(self) -> None:
        """The crawl is over: its start requests may be taken again by the next one."""
        await self.server.delete(self.starts_key)

    async def live_workers_size(self) -> int:
        """Workers whose heartbeat is recent, this one included: the queue is
        being served while there are some."""
        since = time.time() - self.worker_ttl
        return int(await self.server.zcount(self.workers_key, since, '+inf') or 0)

    async def inflight_size(self) -> int:
        """Requests in flight, for every worker."""
        workers = await self.server.zrange(self.workers_key, 0, -1)
        if not workers:
            return 0
        async with self.server.pipeline() as pipe:
            for worker in workers:
                worker_id = worker.decode() if isinstance(worker, bytes) else str(worker)
                pipe.zcard(self.inflight_key_of(worker_id))
            return int(sum(await pipe.execute()))

    async def others_inflight_size(self) -> int:
        """Requests in flight for the other workers that are alive.

        While there are some, new requests may still come: the other workers
        are going to schedule what their callbacks produce.
        """
        live_since = time.time() - self.worker_ttl
        workers = await self.server.zrangebyscore(self.workers_key, live_since, '+inf')
        others = [
            worker.decode() if isinstance(worker, bytes) else str(worker)
            for worker in workers
        ]
        others = [worker_id for worker_id in others if worker_id != self.worker_id]
        if not others:
            return 0
        async with self.server.pipeline() as pipe:
            for worker_id in others:
                pipe.zcard(self.inflight_key_of(worker_id))
            return int(sum(await pipe.execute()))

    async def recover(self, timeout: float) -> int:
        """Put the in-flight requests of dead workers, and the ones taken more
        than *timeout* seconds ago by living workers, back into the queue.

        Return how many requests were moved.
        """
        now = time.time()
        moved = await self._recover_script(
            keys=[self.key, self.workers_key],
            args=[now, self.worker_ttl, timeout, f'{self.key}{INFLIGHT_PREFIX}'])
        return int(moved or 0)

    async def clear(self) -> None:
        workers = [
            worker.decode() if isinstance(worker, bytes) else str(worker)
            for worker in await self.server.zrange(self.workers_key, 0, -1)
        ]
        async with self.server.pipeline() as pipe:
            pipe.delete(self.key)
            pipe.delete(self.workers_key)
            pipe.delete(self.starts_key)
            for worker in workers:
                pipe.delete(self.inflight_key_of(worker))
            await pipe.execute()


class AsyncRedis:
    __redis_instance = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs or self.validator(kwargs)

    @staticmethod
    def validator(params: dict) -> dict:
        params.setdefault('host', '127.0.0.1')
        params.setdefault('port', 6379)
        params.setdefault('db', 1)
        params.setdefault('password', None)
        return params

    @property
    async def get_redis_pool(self) -> Redis:
        if not self.__redis_instance:
            self.__redis_instance = create_redis_client(self.kwargs)
        return self.__redis_instance

    async def close(self) -> None:
        if self.__redis_instance:
            await self.__redis_instance.aclose()


async def aio_priority_queue(key: str, redis_tcp: str | dict[str, Any], spider: Spider, **kwargs: Any) -> PriorityQueue:
    """
    # unit test example
    async def run():
        REDIS_TCP = {
                    "host": "127.0.0.1",
                    "port": 6379,
                    "db": 15
                }
        queue = await aio_priority_queue('message:queue', REDIS_TCP)
        print(await queue.pop(count=10))


    if __name__ == "__main__":
        import asyncio
        asyncio.run(run())
    """

    if isinstance(redis_tcp, str):
        redis_tcp = {'url': redis_tcp}
    server = create_redis_client(redis_tcp)
    return PriorityQueue(server=server, spider=spider, key=key, serializer='json', **kwargs)


spider_aio_priority_queue = aio_priority_queue
