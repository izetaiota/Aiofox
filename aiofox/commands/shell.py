"""``aiofox shell``: fetch a page (or open a snapshot of one) and play with it.

The console that opens holds the response (``response``) and the machinery
that got it: ``fetch(url)`` downloads more pages through the engine, with
every downloader middleware of the project, ``view(response)`` opens a
response in the web browser, ``await_(coro)`` runs a coroutine on the
engine's event loop. IPython is used when it is installed, the plain Python
console otherwise.
"""
from __future__ import annotations

import argparse
import asyncio
import mimetypes
import os
import sys
import tempfile
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Any, Coroutine, TypeVar
from urllib.parse import unquote, urlparse

from aiofox import call_grace_instance
from aiofox.commands import AiofoxCommand
from aiofox.crawler import Crawler
from aiofox.exceptions import UsageError
from aiofox.http import Request
from aiofox.http.response import Response
from aiofox.inject import DependencyInjection
from aiofox.libs.downloadermiddlewares.snapshot import load_snapshot
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.headers import get_header
from aiofox.utils.log import apply_log_settings

T = TypeVar('T')

HELP = """Shell helpers:
  fetch(url=None, browser=False, **kwargs)   download a URL (the last request again by default)
                                             and bind the result to `response`; `browser=True`
                                             renders the page with Playwright
  await_(coro)                               run a coroutine on the engine's event loop
  view(response=None)                        open the response in the web browser
  shelp()                                    show this help
Also available: crawler, settings, spider, request, response"""


class ShellSpider(Spider):
    """The spider of a shell started without ``--spider``: no callbacks of its own."""

    name = 'shell'


class EngineThread:
    """A spider's engine running in a thread of its own, for as long as a console needs it.

    The console runs in the main thread; :meth:`run` hands coroutines to the
    engine's event loop from there.
    """

    def __init__(self, crawler: Crawler, spider: Spider) -> None:
        self.crawler = crawler
        self.spider = spider
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.error: BaseException | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._serve, name='aiofox-shell', daemon=True)

    def start(self) -> None:
        self._thread.start()
        self.ready.wait()
        if self.error is not None:
            raise self.error

    def _serve(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._run())
        except BaseException as exc:
            if not self.ready.is_set():
                self.error = exc
                self.ready.set()

    async def _run(self) -> None:
        crawler = self.crawler
        await crawler.DI.inject_runner()
        crawler.engine = crawler._create_engine()
        crawler.crawling = True
        # close_if_idle=False: the engine has nothing to crawl, it only serves fetch()
        start_requests = await crawler.di.get('tools').async_generator_wrapper(
            self.spider.start_requests())
        await crawler.engine.open_spider(self.spider, start_requests, close_if_idle=False)
        self._stop = asyncio.Event()
        self.ready.set()
        await self._stop.wait()
        # not 'finished': that reason tells a scheduler with a JOBDIR to drop the crawl state
        await crawler.engine.close_spider(self.spider, reason='shell')

    def run(self, coro: Coroutine[Any, Any, T]) -> T:
        """Await *coro* on the engine's event loop and return its result."""
        if self._stop is None:
            raise RuntimeError('The engine is not running')
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    def close(self) -> None:
        """Stop the engine and wait for its thread."""

        async def stop() -> None:
            assert self._stop is not None
            self._stop.set()

        if self._stop is not None and self._thread.is_alive():
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout=SHUTDOWN_TIMEOUT)
            self._thread.join(timeout=SHUTDOWN_TIMEOUT)
        self.loop.close()


SHUTDOWN_TIMEOUT = 60  # seconds the engine gets to close: in-flight downloads must be cancelled


class Console:
    """What the console starts with, and the helpers around the engine."""

    def __init__(self, engine: EngineThread, settings: Settings) -> None:
        self.engine = engine
        self.crawler = engine.crawler
        self.spider = engine.spider
        self.settings = settings
        self.request: Request | None = None
        self.response: Response | None = None
        self._pages = tempfile.TemporaryDirectory(prefix='aiofox-shell-')
        # the one namespace everything runs in: fetch() updates `response` and
        # `request` in it, and whatever the console binds to those names is kept
        self.vars: dict[str, Any] = {
            'crawler': self.crawler, 'settings': self.settings, 'spider': self.spider,
            'request': None, 'response': None,
            'fetch': self.fetch, 'await_': self.engine.run, 'view': self.view, 'shelp': self.help,
        }

    @staticmethod
    def help() -> None:
        print(HELP)

    def fetch(self, url: str | Request | None = None, browser: bool = False, **kwargs: Any) -> Response:
        """Download *url* (or the last request again) and bind the result to ``response``.

        ``**kwargs`` go to :class:`~aiofox.http.Request` (``headers``, ``method``,
        ``body``, ``meta``, ...); ``browser=True`` renders the page with Playwright.
        """
        if url is None:
            if self.request is None:
                raise ValueError('fetch() needs a URL the first time')
            # the previous request was handed to the middlewares already: a clean copy
            request = self.request.replace()
        elif isinstance(url, Request):
            request = url
        else:
            request = Request(url, **kwargs)
        if browser:
            request.meta['playwright'] = True
        response = self.engine.run(self.crawler.engine.download(request, self.spider))
        return self.bind(response, request)

    def bind(self, response: Response, request: Request | None = None) -> Response:
        """Make *response* (and *request*) the ones the console names."""
        self.response, self.request = response, request or response.request
        self.vars['response'], self.vars['request'] = self.response, self.request
        return response

    def _remember(self) -> None:
        """What the console bound to the two names since is what they name now."""
        self.response = self.vars.get('response', self.response)
        self.request = self.vars.get('request', self.request)

    def view(self, response: Response | None = None) -> str | None:
        """Write the body of *response* to a file and open it in the web browser."""
        response = response or self.response
        if response is None:
            print('Nothing to view yet: fetch(url) first.')
            return None
        name = Path(unquote(urlparse(response.url).path)).name or 'index'
        if not Path(name).suffix:
            content_type = get_header(response.headers, 'Content-Type', '').split(';')[0].strip()
            name += mimetypes.guess_extension(content_type) or '.html'
        path = Path(self._pages.name) / name
        path.write_bytes(response.body)
        opened = webbrowser.open(path.as_uri())
        if not opened:
            print(f'(no web browser could be opened: the page is in {path})')
        return str(path)

    def run_code(self, source: str, filename: str = '<aiofox shell>') -> bool:
        """Run *source* in the console namespace; ``False`` when it raised."""
        try:
            exec(compile(source, filename, 'exec'), self.vars)
        except Exception:
            traceback.print_exc()
            return False
        self._remember()
        return True

    def interact(self, banner: str) -> None:
        """Start the console: IPython when it is installed, the plain Python one otherwise."""
        try:
            from IPython.terminal.embed import InteractiveShellEmbed
        except ImportError:
            import code
            code.interact(banner=banner, local=self.vars, exitmsg='')
        else:
            shell = InteractiveShellEmbed(user_ns=self.vars, banner1=banner, exit_msg='')
            shell()
        self._remember()

    def close(self) -> None:
        self._pages.cleanup()


