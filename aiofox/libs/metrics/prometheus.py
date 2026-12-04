"""The metrics of the process in the Prometheus text format, on an HTTP
endpoint (setting ``PROMETHEUS_ENABLED``).
"""
from __future__ import annotations

import math
import socket

from typing import TYPE_CHECKING, Any

from aiohttp import web

from aiofox import signals
from aiofox.exceptions import NotConfigured
from aiofox.libs.metrics import Histogram, registry
from aiofox.utils.log import logger as _module_logger

if TYPE_CHECKING:
    from collections.abc import Sequence

    from aiofox.crawler import Crawler
    from aiofox.libs.metrics import Metrics
    from aiofox.spider import Spider

# what the endpoint answers with: the Prometheus text format, version 0.0.4
CONTENT_TYPE = 'text/plain; version=0.0.4; charset=utf-8'


def _escape(value: str) -> str:
    return value.replace('\\', '\\\\').replace('\n', '\\n').replace('"', '\\"')


def _escape_help(value: str) -> str:
    return value.replace('\\', '\\\\').replace('\n', '\\n')


def _number(value: float) -> str:
    if math.isnan(value):
        return 'NaN'
    if value == math.inf:
        return '+Inf'
    if value == -math.inf:
        return '-Inf'
    return str(int(value)) if value == int(value) and abs(value) < 1e16 else repr(float(value))


def _line(name: str, labels: Sequence[tuple[str, str]], value: float) -> str:
    inside = ','.join(f'{label}="{_escape(text)}"' for label, text in labels)
    return f'{name}{{{inside}}} {_number(value)}' if inside else f'{name} {_number(value)}'


def render(metrics: Metrics) -> str:
    """The metric families of *metrics* in the Prometheus text format."""
    lines: list[str] = []
    for metric in metrics.families():
        if metric.help:
            lines.append(f'# HELP {metric.name} {_escape_help(metric.help)}')
        lines.append(f'# TYPE {metric.name} {metric.kind}')
        if isinstance(metric, Histogram):
            for labels, _ in metric.samples():
                series = list(zip(metric.labelnames, labels))
                counts, total = metric.get(*labels)
                for bound, count in zip(metric.upper_bounds, counts):
                    lines.append(_line(f'{metric.name}_bucket', series + [('le', _number(bound))], count))
                # every value is in the last bucket, the ones above the last bound included
                lines.append(_line(f'{metric.name}_bucket', series + [('le', '+Inf')], total))
                lines.append(_line(f'{metric.name}_sum', series, metric.sums[labels]))
                lines.append(_line(f'{metric.name}_count', series, total))
        else:
            for labels, value in metric.samples():
                lines.append(_line(metric.name, list(zip(metric.labelnames, labels)), value))
    return '\n'.join(lines) + '\n' if lines else ''


def free_port(host: str) -> int:
    """A port the system picks, for ``PROMETHEUS_PORT = 0``."""
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


# the endpoint of the process: what runs it and where it listens; and the
# crawlers that asked for it and are not over. Kept here, not on the class:
# a crawler loads the exporter through a subclass of its own.
_server: tuple[web.AppRunner, tuple[str, int]] | None = None
_crawlers = 0


class PrometheusExporter:
    """Serves the metrics of the process at ``PROMETHEUS_PATH``.

    The process has one endpoint: it starts with the first crawler that
    asks for it and stops with the last one to end. A port that cannot be
    bound is logged as an error; the crawl goes on without the endpoint.
    """

    logger: Any

    def __init__(self, host: str, port: int, path: str, metrics: Metrics) -> None:
        self.host = host
        self.port = int(port)
        self.path = path
        self.metrics = metrics
        self.logger = getattr(self, 'logger', None) or _module_logger

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> PrometheusExporter:
        if not crawler.settings.getbool('PROMETHEUS_ENABLED'):
            raise NotConfigured
        o = cls(crawler.settings['PROMETHEUS_HOST'], crawler.settings.getint('PROMETHEUS_PORT'),
                crawler.settings['PROMETHEUS_PATH'], getattr(crawler, 'metrics', None) or registry)
        crawler.signals.connect(o.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(o.spider_closed, signal=signals.spider_closed)
        return o

    @classmethod
    def address(cls) -> tuple[str, int] | None:
        """Where the endpoint listens, when it does."""
        return _server[1] if _server else None

    @classmethod
    def waiting(cls) -> int:
        """How many crawlers asked for the endpoint and are not over."""
        return _crawlers

    async def spider_opened(self, spider: Spider) -> None:
        global _crawlers
        _crawlers += 1
        if _server is None:
            try:
                await self._start(spider)
            except OSError as exc:
                self.logger.error(
                    "The Prometheus endpoint http://{host}:{port}{path} could not start: {error}. "
                    "The crawl goes on without it",
                    host=self.host, port=self.port, path=self.path, error=exc,
                    extra={'spider': spider})

    async def spider_closed(self, spider: Spider, reason: str) -> None:
        global _crawlers
        _crawlers = max(0, _crawlers - 1)
        if _crawlers == 0 and _server is not None:
            await self._stop()

    async def _start(self, spider: Spider) -> None:
        global _server
        host, path = self.host, self.path
        # 0 lets the system pick a port
        port = self.port or free_port(host)
        app = web.Application()
        app.router.add_get(path, self._answer)
        # nothing waits long for a client still holding a connection when the endpoint stops
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1.0)
        await runner.setup()
        try:
            await web.TCPSite(runner, host, port).start()
        except OSError:
            await runner.cleanup()
            raise
        _server = (runner, (host, port))
        self.logger.info("Prometheus metrics on http://{host}:{port}{path}",
                         host=host, port=port, path=path, extra={'spider': spider})

    async def _answer(self, request: web.Request) -> web.Response:
        response = web.Response(text=render(self.metrics), content_type='text/plain')
        response.headers['Content-Type'] = CONTENT_TYPE
        return response

    async def _stop(self) -> None:
        global _server
        server, _server = _server, None
        if server is not None:
            await server[0].cleanup()
