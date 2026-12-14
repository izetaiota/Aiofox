from __future__ import annotations

from collections.abc import Mapping
import inspect
from typing import TYPE_CHECKING, Any

from aiofox.queue.compat import COMPAT_TYPE

from aiofox.queue.convert import request_from_dict, request_to_dict

if TYPE_CHECKING:
    from aiofox.spider import Spider


class BaseQueue:

    __slots__ = ["server", "key", "serializer", "spider"]
    __compat__ = COMPAT_TYPE

    def __init__(self, server: Any, spider: Spider | None = None, key: str | None = None, serializer: Any = None) -> None:
        if serializer is None:
            serializer = self.__compat__[serializer or "json"]

        if not hasattr(serializer, 'loads'):
            raise TypeError("serializer does not implement 'loads' function: %r"
                            % serializer)
        if not hasattr(serializer, 'dumps'):
            raise TypeError("serializer does not implement 'dumps' function: %r"
                            % serializer)

        self.server = server
        self.key = key or 'sp:requests'
        self.serializer = serializer
        self.spider = spider

    def _encode_request(self, request: Any) -> bytes:
        # a producer outside a crawl gives the request as the queue stores it already, a mapping
        # (``{"url": ..., "callback": "parse", ...}``); a crawl gives a Request
        obj = dict(request) if isinstance(request, Mapping) else request_to_dict(request, self.spider)
        return self.serializer.dumps(obj)

    def _decode_request(self, encoded_request: bytes) -> dict:
        obj = self.serializer.loads(encoded_request)
        return request_from_dict(obj, self.spider)
        # return obj

    def __len__(self) -> int:
        raise Exception('please use function len()')

    # not awaited here: the memory and the asyncio Redis queues override these
    # with coroutine functions, the RabbitMQ and the plain Redis ones with plain ones
    def qsize(self) -> Any:
        raise NotImplementedError

    def push(self, request: Any) -> Any:
        raise NotImplementedError

    def pop(self, timeout: Any = 0) -> Any:
        raise NotImplementedError

    async def clear(self) -> None:
        await self.server.delete(self.key)

    async def close(self) -> None:
        # redis.asyncio deprecates close() in favour of aclose()
        close = getattr(self.server, "aclose", None) or getattr(self.server, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result
