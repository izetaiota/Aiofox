from __future__ import annotations

import pprint
import asyncio
import anyio
import signal
import traceback

from typing import Type, Union, Any

from aiofox.settings import overridden_settings
from aiofox.settings import Settings
from aiofox.signalmanager import SignalManager
from aiofox.utils.ossignal import install_shutdown_handlers, signal_names
from aiofox.inject import DependencyInjection, load_object
from aiofox.libs.metrics import registry as metrics_registry
from aiofox.plugins import apply_plugins
from aiofox import call_grace_instance
from aiofox.spider import Spider


class Crawler:
    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any
    di: Any

    def __init__(self, spidercls: Type[Spider], settings: Union[Settings, dict, None] = None, * args: Any, ** kwargs: Any) -> None:

        if isinstance(settings, dict) or settings is None:
            settings = Settings(settings)

        self.spidercls = spidercls
        self.settings = settings.copy()
        self.spidercls.update_settings(self.settings)
        # after the project's and the spider's own settings, so that a plugin cannot
        # override them; before the freeze, as it still stores settings
        plugins = apply_plugins(self.settings)
        self.signals = SignalManager(self)

        if d := dict(overridden_settings(self.settings)):
            self.logger.info("Overridden settings {spider}:\n{settings}",
                        **{'settings': pprint.pformat(d), "spider": spidercls.__name__})
        if plugins:
            self.logger.info("Enabled plugins for {spider}:\n{plugins}",
                             **{'plugins': pprint.pformat([plugin.__name__ for plugin in plugins]),
                                'spider': spidercls.__name__})

        self.settings.freeze()
        self.crawling = False
        self.spider = self._create_spider(*args, **kwargs)
        self.engine: Any = None
        # the collector follows STATS_CLASS as this crawler ended up with it (custom_settings,
        # -s, code), not the value the settings were loaded with
        self.stats = call_grace_instance(load_object(self.settings['STATS_CLASS']), self)
        # the metrics of the process by default; the spider label tells its crawls apart
        self.metrics: Any = metrics_registry
        # the pool of ProxyPoolMiddleware, once the crawl has one (BAN_ACTION = 'proxy' finds it here)
        self.proxy_pool: Any = None
        self.DI = self._create_dependency()
        self.extensions = self.load('extension')
        self._close_wait: bool | None = None

    async def crawl(self) -> None:
        if self.crawling:
            raise RuntimeError("Crawling already taking place")
        self.crawling = True

        try:
            await self.DI.inject_runner()
            self.engine = self._create_engine()
            start_requests = await self.di.get("tools").async_generator_wrapper(self.spider.start_requests())
            await self.engine.start(self.spider, start_requests)
            await self.di.get("tools").task_await(self, "_close_wait")
        except Exception as e:
            self.logger.error(f"crawler: {traceback.format_exc()}")
            self.crawling = False
            if self.engine is not None:
                if getattr(self.engine, 'slot', None) is not None and getattr(self.engine, 'spider', None) is not None:
                    await self.engine.close_spider(self.spider, reason='error')
                await self.engine.stop()
            raise e

    def load(self, key: str) -> Any:
        return self.DI.load(key)

    def _create_spider(self, *args: Any, **kwargs: Any) -> Spider:
        return self.spidercls.from_crawler(self, *args, **kwargs)

    def _create_engine(self) -> Any:
        return call_grace_instance('engine', self, self.stop)

    def _create_dependency(self) -> DependencyInjection:
        return DependencyInjection(self.settings, self)

    async def stop(self) -> None:
        if self.crawling:
            self.crawling = False
            await self.engine.stop()
        self._close_wait = True


