from __future__ import annotations

import pprint

from inspect import iscoroutinefunction
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, Self, cast

from aiofox.exceptions import NotConfigured

if TYPE_CHECKING:
    from aiofox.crawler import Crawler
    from aiofox.settings import Settings


class MiddlewareManager:
    """Base class for implementing middleware managers"""

    component_name = 'foo middleware'

    logger: Any
    di: Any

    def __init__(self, crawler: Crawler | None = None, middlewares: list[Any] | None = None) -> None:
        self.crawler = crawler
        self.middlewares = middlewares
        # deque items stay Any: middleware callbacks are heterogeneous and
        # subclasses (e.g. DownloaderMiddlewareManager) iterate them loosely
        self.methods: defaultdict[str, deque[Any]] = defaultdict(deque)
        # every real caller passes a list; with None the loop below raises
        # TypeError at runtime exactly as before (cast has no runtime effect)
        for mw in cast("list[Any]", middlewares):
            self._add_middleware(mw)

    @classmethod
    def _get_mwlist_from_settings(cls, settings: Settings) -> list[str]:
        raise NotImplementedError

    @classmethod
    def from_settings(cls, settings: Settings, crawler: Crawler | None = None) -> Self:
        mwlist = cls._get_mwlist_from_settings(settings)
        middlewares = []
        enabled = []
        for clspath in mwlist:
            try:
                mw = cast("Crawler", crawler).DI.load_object_slot(clspath.split('.')[-2], clspath)
                middlewares.append(mw)
                enabled.append(clspath)
            except NotConfigured as e:
                if e.args:
                    clsname = clspath.split('.')[-1]
                    cls.logger.warning("Disabled {clsname}: {eargs}",
                                   **{'clsname': clsname, 'eargs': e.args[0]},
                                   extra={'crawler': crawler})
        if enabled:
            cls.logger.info("Enabled {name} {componentname}s:\n{enabledlist}",
                        **{'componentname': cls.component_name,
                         'enabledlist': pprint.pformat(enabled),
                         'name': cast("Crawler", crawler).spider.name},
                        extra={'crawler': crawler})
        return cls(crawler=crawler, middlewares=middlewares)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls.from_settings(crawler.settings, crawler)

    def _add_middleware(self, mw: Any) -> None:
        if hasattr(mw, 'open_spider'):
            self.methods['open_spider'].append(mw.open_spider)
        if hasattr(mw, 'close_spider'):
            self.methods['close_spider'].appendleft(mw.close_spider)

    async def _process_parallel(self, methodname: str, obj: Any, *args: Any) -> None:
        return await self.process_parallel(self.methods[methodname], obj, *args)

    async def _process_chain(self, methodname: str, obj: Any, *args: Any) -> Any:
        return await self.process_chain(self.methods[methodname], obj, *args)

    async def _process_chain_both(self, cb_methodname: str, eb_methodname: str, obj: Any, *args: Any) -> Any:
        return await self.process_chain_both(self.methods[cb_methodname],
                                             self.methods[eb_methodname], obj, *args)

    async def open_spider(self, spider: Any) -> None:
        return await self._process_parallel('open_spider', spider)

    async def close_spider(self, spider: Any) -> None:
        return await self._process_parallel('close_spider', spider)

    @staticmethod
    async def process_parallel(callbacks: Iterable[Callable[..., Any]], input_: Any, *a: Any, **kw: Any) -> None:
        for callback in callbacks:
            if iscoroutinefunction(callback):
                await callback(input_, *a, **kw)
            else:
                callback(input_, *a, **kw)

    @staticmethod
    async def process_chain(callbacks: Iterable[Callable[..., Any]], input_: Any, *a: Any, **kw: Any) -> Any:
        for callback in callbacks:
            if iscoroutinefunction(callback):
                input_result = await callback(input_, *a, **kw)
            else:
                input_result = callback(input_, *a, **kw)
            if input_result is not None:
                input_ = input_result
        return input_

    @staticmethod
    async def process_chain_both(callbacks: Iterable[Callable[..., Any]], errbacks: Iterable[Callable[..., Any]], input_: Any, *a: Any, **kw: Any) -> Any:
        for cb, eb in zip(callbacks, errbacks):
            try:
                if iscoroutinefunction(cb):
                    input_ = await cb(input_, *a, **kw)
                else:
                    input_ = cb(input_, *a, **kw)
            except(Exception, BaseException) as e:
                if iscoroutinefunction(cb):
                    input_ = await eb(input_, *a, **kw)
                else:
                    input_ = eb(input_, *a, **kw)
            return input_
