import pprint
import asyncio
import anyio
import signal
import traceback

from typing import Optional, Type, Union, Any

from aiofox.settings import overridden_settings
from aiofox.settings import Settings
from aiofox.signalmanager import SignalManager
from aiofox.utils.ossignal import install_shutdown_handlers, signal_names
from aiofox.inject import DependencyInjection
from aiofox import call_grace_instance
from aiofox.spider import Spider


class Crawler:

    def __init__(self, spidercls: Type[Spider], settings: Union[Settings, dict, None] = None, * args, ** kwargs):

        if isinstance(settings, dict) or settings is None:
            settings = Settings(settings)

        self.spidercls = spidercls
        self.settings = settings.copy()
        self.spidercls.update_settings(self.settings)
        self.signals = SignalManager(self)

        if d := dict(overridden_settings(self.settings)):
            self.logger.info("Overridden settings {spider}:\n{settings}",
                        **{'settings': pprint.pformat(d), "spider": spidercls.__name__})

        self.settings.freeze()
        self.crawling = False
        self.spider = self._create_spider(*args, **kwargs)
        self.engine = None
        self.stats = call_grace_instance('stats', self)
        self.DI = self._create_dependency()
        self.extensions = self.load('extension')
        self._close_wait = None

    async def crawl(self) -> None:
        if self.crawling:
            raise RuntimeError("Crawling already taking place")
        self.crawling = True

        try:
            if not self.spider.start_urls and "memory" in self.settings['SCHEDULER']:
                raise self.di.get("exceptions").UsageError("Crawler not found task exists in spider.start_urls.")
            await self.DI.inject_runner()
            self.engine = self._create_engine()
            start_requests = await self.di.get("tools").async_generator_wrapper(self.spider.start_requests())
            await self.engine.start(self.spider, start_requests)
            await self.di.get("tools").task_await(self, "_close_wait")
        except Exception as e:
            self.logger.error(f"crawler: {traceback.format_exc()}")
            self.crawling = False
            if self.engine is not None:
                await self.engine.close()
            raise e

    def load(self, key: str) -> Any:
        return self.DI.load(key)

    def _create_spider(self, *args, **kwargs):
        return self.spidercls.from_crawler(self, *args, **kwargs)

    def _create_engine(self):
        return call_grace_instance('engine', self, self.stop)

    def _create_dependency(self):
        return DependencyInjection(self.settings, self)

    async def stop(self):
        if self.crawling:
            self.crawling = False
            await self.engine.stop()
        self._close_wait = True


class CrawlerProcess:
    crawlers = property(
        lambda self: self._crawlers,
        doc="Set of :class:`crawlers <aiofox.crawler.Crawler>`"
    )

    def __init__(self, settings: Union[Settings, dict, None] = None):
        if isinstance(settings, dict) or settings is None:
            settings = Settings(settings)
        self.settings = settings
        self._crawlers = set()
        self._active = set()
        self.bootstrap_failed = False
        self._group = []
        install_shutdown_handlers(self._signal_shutdown)
        self._configure_logging(settings)
        self.di.get("log").std_log_aiofox_info(settings)

    def _configure_logging(self, settings):
        """Apply the final LOG_* settings to the logger.

        The logger is first configured when ``aiofox.utils.log`` is imported,
        from the project settings alone; command line options such as
        ``--loglevel``, ``--logfile`` and ``--nolog`` are only known here.
        """
        log = self.di.get("log")
        if not settings.getbool('LOG_ENABLED', True):
            log.logger.remove()
        else:
            log.LogFormatter.get_logger(log.logger, settings=settings)

    def crawl(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args, **kwargs) -> Crawler:
        crawler = self.create_crawler(crawler_or_spidercls, *args, **kwargs)
        self.crawlers.add(crawler)
        return crawler

    def crawl_soon(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args, **kwargs):
        crawler = self.crawl(crawler_or_spidercls, *args, **kwargs)
        self.active_crawler(crawler)

    def create_crawler(self, crawler_or_spidercls: Union[Type[Spider], Crawler], *args, **kwargs) -> Crawler:
        if isinstance(crawler_or_spidercls, Crawler):
            return crawler_or_spidercls
        if isinstance(crawler_or_spidercls, str):
            crawler_or_spidercls = self.load_spider(spider_key=crawler_or_spidercls, **kwargs)
        settings = kwargs.pop('settings', self.settings)
        return call_grace_instance("crawler", crawler_or_spidercls, *args, settings=settings, **kwargs)

    def active_crawler(self, crawler: Crawler):
        task = asyncio.create_task(crawler.crawl())
        self._active.add(task)

        def _done(result):
            self.crawlers.discard(crawler)
            self._active.discard(task)
            self.bootstrap_failed |= not getattr(crawler, 'spider', None)
            return result

        task.add_done_callback(_done)

    def load_spider(self, path: str = None, spider_key: str = None, spider_like: str = ""):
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

    async def stop(self):
        return await asyncio.gather(*[c.stop() for c in list(self.crawlers)])

    async def run(self):
        for crawler in self.crawlers:
            self.active_crawler(crawler)
        while self._active:
            self._group.append(await asyncio.gather(*self._active, return_exceptions=True))

    async def _graceful_stop_reactor(self):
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
        current_task = asyncio.all_tasks()
        for ct in current_task:
            ct.cancel()
        await asyncio.sleep(1)
        await self.stop()

    async def _close_open_spiders(self):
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
    async def _close_spider(engine):
        try:
            await engine.close_spider(engine.spider, reason='shutdown')
        except (Exception, BaseException):
            # logged and not re-raised: the task is only awaited with asyncio.wait
            engine.logger.error('Could not close spider {name} during shutdown',
                                **{'name': engine.spider.name}, exc_info=True,
                                extra={'spider': engine.spider})

    async def _force_stop_reactor(self):
        asyncio.get_running_loop().stop()

    def _signal_shutdown(self, signum, _):
        install_shutdown_handlers(self._signal_kill)
        signame = signal_names[signum]
        self.logger.info("Received {signame}, shutting down gracefully. Send again to force ",
                    **{'signame': signame})
        asyncio.create_task(self._graceful_stop_reactor())

    def _signal_kill(self, signum, _):
        install_shutdown_handlers(signal.SIG_IGN)
        signame = signal_names[signum]
        self.logger.info('Received {signame} twice, forcing unclean shutdown',
                    **{'signame': signame})
        asyncio.create_task(self._force_stop_reactor())

    def start(self):
        self.di.get("tools").install_event_loop_tips()
        self.di.get("tools").install_patch_method()
        try:
            anyio.run(self.run, backend='asyncio')
            # asyncio.run(self.run())
        except asyncio.CancelledError:
            pass
