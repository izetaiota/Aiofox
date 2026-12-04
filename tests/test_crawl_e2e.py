"""End-to-end crawls against a local HTTP server.

They exercise the real engine, scheduler, dupefilter, retry middleware and
feed exporter together. Every crawl waits for the engine's 5s heartbeat to
notice idleness, so each test takes a few seconds.
"""
import asyncio
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, quote

from aiofox import call_grace_instance
from aiofox.exceptions import DropItem, HttpError, NotConfigured
from aiofox.http import Request
from aiofox.item import Field, Item
from aiofox.settings import Settings
from aiofox.spider import Spider

LIST_PAGE = b"""<html><body>
<a href="/a">a</a><a href="/b">b</a><a href="/a">a again</a>
<a href="/flaky">flaky</a><a href="/ok">ok</a>
</body></html>"""
PAGE = b'<html><body><h1>%s</h1></body></html>'
# empty until its inline script runs: only a browser renders it
SPA_PAGE = b"""<html><body><div id="app"></div><img src="/pixel.png"><script>
const params = new URLSearchParams(location.search);
if (params.get('set')) document.cookie = 'sess=' + params.get('set') + '; path=/';
const session = (document.cookie.match(/sess=(\\w+)/) || [null, 'none'])[1];
document.getElementById('app').textContent = 'js-rendered:' + session;
</script></body></html>"""
# still empty when the `load` event fires: its markup comes from a request answered later
SPA_LATE_PAGE = b"""<html><body><div id="app"></div><script>
fetch('/late.json').then(function (r) { return r.json(); }).then(function (d) {
    document.getElementById('app').innerHTML = '<span>' + d.message + '</span>';
});
</script></body></html>"""
PNG_1X1 = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452'
    '00000001000000010802000000907753'
    'de0000000c4944415478da63f8cfc000'
    '0003010100f70341430000000049454e'
    '44ae426082')


# plain HTML with an empty placeholder: only a browser fills in the markup
NEEDS_JS_PAGE = b"""<html><body><div id="app"></div><script>
document.getElementById('app').innerHTML = '<span class="rendered">js</span>';
</script></body></html>"""


# changes once its button is clicked
CLICK_PAGE = b"""<html><body><div id="app"><button id="more">More</button></div><script>
document.getElementById('more').addEventListener('click', function () {
    setTimeout(function () {
        document.getElementById('app').innerHTML = '<span>clicked</span>';
    }, 100);
});
</script></body></html>"""
# says what was typed in its input, and when Enter was pressed
FORM_PAGE = b"""<html><body><div id="app"><input id="name"></div><output id="out"></output><script>
var input = document.getElementById('name'), out = document.getElementById('out');
input.addEventListener('input', function () { out.textContent = 'typed ' + input.value; });
input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter') out.textContent = 'submitted ' + input.value;
});
</script></body></html>"""
# notices a scroll
SCROLL_PAGE = b"""<html><body><div id="app"></div><div style="height: 3000px"></div><script>
var done = false;
window.addEventListener('scroll', function () {
    if (!done && window.scrollY > 0) {
        done = true;
        document.getElementById('app').textContent = 'scrolled';
    }
});
</script></body></html>"""
# binary content, with and without a helpful Content-Type
FILE_BODY = bytes(range(256)) * 4 + b'aiofox'
# an image only by its name: what an error page served as image/png looks like
FAKE_PNG = b'<html><body>not an image</body></html>'
# what the browser reports about itself, as JSON
ENV_PAGE = b"""<html><body><div id="app"></div><script>
var env = {
    ua: navigator.userAgent, language: navigator.language,
    zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    size: window.innerWidth + 'x' + window.innerHeight, scale: window.devicePixelRatio,
};
document.getElementById('app').textContent = JSON.stringify(env);
</script></body></html>"""


