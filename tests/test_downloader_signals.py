"""The downloader announces the requests it starts and the responses it hands
back to the engine. A real Downloader and Crawler, with stub middleware and
handlers: no network, no browser."""
import asyncio
import unittest
from types import SimpleNamespace

from aiofox import exceptions, signals
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.settings import Settings
from aiofox.utils.log import LogFormatter, logger

from test_downloader_slots import _GatedHandler, _settle, make_downloader


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Middleware:
    """Downloader middleware manager stand-in: passes everything through, and
    answers a failed download with ``answer`` when there is one."""

    answer = None

    async def process_request(self, spider, request):
        return None

    async def process_response(self, spider, request, response):
        return response

    async def process_exception(self, spider, request, exception):
        return self.answer if self.answer is not None else exception


class _Handler:
    """Download handler that notes its calls and answers each request with a
    page, or raises ``error``."""

    def __init__(self, events, error=None):
        self.events = events
        self.error = error

    async def download_request(self, request, spider):
        self.events.steps.append(('download', request.url))
        if self.error is not None:
            raise self.error
        return TextResponse(request.url, status=200, body=b'ok')


class _Events:
    """What the downloader did, in order, as seen by its signal handlers and by
    the engine (``output`` is the engine's entry point)."""

    def __init__(self):
        self.steps = []
        self.responses = []  # announced as downloaded
        self.outputs = []    # handed to the engine

    def reached(self, request, spider):
        self.steps.append(('reached', request.url))

    async def downloaded(self, response, request, spider):
        await asyncio.sleep(0)  # the downloader waits for coroutine handlers
        self.steps.append(('downloaded', response.url))
        self.responses.append(response)

    async def output(self, response, request, spider, queued_request):
        self.steps.append(('output', named(response)))
        self.outputs.append(response)


def named(response):
    """A response by its URL, anything else (a failed download) by its type."""
    if isinstance(response, TextResponse):
        return response.url
    return type(response).__name__


class TestDownloaderSignals(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.events = _Events()
        self.downloader = make_downloader(CONCURRENT_REQUESTS_PER_DOMAIN=1, CONCURRENT_REQUESTS=16)
        self.spider = self.downloader.crawler.spider
        self.downloader.middleware = _Middleware()
        self.downloader.handlers = _Handler(self.events)
        self.downloader.engine = SimpleNamespace(_handle_downloader_output=self.events.output)
        self.signals = self.downloader.crawler.signals
        self.listen(self.events.reached, signals.request_reached_downloader)
        self.listen(self.events.downloaded, signals.response_downloaded)
        await self.downloader.open(self.spider, self.downloader.engine)

    async def asyncTearDown(self):
        await self.downloader.close()

    def listen(self, handler, signal):
        self.signals.connect(handler, signal=signal)
        self.addCleanup(self.signals.disconnect, handler, signal=signal)

    def downloaded(self, url):
        """The steps of one request, from the slot queue to the engine."""
        return [('reached', url), ('download', url), ('downloaded', url), ('output', url)]

    async def test_a_request_is_announced_when_its_download_starts(self):
        dl = self.downloader
        dl.handlers = _GatedHandler()  # holds the response until its gate is opened
        first, second = Request('http://a.example/1'), Request('http://a.example/2')
        await dl.fetch(first)
        await dl.fetch(second)
        await _settle(dl)
        # one download per domain at a time: the second request still waits in its slot
        self.assertEqual(self.events.steps, [('reached', first.url)])

        dl.handlers.gate.set()
        await _settle(dl)
        # (`_GatedHandler` does not report its calls)
        steps = ('reached', 'downloaded', 'output')
        self.assertEqual(self.events.steps, [(step, url) for url in (first.url, second.url) for step in steps])
        # the response announced is the one the engine gets, with its request set
        for response, request, output in zip(self.events.responses, (first, second),
                                             self.events.outputs, strict=True):
            self.assertIs(response.request, request)
            self.assertIs(response, output)

    async def test_a_failed_download_is_not_a_downloaded_response(self):
        self.downloader.handlers = _Handler(self.events, error=exceptions.ConnectionError('boom'))
        await self.downloader.fetch(Request('http://a.example/'))
        await _settle(self.downloader)
        self.assertEqual(self.events.steps,
                         [('reached', 'http://a.example/'), ('download', 'http://a.example/'),
                          ('output', 'ConnectionError')])
        self.assertEqual(self.events.responses, [])
        self.assertIsInstance(self.events.outputs[0], exceptions.ConnectionError)

    async def test_a_response_a_middleware_makes_out_of_a_failure_is_announced(self):
        self.downloader.handlers = _Handler(self.events, error=exceptions.ConnectionError('boom'))
        self.downloader.middleware.answer = TextResponse('http://a.example/', status=503)
        await self.downloader.fetch(Request('http://a.example/'))
        await _settle(self.downloader)
        self.assertEqual(self.events.steps, self.downloaded('http://a.example/'))
        self.assertIs(self.events.outputs[0], self.downloader.middleware.answer)

    async def test_a_failing_signal_handler_does_not_stop_the_download(self):
        messages = []
        sink = logger.add(messages.append, level='ERROR')
        self.addCleanup(logger.remove, sink)

        def broken(request, spider):
            raise RuntimeError('bug in a signal handler')

        self.listen(broken, signals.request_reached_downloader)
        await self.downloader.fetch(Request('http://a.example/'))
        await _settle(self.downloader)
        self.assertEqual(self.events.steps, self.downloaded('http://a.example/'))
        # logged with the handler's traceback, like every failing signal handler
        self.assertIn('Error caught on signal handler', ''.join(messages))
        self.assertIn('RuntimeError: bug in a signal handler', ''.join(messages))

    async def test_request_left_downloader_is_never_sent(self):
        sent = []
        self.listen(lambda **kwargs: sent.append(kwargs), signals.request_left_downloader)
        await self.downloader.fetch(Request('http://a.example/'))
        await _settle(self.downloader)
        self.downloader.handlers = _Handler(self.events, error=exceptions.ConnectionError('boom'))
        await self.downloader.fetch(Request('http://a.example/fails'))
        await _settle(self.downloader)
        # a download that ends well and one that fails
        self.assertEqual([step for step, _ in self.events.steps],
                         ['reached', 'download', 'downloaded', 'output', 'reached', 'download', 'output'])
        self.assertEqual(sent, [])


if __name__ == '__main__':
    unittest.main()