class Command(AiofoxCommand):

    requires_project = False
    requires_process = False
    # a shell never crawls: it must not pick up, nor clear, the state of a crawl in
    # progress, and it has no crawl to dump the stats of at the end
    default_settings = {'JOBDIR': None, 'STATS_DUMP': False}

    def syntax(self) -> str:
        return "[options] [url]"

    def short_desc(self) -> str:
        return "Interactive scraping console"

    def long_desc(self) -> str:
        return ("Fetch a URL (or open a snapshot of one, with --snapshot) and start an "
                "interactive console with the response bound to `response`, an engine to "
                "download more pages with `fetch(url)`, and `view(response)` to open one in "
                "the web browser.")

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        AiofoxCommand.add_options(self, parser)
        parser.add_argument("--spider", dest="spider", metavar="NAME",
                            help="use the hooks and settings of this project spider")
        parser.add_argument("--browser", dest="browser", action="store_true", default=False,
                            help="render the page with Playwright instead of plain HTTP")
        parser.add_argument("--snapshot", dest="snapshot", metavar="FILE",
                            help="open a response saved by the snapshot middleware, offline")
        parser.add_argument("-c", dest="code", metavar="CODE",
                            help="run CODE in the console namespace instead of starting a console")

    def run(self, args: list[str], opts: Any) -> None:
        if len(args) > 1:
            raise UsageError("aiofox shell takes at most one URL")
        url = args[0] if args else None
        if opts.snapshot and (url or opts.browser):
            raise UsageError("--snapshot cannot be combined with a URL or --browser", print_help=False)
        interactive = not opts.code and sys.stdin is not None and sys.stdin.isatty()
        if url is None and not opts.snapshot and not opts.code:
            raise UsageError("aiofox shell needs a URL (or --snapshot FILE, or -c CODE)")

        assert self.settings is not None
        # -L, --logfile and --nolog are only known now, and no CrawlerProcess starts
        # to apply them: do it before anything logs (the crawler does, when it is built)
        apply_log_settings(self.settings)
        spidercls = self._spider_class(opts.spider)
        # the same dynamic class CrawlerProcess uses: it carries the logger and the dependency slot
        crawler = call_grace_instance('crawler', spidercls, self.settings)
        engine = EngineThread(crawler, crawler.spider)
        console = Console(engine, self.settings)
        try:
            # the engine first: fetch() needs it, whatever started the shell
            engine.start()
            if opts.snapshot:
                try:
                    console.bind(load_snapshot(opts.snapshot))
                except Exception as exc:
                    raise UsageError(f"Cannot open snapshot {opts.snapshot}: {exc}",
                                     print_help=False) from exc
            elif url is not None:
                try:
                    console.fetch(url, browser=opts.browser)
                except Exception as exc:
                    raise UsageError(f"Could not fetch {url}: {exc}", print_help=False) from exc
            if opts.code:
                self.exitcode = 0 if console.run_code(opts.code) else 1
            elif not interactive:
                self.exitcode = 0 if console.run_code(sys.stdin.read(), '<stdin>') else 1
            else:
                console.interact(self._banner(console.response))
        finally:
            console.close()
            engine.close()

    def _spider_class(self, name: str | None) -> type[Spider]:
        if not name:
            return ShellSpider
        assert self.settings is not None
        module = self.settings.get('NEWSPIDER_MODULE')
        if not module:
            raise UsageError("No active project: --spider needs one", print_help=False)
        spiders = DependencyInjection.load_all_spider('./' + module)
        if name not in spiders:
            raise UsageError(f"Spider not found: {name}", print_help=False)
        return spiders[name]

    @staticmethod
    def _banner(response: Response | None) -> str:
        if response is None:
            return f'[aiofox] shell: no response yet\n{HELP}\n'
        return (f"[aiofox] shell: {response.status} {response.url} "
                f"({len(response.body)} bytes) bound to `response`\n{HELP}\n")