def playwright_available():
    return importlib.util.find_spec('playwright') is not None


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hits = defaultdict(int)
        self.bodies = []  # the bodies of the POST requests, in arrival order
        self.lock = threading.Lock()
        self.connections = 0  # the TCP connections accepted so far
        self.proxies_text = ''  # what /proxies answers, for PROXY_LIST_URL
        self.turns = 0  # how many times /cookies/rotate answered

    def get_request(self):
        """Count the connections: a handler that keeps them open needs few."""
        connection, address = super().get_request()
        self.connections += 1
        return connection, address

    def handle_error(self, request, client_address):
        # a client giving up on a slow route (or being shut down) is not a test failure
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def _respond(self, status, body, headers=None, content_type='text/html; charset=utf-8'):
        """Answer; a header given as a list is sent once per item (``Set-Cookie``)."""
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for name, value in (headers or {}).items():
            for item in (value if isinstance(value, (list, tuple)) else [value]):
                self.send_header(name, item)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._handle()

    def do_POST(self):
        with self.server.lock:
            self.server.bodies.append(self.rfile.read(int(self.headers.get('Content-Length') or 0)))
        self._handle()

    def _handle(self):
        with self.server.lock:
            self.server.hits[self.path] += 1
            hit = self.server.hits[self.path]
        path, _, query = self.path.partition('?')
        if path == '/list':
            body = LIST_PAGE
        elif path == '/slow':
            # answers after `secs` seconds (2 by default): only an interrupted crawl leaves it in flight
            time.sleep(float((parse_qs(query).get('secs') or ['2'])[0]))
            body = PAGE % b'slow'
        elif path == '/job':
            body = b'<html><body>%s</body></html>' % b''.join(
                b'<a href="/job/%d">%d</a>' % (n, n) for n in range(1, 13))
        elif path.startswith('/job/'):
            body = PAGE % path[len('/job/'):].encode()
        elif path == '/redirect':
            # a chain of `times` redirects that ends on `to`
            params = parse_qs(query)
            times = int((params.get('times') or ['1'])[0])
            target = (params.get('to') or ['/ok'])[0]
            status = int((params.get('status') or ['302'])[0])
            if times > 1:
                location = f'/redirect?to={quote(target, safe="")}&times={times - 1}&status={status}'
            else:
                location = target
            self._respond(status, b'', {'Location': location})
            return
        elif path == '/loop':
            self._respond(302, b'', {'Location': '/loop'})
            return
        elif path == '/proxies':
            # what PROXY_LIST_URL answers: the text the test put on the server
            self._respond(200, self.server.proxies_text.encode(), content_type='application/json')
            return
        elif path == '/cookies/set':
            self._respond(200, b'cookies set', {'Set-Cookie': ['a=1; Path=/', 'b=2; Path=/']})
            return
        elif path == '/cookies/redirect':
            # sets a cookie and redirects to `to` (/echo)
            target = (parse_qs(query).get('to') or ['/echo'])[0]
            self._respond(302, b'', {'Set-Cookie': 'hop=1; Path=/', 'Location': target})
            return
        elif path == '/cookies/rotate':
            # gives `sid` a new value, then redirects: `times` times in a row, to `to` (/echo) at the end
            with self.server.lock:
                self.server.turns += 1
            params = parse_qs(query)
            to = (params.get('to') or ['/echo'])[0]
            times = int((params.get('times') or ['1'])[0])
            target = f'/cookies/rotate?to={quote(to, safe="")}&times={times - 1}' if times > 1 else to
            self._respond(302, b'', {'Set-Cookie': f'sid={self.server.turns}; Path=/', 'Location': target})
            return
        elif path == '/echo':
            # the request headers, as the server received them
            echoed = json.dumps({name.lower(): value for name, value in self.headers.items()})
            self._respond(200, echoed.encode(), content_type='application/json')
            return
        elif path in ('/banned', '/banned/then'):
            # the site refuses: always for /banned; for /banned/then the first `times` times (1 by
            # default), with `status` (403 by default)
            if path == '/banned' or hit <= int((parse_qs(query).get('times') or ['1'])[0]):
                params = parse_qs(query)
                status = int((params.get('status') or ['403'])[0])
                self._respond(status, b'<html><body><h1>Forbidden</h1></body></html>')
                return
            body = PAGE % b'allowed'
        elif path == '/captcha':
            body = b'<html><body><form id="captcha">Verify you are human</form></body></html>'
        elif path == '/banned/browser':
            # refused unless a browser asks: Chromium says what it wants the page for
            if 'Sec-Fetch-Dest' not in self.headers:
                self._respond(403, b'<html><body><h1>Forbidden</h1></body></html>')
                return
            body = PAGE % b'browser'
        elif path == '/needs-js':
            body = NEEDS_JS_PAGE
        elif path == '/spa':
            body = SPA_PAGE
        elif path == '/spa-late':
            body = SPA_LATE_PAGE
        elif path == '/spa-click':
            body = CLICK_PAGE
        elif path == '/spa-form':
            body = FORM_PAGE
        elif path == '/spa-scroll':
            body = SCROLL_PAGE
        elif path == '/spa-env':
            body = ENV_PAGE
        elif path == '/late.json':
            time.sleep(1)  # after the `load` event: only an explicit wait gets the markup
            self._respond(200, b'{"message": "late data"}', content_type='application/json')
            return
        elif path == '/pixel.png':
            self._respond(200, PNG_1X1, content_type='image/png')
            return
        elif path == '/file.bin':
            self._respond(200, FILE_BODY, content_type='application/octet-stream')
            return
        elif path == '/img.png':
            self._respond(200, PNG_1X1, content_type='image/png')
            return
        elif path == '/fake.png':
            self._respond(200, FAKE_PNG, content_type='image/png')
            return
        elif path == '/flaky':
            # the first two attempts are told to slow down, the third succeeds
            if hit <= 2:
                self._respond(503, b'slow down', {'Retry-After': '1'})
                return
            body = PAGE % b'flaky'
        elif path == '/fail':
            self._respond(500, b'boom')
            return
        elif path in ('/a', '/b', '/ok'):
            body = PAGE % path.encode()[1:]
        else:
            self._respond(404, b'not found')
            return
        self._respond(200, body)

    def log_message(self, *args):
        pass