class CrawlerProcess:
    # injected on the class by the aiofox.inject.object_ref metaclass
    logger: Any
    di: Any

    crawlers = property(
        lambda self: self._crawlers,
        doc="Set of :class:`crawlers <aiofox.crawler.Crawler>`"
    )

    def __init__(self, settings: Union[Settings, dict, None] = None) -> None:
        if isinstance(settings, dict) or settings is None:
            settings = Settings(settings)
        self.settings = settings
        self._crawlers: set[Crawler] = set()
        self._active: set[asyncio.Task[None]] = set()
        # a crawler that could not be started, or whose crawl raised: said by the
        # exit code of the run commands
        self.bootstrap_failed = False
        # what run() waits for in every batch of crawlers: the shutdown cancels them
        self._group: list[asyncio.Future[list[Any]]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        install_shutdown_handlers(self._signal_shutdown)
        self._configure_logging(settings)
        self.di.get("log").std_log_aiofox_info(settings)

    def _configure_logging(self, settings: Settings) -> None:
        """Apply the final LOG_* settings to the logger.

        The logger is first configured when ``aiofox.utils.log`` is imported,
        from the project settings alone; command line options such as
        ``--loglevel``, ``--logfile`` and ``--nolog`` are only known here.
        """
        self.di.get("log").apply_log_settings(settings)

    def crawl(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args: Any, **kwargs: Any) -> Crawler:
        crawler = self.create_crawler(crawler_or_spidercls, *args, **kwargs)
        self.crawlers.add(crawler)
        return crawler

    def crawl_soon(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args: Any, **kwargs: Any) -> None:
        crawler = self.crawl(crawler_or_spidercls, *args, **kwargs)
        self.active_crawler(crawler)

    def create_crawler(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args: Any, **kwargs: Any) -> Crawler:
        if isinstance(crawler_or_spidercls, Crawler):
            return crawler_or_spidercls
        if isinstance(crawler_or_spidercls, str):
            crawler_or_spidercls = self.load_spider(spider_key=crawler_or_spidercls, **kwargs)
        settings = kwargs.pop('settings', self.settings)
        return call_grace_instance("crawler", crawler_or_spidercls, *args, settings=settings, **kwargs)

    def active_crawler(self, crawler: Crawler) -> None:
        task = asyncio.create_task(crawler.crawl())
        self._active.add(task)

        def _done(done: asyncio.Task[None]) -> None:
            self.crawlers.discard(crawler)
            self._active.discard(task)
            # a crawl that could not start, or that raised on its way, crawled
            # nothing: the run commands make the process exit with 1, so that what
            # started it can tell. A cancelled task is the shutdown, not a failure
            # (and `exception()` here says the error was looked at).
            self.bootstrap_failed |= not getattr(crawler, 'spider', None) or (
                not done.cancelled() and done.exception() is not None)

        task.add_done_callback(_done)

    def load_spider(self, path: str | None = None, spider_key: str | None = None, spider_like: str = "") -> Any:
        if path is None:
            path = ''.join(['./', self.settings.get("NEWSPIDER_MODULE", "spiders")])
        spiders_cls = DependencyInjection.load_all_spider(path)

        if spider_key is not None:
            if spiders_cls.get(spider_key):
                return spiders_cls[spider_key]
            else:
                raise KeyError(f"Spider not found: {spider_key}")
        for name, spider_cls in spiders_cls.items():
            if spider_like and not spider_like in name:
                continue
            self.crawl(spider_cls)
            self.logger.debug(
                "Loading spider({name}) from {path}", **{"name": name, "path": path})

    async def stop(self) -> list[Any]:
        return await asyncio.gather(*[c.stop() for c in list(self.crawlers)])

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        for crawler in self.crawlers:
            self.active_crawler(crawler)
        while self._active:
            # the gather itself is kept, not its result: a later batch may still be
            # running when the shutdown cancels what was started so far
            batch = asyncio.gather(*self._active, return_exceptions=True)
            self._group.append(batch)
            await batch

    async def _graceful_stop_reactor(self) -> None:
        """Shut down after SIGINT / SIGTERM.

        Every open spider is closed the way a finished one is first (see
        :meth:`_close_open_spiders`); whatever is still running afterwards is
        cancelled.
        """
        await self._close_open_spiders()
        for task in self._active:
            task.cancel()
        for group in self._group:
            group.cancel()
        current = asyncio.current_task()
        for ct in asyncio.all_tasks():
            if ct is not current:
                ct.cancel()
        await asyncio.sleep(1)
        await self.stop()

    async def _close_open_spiders(self) -> None:
        """Close every open spider the normal way.

        Its in-flight requests go back to the scheduler, persistent crawl
        state is written and ``spider_closed`` is sent. The call waits for at
        most ``SHUTDOWN_TIMEOUT`` seconds; the closers still running then are
        left to the task cancellation that follows.
        """
        engines = []
        for crawler in list(self.crawlers):
            engine = getattr(crawler, 'engine', None)
            if engine is not None and getattr(engine, 'spider', None) is not None:
                engines.append(engine)
        closers = [asyncio.ensure_future(self._close_spider(engine)) for engine in engines]
        if closers:
            await asyncio.wait(closers, timeout=self.settings.getfloat('SHUTDOWN_TIMEOUT', 10))

    @staticmethod
    async def _close_spider(engine: Any) -> None:
        try:
            await engine.close_spider(engine.spider, reason='shutdown')
        except (Exception, BaseException):
            # logged and not re-raised: the task is only awaited with asyncio.wait
            engine.logger.exception('Could not close spider {name} during shutdown',
                                     **{'name': engine.spider.name},
                                     extra={'spider': engine.spider})

    async def _force_stop_reactor(self) -> None:
        asyncio.get_running_loop().stop()

    def _schedule_coro(self, coro_fn: Any) -> None:
        loop: asyncio.AbstractEventLoop | None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is not None and loop.is_running():
                target_loop = loop
                target_loop.call_soon_threadsafe(lambda: target_loop.create_task(coro_fn()))
            return
        loop.create_task(coro_fn())

    def _signal_shutdown(self, signum: int, _: Any) -> None:
        install_shutdown_handlers(self._signal_kill)
        signame = signal_names[signum]
        self.logger.info("Received {signame}, shutting down gracefully. Send again to force ",
                    **{'signame': signame})
        self._schedule_coro(self._graceful_stop_reactor)

    def _signal_kill(self, signum: int, _: Any) -> None:
        install_shutdown_handlers(signal.SIG_IGN)
        signame = signal_names[signum]
        self.logger.info('Received {signame} twice, forcing unclean shutdown',
                    **{'signame': signame})
        self._schedule_coro(self._force_stop_reactor)

    def start(self) -> None:
        self.di.get("tools").install_event_loop_tips()
        try:
            anyio.run(self.run, backend='asyncio')
            # asyncio.run(self.run())
        except asyncio.CancelledError:
            pass
