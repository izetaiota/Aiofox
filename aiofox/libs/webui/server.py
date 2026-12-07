"""Running the Web UI: on an address, until it is stopped, with a browser opened for it."""
from __future__ import annotations

import asyncio
import signal
import sys
import webbrowser

from aiohttp import web

from aiofox.exceptions import UsageError
from aiofox.utils.log import logger


def browser_url(host: str, port: int) -> str:
    """Where to visit what listens on ``host``: ``0.0.0.0`` and ``::`` are not addresses to open."""
    if host in ('', '0.0.0.0'):
        host = '127.0.0.1'
    elif host == '::':
        host = '::1'
    if ':' in host:
        host = f'[{host}]'
    return f'http://{host}:{port}/'


async def _listen(app: web.Application, host: str, port: int, open_browser: bool) -> None:
    """Listen until SIGTERM comes or the task is stopped, as Ctrl+C does; then close what was open."""
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    # SIGTERM ends the UI as Ctrl+C does, not the process on the spot. Where there are no signals
    # to take (Windows, a thread that is not the main one) it ends it for good, as it ends anything.
    try:
        loop.add_signal_handler(signal.SIGTERM, stopped.set)
    except (NotImplementedError, RuntimeError):
        takes_signals = False
    else:
        takes_signals = True
    # nothing waits long for a browser still holding a connection when the UI ends
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
    try:
        await runner.setup()
        site = web.TCPSite(runner, host, port, shutdown_timeout=1.0)
        try:
            await site.start()
        except OSError as exc:
            raise UsageError(f"The Web UI cannot listen on {host}:{port}: {exc.strerror or exc}") from None
        url = browser_url(host, site.port)
        logger.info("Open {url} for the Web UI. Ctrl+C ends the UI; the crawls it started go on running", url=url)
        sys.stdout.flush()  # the line a script waits for, through a pipe as well
        if open_browser:
            webbrowser.open(url)
        await stopped.wait()
    finally:
        try:
            await runner.cleanup()
        finally:
            if takes_signals:
                loop.remove_signal_handler(signal.SIGTERM)


def serve(app: web.Application, host: str, port: int, open_browser: bool = True) -> None:
    """Listen until Ctrl+C or SIGTERM, which end the UI alone: the crawls it started go on running."""
    try:
        asyncio.run(_listen(app, host, port, open_browser))
    except KeyboardInterrupt:
        pass
    logger.info("The Web UI ended; the crawls it started go on running")