class _CrawlCase(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.server = _Server(('127.0.0.1', 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def hits(self, path):
        return self.server.hits[path]

    async def crawl(self, spidercls, start_urls=None, spider_kwargs=None, **settings):
        """Run *spidercls* through a real CrawlerProcess; return (crawler, process)."""
        settings.setdefault('LOG_LEVEL', 'ERROR')
        settings.setdefault('RETRY_BACKOFF_BASE', 0)
        process = call_grace_instance("crawler_process", Settings(settings))
        crawler = process.create_crawler(
            spidercls, start_urls=start_urls or [], **(spider_kwargs or {}))
        process.crawl(crawler)
        await asyncio.wait_for(process.run(), timeout=90)
        return crawler, process


class PageItem(Item):
    url = Field(py_type=str, required=True)
    title = Field(py_type=str)


class DropBPipeline:
    """Drops every item whose URL ends with /b."""

    async def process_item(self, item, spider):
        if item.get('url', '').endswith('/b'):
            raise DropItem("no b's please")
        return item


# -- spiders -----------------------------------------------------------------


class ListSpider(Spider):
    name = 'e2e_list'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    async def parse(self, response):
        self.visited.append(response.url)
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


class ItemSpider(Spider):
    name = 'e2e_items'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    async def parse(self, response):
        self.visited.append(response.url)
        item = PageItem()
        item['url'] = response.url
        item['title'] = response.css('h1::text').get()
        yield item
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


class FailSpider(Spider):
    name = 'e2e_fail'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None
    failures = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []
        self.failures = []

    async def parse(self, response):
        self.visited.append(response.status)
        yield  # callbacks are async generators: a bare yield returns no request and no item

    async def errback(self, failure):
        self.failures.append(type(failure).__name__)
        yield


class AdaptiveSpider(ListSpider):
    name = 'e2e_adaptive'
    custom_settings = {
        'SPIDER_IDLE': False,
        'ADAPTIVE_CONCURRENCY_ENABLED': True,
        'ADAPTIVE_CONCURRENCY_WINDOW_SIZE': 5,
        'ADAPTIVE_CONCURRENCY_ADJUSTMENT_INTERVAL': 1,
        'ADAPTIVE_CONCURRENCY_MAX_REQUESTS': 64,
    }


class BrowserMissingSpider(Spider):
    name = 'e2e_browser_missing'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None
    failures = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []
        self.failures = []

    async def start_requests(self):
        yield self.di.get('request')(f'{self.start_urls[0]}/ok')
        yield self.di.get('request')(
            f'{self.start_urls[0]}/list', meta={'playwright': True}, errback=self.errback)

    async def parse(self, response):
        self.visited.append(response.url)
        yield

    async def errback(self, failure):
        self.failures.append(failure)
        yield


class PlainCallbackSpider(Spider):
    """Callbacks written as plain coroutines, without any ``yield``."""

    name = 'e2e_plain_callback'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    async def parse(self, response):
        self.visited.append(response.url)
        return {'url': response.url}


class UnencodableSpider(Spider):
    """Some requests hold something no queue can serialize."""

    name = 'e2e_unencodable'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None
    visited = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.visited = []

    async def start_requests(self):
        yield Request(self.base_url + '/a', callback=self.parse)
        yield Request(self.base_url + '/b', callback=self.parse,
                      meta={'action': lambda page: None})
        yield Request(self.base_url + '/ok', callback=self.parse)

    async def parse(self, response):
        self.visited.append(response.url)
        if response.url.endswith('/a'):
            # the same, from a callback this time
            yield Request(self.base_url + '/a', dont_filter=True,
                          meta={'action': lambda page: None})
        yield


# -- tests -------------------------------------------------------------------


class TestCrawlEndToEnd(_CrawlCase):

    async def test_dedupe_retry_and_crawl_complete(self):
        crawler, _ = await self.crawl(ListSpider, [f'{self.base}/list'], SPIDER_IDLE=False)
        stats = crawler.stats.get_stats()
        spider = crawler.spider

        # /a is linked twice but downloaded once: the dupefilter dropped the second one
        self.assertEqual(self.hits('/a'), 1)
        self.assertEqual(self.hits('/b'), 1)
        self.assertEqual(stats.get('dupefilter/filtered'), 1)
        # /flaky answered 503 twice, then 200 on the retried third attempt
        self.assertEqual(self.hits('/flaky'), 3)
        self.assertEqual(stats.get('retry/count'), 2)
        self.assertEqual(stats.get('retry/status_code_count/503'), 2)
        self.assertIn(f'{self.base}/flaky', spider.visited)
        self.assertEqual(stats.get('response_received_count'), 5)
        self.assertEqual(stats.get('finish_reason'), 'finished')

    async def test_the_crawl_itself_does_not_depend_on_the_stats(self):
        # STATS_CLASS names the collector: the dummy one counts nothing
        crawler, _ = await self.crawl(
            ListSpider, [f'{self.base}/list'], SPIDER_IDLE=False,
            STATS_CLASS='aiofox.libs.statscollectors.DummyStatsCollector')
        # dedupe, retry and parsing went on as with the default collector
        self.assertEqual(self.hits('/a'), 1)
        self.assertEqual(self.hits('/flaky'), 3)
        self.assertIn(f'{self.base}/flaky', crawler.spider.visited)
        self.assertEqual(crawler.stats.get_stats(), {})

    async def test_a_crawl_keeps_one_connection_to_a_host(self):
        # one request at a time per domain: they follow each other on the same connection
        await self.crawl(ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False,
                         CONCURRENT_REQUESTS_PER_DOMAIN=1)
        self.assertEqual(self.hits('/job/12'), 1)  # the last of the twelve linked pages was crawled
        self.assertEqual(self.server.connections, 1)

    async def test_retry_gives_up_after_max_times(self):
        crawler, _ = await self.crawl(
            FailSpider, [f'{self.base}/fail'], SPIDER_IDLE=False, RETRY_TIMES=2)
        stats = crawler.stats.get_stats()
        # 1 attempt + 2 retries, then the request is abandoned
        self.assertEqual(self.hits('/fail'), 3)
        self.assertEqual(stats.get('retry/count'), 2)
        self.assertEqual(stats.get('retry/max_reached'), 1)

    async def test_feed_export_and_dropped_items(self):
        tmpdir = tempfile.mkdtemp()
        jsonl = os.path.join(tmpdir, 'items.jsonl')
        csv = os.path.join(tmpdir, 'items.csv')
        crawler, _ = await self.crawl(
            ItemSpider,
            [f'{self.base}/list'],
            SPIDER_IDLE=False,
            ITEM_PIPELINES={f'{__name__}.DropBPipeline': 300},
            FEEDS={
                jsonl: {'format': 'jsonlines', 'overwrite': True},
                csv: {'format': 'csv', 'overwrite': True},
            },
        )
        stats = crawler.stats.get_stats()

        with open(jsonl, encoding='utf-8') as f:
            lines = [json.loads(line) for line in f if line.strip()]
        exported = sorted(line['url'] for line in lines)
        # /b was scraped, then dropped by the pipeline, so it never reaches the feeds
        self.assertEqual(exported, sorted([
            f'{self.base}/list', f'{self.base}/a', f'{self.base}/flaky', f'{self.base}/ok']))
        self.assertNotIn(f'{self.base}/b', exported)
        titles = {line['url']: line['title'] for line in lines}
        self.assertEqual(titles[f'{self.base}/a'], 'a')
        self.assertIsNone(titles[f'{self.base}/list'])  # the list page has no <h1>
        self.assertEqual(stats.get('item_scraped_count'), 4)
        self.assertEqual(stats.get('item_dropped_count'), 1)
        self.assertEqual(stats.get(f'feedexport/success_count/{jsonl}'), 4)
        self.assertEqual(stats.get(f'feedexport/success_count/{csv}'), 4)

        with open(csv, encoding='utf-8', newline='') as f:
            rows = f.read().splitlines()
        self.assertEqual(rows[0], 'url,title')
        self.assertEqual(len(rows), 5)

    async def test_feed_append_keeps_existing_lines(self):
        tmpdir = tempfile.mkdtemp()
        jsonl = os.path.join(tmpdir, 'items.jsonl')
        with open(jsonl, 'w', encoding='utf-8') as f:
            f.write('{"old": true}\n')
        await self.crawl(
            ItemSpider, [f'{self.base}/list'], SPIDER_IDLE=False,
            FEEDS={jsonl: {'format': 'jsonlines'}})
        with open(jsonl, encoding='utf-8') as f:
            lines = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(lines[0], {'old': True})
        self.assertEqual(len(lines), 6)

    async def test_adaptive_concurrency_runs_on_frozen_settings(self):
        crawler, _ = await self.crawl(
            AdaptiveSpider, [f'{self.base}/list'], SPIDER_IDLE=False)
        stats = crawler.stats.get_stats()
        # enabling the middleware used to abort the crawl with a TypeError
        self.assertEqual(stats.get('response_received_count'), 5)
        self.assertEqual(stats.get('finish_reason'), 'finished')
        downloader = crawler.engine.downloader
        self.assertIsInstance(downloader.total_concurrency, int)
        self.assertGreaterEqual(downloader.total_concurrency, 1)

    async def test_a_request_the_queue_cannot_encode_is_dropped_not_fatal(self):
        # used to abort the whole crawl before its first request was downloaded
        crawler, _ = await self.crawl(
            UnencodableSpider, [self.base], spider_kwargs={'base_url': self.base})
        self.assertEqual(crawler.spider.visited, [f'{self.base}/a', f'{self.base}/ok'])
        self.assertEqual(crawler.stats.get_value('scheduler/enqueued/error'), 2)
        self.assertEqual(crawler.stats.get_value('finish_reason'), 'finished')

    async def test_browser_request_without_playwright_fails_cleanly(self):
        # simulate a machine without Playwright whatever this one has installed
        with patch.dict(sys.modules, {'playwright.async_api': None}):
            crawler, _ = await self.crawl(
                BrowserMissingSpider, [self.base], SPIDER_IDLE=False)
        stats = crawler.stats.get_stats()
        spider = crawler.spider
        # the HTTP request completed; the browser one failed with a clear error and
        # was not retried
        self.assertEqual(spider.visited, [f'{self.base}/ok'])
        self.assertEqual(len(spider.failures), 1)
        self.assertIn('Playwright is not installed', str(spider.failures[0]))
        self.assertNotIn('retry/count', stats)
        # the browser request never fell back to the HTTP handler
        self.assertEqual(self.hits('/list'), 0)
        # the browser handler was created lazily and closed with the downloader
        self.assertIsNone(crawler.engine.downloader.browser_handler.pool._browser)

    async def test_callback_without_yield_is_supported(self):
        crawler, _ = await self.crawl(PlainCallbackSpider, [f'{self.base}/a'], SPIDER_IDLE=False)
        stats = crawler.stats.get_stats()
        # a callback without `yield` used to make the scraper loop on it forever
        self.assertEqual(crawler.spider.visited, [f'{self.base}/a'])
        self.assertEqual(stats.get('item_scraped_count'), 1)
        self.assertEqual(stats.get('finish_reason'), 'finished')
        self.assertNotIn('spider_exceptions/AttributeError', stats)


class HybridSpider(Spider):
    """The same URL fetched through HTTP and through the browser pool."""

    name = 'e2e_hybrid'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None
    results = None
    flags = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.results = {}
        self.flags = {}

    def record(self, key, response):
        self.results[key] = response.css('#app::text').get()
        self.flags[key] = list(response.flags)

    async def start_requests(self):
        spa = self.base_url + '/spa'
        yield Request(spa, meta={'playwright': True}, callback=self.browser)
        yield Request(spa, dont_filter=True, callback=self.http)
        yield Request(spa + '?set=alpha', meta={'playwright': True, 'session_id': 'alpha'},
                      callback=self.login)
        yield Request(spa, meta={'playwright': True, 'session_id': 'beta'},
                      dont_filter=True, callback=self.session_beta)
        yield Request(spa, meta={'playwright': True, 'playwright_block_resources': False},
                      dont_filter=True, callback=self.unblocked)

    async def browser(self, response):
        self.record('browser', response)
        yield

    async def http(self, response):
        self.record('http', response)
        yield

    async def login(self, response):
        self.record('login', response)
        # the second request of the session only starts once the first one set its cookie
        yield Request(self.base_url + '/spa', meta={'playwright': True, 'session_id': 'alpha'},
                      dont_filter=True, callback=self.session_alpha)

    async def session_alpha(self, response):
        self.record('alpha', response)
        yield

    async def session_beta(self, response):
        self.record('beta', response)
        yield

    async def unblocked(self, response):
        self.record('unblocked', response)
        yield


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestHybridCrawlWithBrowser(_CrawlCase):
    """Real-browser crawl; needs `playwright install chromium` as well."""

    async def test_http_and_browser_requests_share_one_spider(self):
        try:
            crawler, _ = await self.crawl(
                HybridSpider, [self.base], spider_kwargs={'base_url': self.base})
        except NotConfigured as exc:  # pragma: no cover - depends on the machine
            self.skipTest(str(exc))
        spider = crawler.spider

        # the page is empty without JavaScript and rendered by the browser
        self.assertIsNone(spider.results['http'])
        self.assertEqual(spider.results['browser'], 'js-rendered:none')
        self.assertNotIn('playwright', spider.flags['http'])
        self.assertIn('playwright', spider.flags['browser'])

        # session contexts keep their cookies and stay isolated from each other
        self.assertEqual(spider.results['login'], 'js-rendered:alpha')
        self.assertEqual(spider.results['alpha'], 'js-rendered:alpha')
        self.assertEqual(spider.results['beta'], 'js-rendered:none')

        # images are blocked by default; only the request that opted out loaded one
        self.assertEqual(spider.results['unblocked'], 'js-rendered:none')
        self.assertEqual(self.hits('/pixel.png'), 1)

        stats = crawler.stats.get_stats()
        self.assertEqual(stats.get('response_received_count'), 6)
        self.assertEqual(stats.get('finish_reason'), 'finished')
        # the browser was launched for this crawl only and shut down with it
        self.assertFalse(crawler.engine.downloader.browser_handler.pool.connected)


class LateSpider(Spider):
    """The same late-rendered page, waited for in three different ways."""

    name = 'e2e_late'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None
    seen = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = {}

    async def start_requests(self):
        url = self.base_url + '/spa-late'
        yield Request(url, dont_filter=True, meta={'playwright': True, 'way': 'load'})
        yield Request(url, dont_filter=True, meta={
            'playwright': True, 'way': 'selector', 'playwright_wait_for': '#app span'})
        yield Request(url, dont_filter=True, meta={
            'playwright': True, 'way': 'networkidle', 'playwright_wait_until': 'networkidle'})

    async def parse(self, response):
        self.seen[response.meta['way']] = response.css('#app span::text').get()
        yield


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestLateMarkupWithBrowser(_CrawlCase):
    """Real-browser crawl; needs `playwright install chromium` as well."""

    async def test_markup_after_load_is_caught_by_waits_only(self):
        try:
            crawler, _ = await self.crawl(
                LateSpider, [self.base], spider_kwargs={'base_url': self.base})
        except NotConfigured as exc:  # pragma: no cover - depends on the machine
            self.skipTest(str(exc))
        # at `load` the data request is still pending; both waits see the rendered markup
        self.assertEqual(crawler.spider.seen, {
            'load': None, 'selector': 'late data', 'networkidle': 'late data'})


class ActionSpider(Spider):
    """The same interactive pages, with and without page actions."""

    name = 'e2e_actions'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None
    seen = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = {}

    async def start_requests(self):
        base, browser = self.base_url, {'playwright': True}
        yield Request(base + '/spa-click', dont_filter=True, meta={**browser, 'way': 'no action'})
        yield Request(base + '/spa-click', dont_filter=True, meta={**browser, 'way': 'click', 'playwright_page_action': [
            {'click': '#more'}, {'wait_for': '#app span'}]})
        yield Request(base + '/spa-form', dont_filter=True, meta={**browser, 'way': 'fill', 'playwright_page_action': {
            'fill': ['#name', 'aiofox']}})
        yield Request(base + '/spa-form', dont_filter=True, meta={**browser, 'way': 'press', 'playwright_page_action': [
            {'fill': ['#name', 'aiofox']}, {'press': 'Enter'}]})
        yield Request(base + '/spa-scroll', dont_filter=True, meta={**browser, 'way': 'scroll', 'playwright_page_action': {
            'scroll': 300}})

    async def parse(self, response):
        # what the app block and the output element say, joined
        self.seen[response.meta['way']] = '|'.join(
            response.xpath(f'string(//*[@id="{element}"])').get() for element in ('app', 'out'))
        yield


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestPageActionsWithBrowser(_CrawlCase):
    """Real-browser crawl; needs `playwright install chromium` as well."""

    async def test_actions_change_what_the_response_contains(self):
        try:
            crawler, _ = await self.crawl(
                ActionSpider, [self.base], spider_kwargs={'base_url': self.base})
        except NotConfigured as exc:  # pragma: no cover - depends on the machine
            self.skipTest(str(exc))
        self.assertEqual(crawler.spider.seen, {
            'no action': 'More|',       # left alone: the button is still there
            'click': 'clicked|',
            'fill': '|typed aiofox',
            'press': '|submitted aiofox',
            'scroll': 'scrolled|',
        })
        self.assertEqual(crawler.stats.get_stats().get('finish_reason'), 'finished')


class OptionSpider(Spider):
    """Cookies, a screenshot, a time budget and a fingerprint, each asked for by the request."""

    name = 'e2e_options'
    custom_settings = {
        'SPIDER_IDLE': False,
        'PLAYWRIGHT_USER_AGENT': 'aiofox-e2e',
        'PLAYWRIGHT_VIEWPORT': {'width': 321, 'height': 234},
        'PLAYWRIGHT_LOCALE': 'fr-FR',
        'PLAYWRIGHT_TIMEZONE_ID': 'Asia/Tokyo',
        'PLAYWRIGHT_EXTRA_CONTEXT_ARGS': {'device_scale_factor': 2},
    }
    base_url = None
    shots = None
    seen = None
    failures = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = {}
        self.failures = []

    async def start_requests(self):
        spa, browser = self.base_url + '/spa', {'playwright': True}
        yield Request(self.base_url + '/spa-env', meta={**browser, 'way': 'env'})
        yield Request(spa, dont_filter=True, meta={**browser, 'way': 'own cookie',
                                                   'playwright_cookies': {'sess': 'gamma'}})
        yield Request(spa, dont_filter=True, meta={**browser, 'way': 'no cookie'})
        yield Request(spa, dont_filter=True, meta={**browser, 'way': 'session cookie',
                                                   'session_id': 'delta', 'playwright_cookies': {'sess': 'delta'}})
        yield Request(spa, dont_filter=True, meta={**browser, 'way': 'screenshot',
                                                   'playwright_screenshot': True,
                                                   'playwright_screenshot_path': self.shots})
        yield Request(self.base_url + '/slow?secs=3', meta={**browser, 'way': 'timeout',
                                                            'playwright_timeout': 0.5},
                      errback=self.timed_out)

    async def parse(self, response):
        way = response.meta['way']
        if way == 'env':
            self.seen[way] = json.loads(response.css('#app::text').get())
        elif way == 'screenshot':
            pool = self.crawler.engine.downloader.browser_handler.pool.stats()
            self.seen[way] = (response.meta['playwright_screenshot'][:8],
                              response.meta['playwright_screenshot_file'], pool)
        else:
            self.seen[way] = response.css('#app::text').get()
        yield

    async def timed_out(self, failure):
        self.failures.append(failure)
        yield


@unittest.skipUnless(playwright_available(), "Playwright is not installed (pip install aiofox[playwright])")
class TestPageOptionsWithBrowser(_CrawlCase):
    """Real-browser crawl; needs `playwright install chromium` as well."""

    async def test_cookies_screenshot_timeout_and_fingerprint(self):
        shots = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(shots, ignore_errors=True))
        try:
            crawler, _ = await self.crawl(
                OptionSpider, [self.base], spider_kwargs={'base_url': self.base, 'shots': shots})
        except NotConfigured as exc:  # pragma: no cover - depends on the machine
            self.skipTest(str(exc))
        spider, seen = crawler.spider, crawler.spider.seen

        # the cookies of a request stay with it: the pooled context never saw them
        self.assertEqual(seen['own cookie'], 'js-rendered:gamma')
        self.assertEqual(seen['no cookie'], 'js-rendered:none')
        self.assertEqual(seen['session cookie'], 'js-rendered:delta')

        magic, written, pool = seen['screenshot']
        self.assertEqual(magic, b'\x89PNG\r\n\x1a\n')
        self.assertEqual(os.path.basename(written),
                         hashlib.sha1(f'{self.base}/spa'.encode()).hexdigest()[:16] + '.png')
        with open(written, 'rb') as f:
            self.assertEqual(f.read()[:8], b'\x89PNG\r\n\x1a\n')  # written by Playwright itself
        # counted while this very page was handled: its context of its own is gone already
        self.assertEqual((pool['one_off'], pool['sessions']), (0, 1))

        # the page took 3 seconds to answer: the half second budget ended it
        self.assertEqual([type(exc).__name__ for exc in spider.failures], ['TimeoutError'])

        self.assertEqual(seen['env'], {'ua': 'aiofox-e2e', 'language': 'fr-FR', 'zone': 'Asia/Tokyo',
                                       'size': '321x234', 'scale': 2})


class MediaItem(Item):
    name = Field(py_type=str, required=True)
    file_urls = Field(py_type=list, default=list)
    files = Field(py_type=list, default=list)
    image_urls = Field(py_type=list, default=list)
    images = Field(py_type=list, default=list)


class MediaSpider(Spider):
    """Two items that list files; the crawl has to wait for them to be stored."""

    name = 'e2e_media'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None

    async def start_requests(self):
        yield Request(self.base_url + '/list', callback=self.parse)

    async def parse(self, response):
        base = self.base_url
        # the same file for both items, the same image listed twice, a file that does not exist
        yield MediaItem(name='first', file_urls=[base + '/file.bin', base + '/missing.bin'],
                        image_urls=[base + '/img.png', base + '/fake.png'])
        yield MediaItem(name='second', file_urls=[base + '/file.bin'],
                        image_urls=[base + '/img.png', base + '/img.png'])


class TestMediaPipelinesEndToEnd(_CrawlCase):

    async def test_files_and_images_are_stored_before_the_items_are_exported(self):
        tmpdir = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        jsonl = os.path.join(tmpdir, 'items.jsonl')
        crawler, _ = await self.crawl(
            MediaSpider, [self.base], spider_kwargs={'base_url': self.base},
            ITEM_PIPELINES={
                'aiofox.libs.pipelines.FilesPipeline': 1,
                'aiofox.libs.pipelines.ImagesPipeline': 2,
            },
            FILES_STORE=os.path.join(tmpdir, 'files'),
            IMAGES_STORE=os.path.join(tmpdir, 'images'),
            IMAGES_THUMBS={'small': (50, 50)},
            FEEDS={jsonl: {'format': 'jsonlines', 'overwrite': True}},
        )
        with open(jsonl, encoding='utf-8') as f:
            exported = {item['name']: item for item in map(json.loads, f)}

        # a URL is downloaded once, whatever the number of items (and of listings) asking for it
        self.assertEqual(self.hits('/file.bin'), 1)
        self.assertEqual(self.hits('/img.png'), 1)

        checksum = hashlib.sha1(FILE_BODY).hexdigest()
        path = f'{checksum[:2]}/{checksum[2:4]}/{checksum}.bin'
        with open(os.path.join(tmpdir, 'files', *path.split('/')), 'rb') as f:
            self.assertEqual(f.read(), FILE_BODY)
        self.assertEqual(exported['first']['files'], [
            {'url': f'{self.base}/file.bin', 'path': path, 'checksum': checksum, 'status': 'downloaded'}])
        # whether an item saw the download or the file that was there depends on timing
        self.assertEqual(exported['first']['files'][0]['path'], exported['second']['files'][0]['path'])

        checksum = hashlib.sha1(PNG_1X1).hexdigest()
        thumb = f'thumbs/small/{checksum[:2]}/{checksum[2:4:]}/{checksum}.jpg'
        for item in exported.values():
            self.assertEqual(item['images'], [{
                'url': f'{self.base}/img.png',
                'path': f'{checksum[:2]}/{checksum[2:4:]}/{checksum}.png',
                'checksum': checksum,
                'status': item['images'][0]['status'],   # 'downloaded' or 'uptodate', see above
                'thumbnails': {'small': thumb},
            }])
            self.assertIn(item['images'][0]['status'], ('downloaded', 'uptodate'))
        with open(os.path.join(tmpdir, 'images', *thumb.split('/')), 'rb') as f:
            self.assertEqual(f.read()[:3], b'\xff\xd8\xff')  # a JPEG thumbnail

        # what could not be kept is reported, the items go on without it
        stats = crawler.stats.get_stats()
        self.assertEqual(stats.get('file_error_count'), 1)
        self.assertEqual(stats.get('image_error_count'), 1)
        self.assertEqual(stats.get('item_scraped_count'), 2)
        self.assertEqual(stats.get('finish_reason'), 'finished')


class DirectSpider(Spider):
    """Downloads requests from its callback, through the engine instead of the scheduler."""

    name = 'e2e_direct'
    custom_settings = {'SPIDER_IDLE': False}
    base_url = None
    seen = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seen = {}

    async def start_requests(self):
        yield Request(self.base_url + '/a', callback=self.parse)

    async def parse(self, response):
        base, engine = self.base_url, self.crawler.engine
        ok = await engine.download(Request(base + '/ok'), self)
        again = await engine.download(Request(base + '/ok'), self)  # no duplicate filter here
        self.seen['ok'] = (ok.status, ok.css('h1::text').get(), again.status)
        # the download follows what a middleware makes of the response: /flaky answers 503 twice
        self.seen['flaky'] = (await engine.download(Request(base + '/flaky'), self)).status
        try:
            await engine.download(Request(base + '/missing'), self)
        except HttpError as exc:
            self.seen['missing'] = exc.response.status
        yield


class TestEngineDownload(_CrawlCase):

    async def test_a_callback_gets_the_response_or_the_error(self):
        crawler, _ = await self.crawl(
            DirectSpider, [self.base], spider_kwargs={'base_url': self.base}, HTTPERROR_ENABLED=True)
        self.assertEqual(crawler.spider.seen, {'ok': (200, 'ok', 200), 'flaky': 200, 'missing': 404})
        stats = crawler.stats.get_stats()
        # nothing of it went through the scheduler, every response delivered was counted
        # (the two 503 answers of /flaky were turned into retries before that)
        self.assertEqual(stats.get('scheduler/enqueued/redis'), 1)
        self.assertEqual(stats.get('response_received_count'), 4)
        self.assertEqual(stats.get('finish_reason'), 'finished')


if __name__ == '__main__':
    unittest.main()
