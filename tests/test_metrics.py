"""Runtime metrics: the metric types, what the downloader middleware counts,
the Prometheus text format and its endpoint, and what a real crawl leaves in
the metrics and in the stats."""
import socket
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from prometheus_client.parser import text_string_to_metric_families

from aiofox import exceptions, signals
from aiofox.http import Request
from aiofox.http.response.text import TextResponse
from aiofox.libs.extensions.logstats import LogStats
from aiofox.libs.metrics import Counter, Gauge, Histogram, Metrics, registry
from aiofox.libs.metrics.middleware import ATTEMPTS, LATENCY, RESPONSES, MetricsMiddleware
from aiofox.libs.metrics.prometheus import CONTENT_TYPE, PrometheusExporter, render
from aiofox.libs.statscollectors import MemoryStatsCollector
from aiofox.settings import Settings
from aiofox.signalmanager import SignalManager
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase

SPIDER = SimpleNamespace(name='quotes')


def setUpModule():
    # the engine logs at import time with the default DEBUG level; keep test output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


def collector():
    return MemoryStatsCollector(SimpleNamespace(settings=Settings()))


def parsed(text):
    """The samples of a Prometheus text: (name, sorted label pairs) -> value."""
    found = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            found[sample.name, tuple(sorted(sample.labels.items()))] = sample.value
    return found


class TestMetricTypes(unittest.TestCase):

    def test_a_counter_only_goes_up(self):
        counter = Counter('pages_total', ('spider',), 'Pages')
        self.assertEqual(counter.value('quotes'), 0.0)
        counter.inc('quotes')
        counter.inc('quotes', amount=4)
        counter.inc('other')
        # one series per combination of label values
        self.assertEqual(counter.value('quotes'), 5.0)
        self.assertEqual(counter.value('other'), 1.0)
        self.assertEqual(list(counter.samples()), [(('other',), 1.0), (('quotes',), 5.0)])

    def test_a_series_needs_every_label_value(self):
        counter = Counter('pages_total', ('spider', 'domain'))
        with self.assertRaisesRegex(ValueError, 'spider, domain'):
            counter.inc('quotes')

    def test_a_gauge_goes_up_and_down(self):
        gauge = Gauge('in_flight', ('spider',))
        gauge.set('quotes', value=3)
        gauge.inc('quotes')
        gauge.inc('quotes', amount=-5)
        self.assertEqual(gauge.get('quotes'), -1.0)

    def test_a_gauge_is_read_when_the_metrics_are_collected(self):
        gauge = Gauge('in_flight', ('spider',))
        reading = MagicMock(return_value=7)
        gauge.set_callback(reading, 'quotes')
        self.assertEqual(list(gauge.samples()), [(('quotes',), 7.0)])
        reading.return_value = 2
        self.assertEqual(list(gauge.samples()), [(('quotes',), 2.0)])
        gauge.clear_callback('quotes')
        gauge.clear_callback('never set')
        self.assertEqual(list(gauge.samples()), [])

    def test_a_histogram_keeps_the_values_per_bucket(self):
        histogram = Histogram('latency_seconds', buckets=(0.5, 0.1))
        self.assertEqual(histogram.upper_bounds, (0.1, 0.5))
        for value in (0.05, 0.2, 3.0):
            histogram.observe(value=value)
        # counted from the bottom up, as Prometheus counts them
        self.assertEqual(histogram.get(), ([1.0, 2.0], 3.0))
        self.assertEqual(histogram.sums[()], 3.25)
        self.assertEqual(list(histogram.samples()), [((), 0.0)])

    def test_a_histogram_needs_a_bucket(self):
        self.assertEqual(Histogram('latency_seconds').upper_bounds[0], 0.005)
        with self.assertRaises(ValueError):
            Histogram('latency_seconds', buckets=())


class TestMetrics(unittest.TestCase):

    def test_a_family_is_made_once(self):
        metrics = Metrics()
        counter = metrics.counter('pages_total', ('spider',), 'Pages')
        self.assertIs(metrics.counter('pages_total', ('spider',)), counter)
        self.assertIs(metrics.get('pages_total'), counter)
        self.assertEqual(metrics.families(), [counter])

    def test_a_name_cannot_be_two_things(self):
        metrics = Metrics()
        metrics.counter('pages_total', ('spider',))
        with self.assertRaises(ValueError):
            metrics.gauge('pages_total', ('spider',))
        with self.assertRaises(ValueError):
            metrics.counter('pages_total', ('spider', 'domain'))

    def test_the_families_come_by_name(self):
        metrics = Metrics()
        second = metrics.counter('b_total')
        first = metrics.counter('a_total')
        histogram = metrics.histogram('h_seconds')
        self.assertEqual(metrics.families(), [first, second, histogram])
        self.assertIn('h_seconds', metrics)
        metrics.clear()
        self.assertEqual(metrics.families(), [])


class TestMetricsMiddleware(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.metrics = Metrics()
        self.stats = collector()
        self.middleware = MetricsMiddleware(self.metrics, self.stats)

    @staticmethod
    def answer(url, status=200):
        return TextResponse(url, status=status, body=b'')

    def attempt(self, url):
        request = Request(url)
        self.middleware.process_request(request, SPIDER)
        return request

    def test_an_attempt_that_answers(self):
        request = self.attempt('https://example.com/a')
        self.middleware.process_response(request, self.answer(request.url), SPIDER)
        self.assertEqual(self.middleware.attempts.value('quotes', 'example.com'), 1.0)
        self.assertEqual(self.middleware.responses.value('quotes', 'example.com', '200'), 1.0)
        self.assertEqual(list(self.middleware.failures.samples()), [])
        self.assertEqual(self.middleware.latency.get('quotes', 'example.com')[1], 1.0)

    def test_an_attempt_that_fails(self):
        request = self.attempt('https://example.com/a')
        self.middleware.process_exception(request, exceptions.TimeoutError('too long'), SPIDER)
        self.assertEqual(self.middleware.failures.value('quotes', 'example.com', 'TimeoutError'), 1.0)
        self.assertEqual(list(self.middleware.responses.samples()), [])
        self.assertEqual(self.middleware.latency.get('quotes', 'example.com')[1], 1.0)

    def test_a_response_dropped_by_the_error_filter_is_no_failure(self):
        request = self.attempt('https://example.com/a')
        response = self.answer(request.url, status=404)
        self.middleware.process_response(request, response, SPIDER)
        self.middleware.process_exception(request, exceptions.HttpError(response), SPIDER)
        self.assertEqual(self.middleware.responses.value('quotes', 'example.com', '404'), 1.0)
        self.assertEqual(list(self.middleware.failures.samples()), [])
        # one attempt over, not two
        self.assertEqual(self.middleware.latency.get('quotes', 'example.com')[1], 1.0)

    def test_a_request_coming_back_in_place_of_a_response_is_left_alone(self):
        other = Request('https://example.com/b')
        self.assertIs(self.middleware.process_response(Request('https://example.com/a'), other, SPIDER), other)
        self.assertEqual(list(self.middleware.responses.samples()), [])

    def test_domains_are_counted_apart_up_to_the_cap(self):
        middleware = MetricsMiddleware(self.metrics, max_domains=2)
        for host in ('a.example', 'b.example', 'c.example', 'd.example'):
            middleware.process_request(Request(f'https://{host}/'), SPIDER)
        self.assertEqual(middleware.attempts.value('quotes', 'a.example'), 1.0)
        self.assertEqual(middleware.attempts.value('quotes', 'b.example'), 1.0)
        self.assertEqual(middleware.attempts.value('quotes', 'c.example'), 0.0)
        self.assertEqual(middleware.attempts.value('quotes', 'other'), 2.0)

    def test_the_domains_with_the_most_attempts_go_into_the_stats(self):
        middleware = MetricsMiddleware(self.metrics, self.stats, top_domains=2)
        for host, times in (('a.example', 3), ('b.example', 2), ('c.example', 1)):
            for _ in range(times):
                request = Request(f'https://{host}/')
                middleware.process_request(request, SPIDER)
                middleware.process_response(request, self.answer(request.url), SPIDER)
        request = Request('https://b.example/gone')
        middleware.process_request(request, SPIDER)
        middleware.process_exception(request, exceptions.ConnectionError('refused'), SPIDER)
        middleware.spider_closed(SPIDER, 'finished')
        stats = self.stats.get_stats()
        # a (3 attempts) and b (3, one failed) are told, c is not
        self.assertEqual(sorted(stats), [
            'metrics/a.example/attempts', 'metrics/a.example/failures', 'metrics/a.example/latency_avg',
            'metrics/b.example/attempts', 'metrics/b.example/failures', 'metrics/b.example/latency_avg'])
        self.assertEqual((stats['metrics/a.example/attempts'], stats['metrics/a.example/failures']), (3, 0))
        self.assertEqual((stats['metrics/b.example/attempts'], stats['metrics/b.example/failures']), (3, 1))
        self.assertGreaterEqual(stats['metrics/b.example/latency_avg'], 0.0)

    def crawler(self, **settings):
        crawler = SimpleNamespace(settings=Settings({'METRICS_ENABLED': True, **settings}), metrics=self.metrics,
                                  stats=self.stats, engine=SimpleNamespace())
        crawler.signals = SignalManager(crawler)
        crawler.engine.downloader = SimpleNamespace(
            active={'a request'}, queue_count=lambda: 3, transferring_count=lambda: 2, total_concurrency=16)
        return crawler

    async def test_the_downloader_is_read_while_the_spider_runs(self):
        crawler = self.crawler(METRICS_MAX_DOMAINS=5)
        middleware = MetricsMiddleware.from_crawler(crawler)
        self.assertEqual(middleware.max_domains, 5)
        await crawler.signals.send_catch_log_coroutine(signal=signals.spider_opened, spider=SPIDER)
        self.assertEqual({gauge.name: dict(gauge.samples()) for gauge in middleware.downloader_gauges}, {
            'aiofox_downloader_active': {('quotes',): 1.0},
            'aiofox_downloader_queued': {('quotes',): 3.0},
            'aiofox_downloader_transferring': {('quotes',): 2.0},
            'aiofox_downloader_concurrency': {('quotes',): 16.0},
        })
        await crawler.signals.send_catch_log_coroutine(signal=signals.spider_closed, spider=SPIDER, reason='finished')
        self.assertEqual([list(gauge.samples()) for gauge in middleware.downloader_gauges], [[], [], [], []])

    async def test_the_items_are_counted_by_outcome(self):
        crawler = self.crawler()
        middleware = MetricsMiddleware.from_crawler(crawler)
        item = object()
        await crawler.signals.send_catch_log_coroutine(signal=signals.item_scraped, item=item, response=None, spider=SPIDER)
        await crawler.signals.send_catch_log_coroutine(
            signal=signals.item_dropped, item=item, response=None, spider=SPIDER, exception=exceptions.DropItem('no'))
        await crawler.signals.send_catch_log_coroutine(
            signal=signals.item_error, item=item, response=None, spider=SPIDER, failure=ValueError('bug'))
        self.assertEqual(list(middleware.items.samples()), [
            (('quotes', 'dropped'), 1.0), (('quotes', 'error'), 1.0), (('quotes', 'scraped'), 1.0)])

    def test_it_stays_out_of_the_way_unless_enabled(self):
        with self.assertRaises(exceptions.NotConfigured):
            MetricsMiddleware.from_crawler(self.crawler(METRICS_ENABLED=False))


class TestPrometheusText(unittest.TestCase):

    def test_counters_and_gauges(self):
        metrics = Metrics()
        metrics.counter('pages_total', ('spider', 'domain'), 'Pages crawled').inc('quotes', 'example.com')
        metrics.counter('pages_total', ('spider', 'domain'), 'Pages crawled').inc('quotes', 'example.com')
        metrics.gauge('in_flight', ('spider',), 'In flight').set('quotes', value=2.5)
        text = render(metrics)
        self.assertIn('# HELP in_flight In flight\n# TYPE in_flight gauge\n', text)
        self.assertIn('# HELP pages_total Pages crawled\n# TYPE pages_total counter\n', text)
        self.assertEqual(parsed(text), {
            ('pages_total', (('domain', 'example.com'), ('spider', 'quotes'))): 2.0,
            ('in_flight', (('spider', 'quotes'),)): 2.5})

    def test_a_histogram(self):
        metrics = Metrics()
        histogram = metrics.histogram('latency_seconds', ('spider',), 'Latency')
        for value in (0.05, 0.2, 30.0):
            histogram.observe('quotes', value=value)
        found = parsed(render(metrics))
        self.assertIn('# TYPE latency_seconds histogram\n', render(metrics))
        self.assertEqual(found[('latency_seconds_bucket', (('le', '0.005'), ('spider', 'quotes')))], 0.0)
        self.assertEqual(found[('latency_seconds_bucket', (('le', '0.05'), ('spider', 'quotes')))], 1.0)
        self.assertEqual(found[('latency_seconds_bucket', (('le', '0.5'), ('spider', 'quotes')))], 2.0)
        self.assertEqual(found[('latency_seconds_bucket', (('le', '10'), ('spider', 'quotes')))], 2.0)
        # the value above the last bound is in the last bucket all the same
        self.assertEqual(found[('latency_seconds_bucket', (('le', '+Inf'), ('spider', 'quotes')))], 3.0)
        self.assertEqual(found[('latency_seconds_count', (('spider', 'quotes'),))], 3.0)
        self.assertAlmostEqual(found[('latency_seconds_sum', (('spider', 'quotes'),))], 30.25)

    def test_label_values_are_escaped(self):
        metrics = Metrics()
        metrics.counter('odd_total', ('spider',), 'Quotes, backslashes and a line feed').inc('a"b\\c\nd')
        text = render(metrics)
        self.assertIn('"a\\"b\\\\c\\nd"', text)
        self.assertEqual(list(parsed(text).items()), [(('odd_total', (('spider', 'a"b\\c\nd'),)), 1.0)])

    def test_the_numbers_prometheus_reads(self):
        metrics = Metrics()
        gauge = metrics.gauge('numbers')
        gauge.set(value=3)
        self.assertIn('numbers 3\n', render(metrics))
        gauge.set(value=0.5)
        self.assertIn('numbers 0.5\n', render(metrics))
        gauge.set(value=1e-05)
        self.assertIn('numbers 1e-05\n', render(metrics))
        gauge.set(value=float('nan'))
        self.assertIn('numbers NaN\n', render(metrics))
        gauge.set(value=float('inf'))
        self.assertIn('numbers +Inf\n', render(metrics))

    def test_nothing_to_tell(self):
        self.assertEqual(render(Metrics()), '')


class TestPrometheusExporter(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.assertIsNone(PrometheusExporter.address())

    def tearDown(self):
        self.assertEqual(PrometheusExporter.waiting(), 0)
        self.assertIsNone(PrometheusExporter.address())

    def exporter(self, port=0, path='/metrics', metrics=None):
        exporter = PrometheusExporter('127.0.0.1', port, path, metrics or Metrics())
        exporter.logger = MagicMock()
        return exporter

    async def get(self, path='/metrics'):
        host, port = PrometheusExporter.address()
        async with httpx.AsyncClient() as client:
            return await client.get(f'http://{host}:{port}{path}')

    async def test_the_metrics_are_served_while_a_spider_runs(self):
        metrics = Metrics()
        pages = metrics.counter('pages_total', ('spider',), 'Pages')
        exporter = self.exporter(metrics=metrics)
        await exporter.spider_opened(SPIDER)

        # 0 let the system pick the port
        self.assertEqual(PrometheusExporter.address()[0], '127.0.0.1')
        self.assertGreater(PrometheusExporter.address()[1], 0)
        pages.inc('quotes')
        response = await self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['content-type'], CONTENT_TYPE)
        self.assertIn('# TYPE pages_total counter\npages_total{spider="quotes"} 1\n', response.text)
        # nothing before it
        self.assertEqual((await self.get('/other')).status_code, 404)
        # what changed is on the next scrape
        pages.inc('quotes')
        self.assertIn('pages_total{spider="quotes"} 2\n', (await self.get()).text)

        # it ends with the spider
        host, port = PrometheusExporter.address()
        await exporter.spider_closed(SPIDER, 'finished')
        self.assertIsNone(PrometheusExporter.address())
        with self.assertRaises(httpx.ConnectError):
            async with httpx.AsyncClient() as client:
                await client.get(f'http://{host}:{port}/metrics')

    async def test_the_path_is_the_configured_one(self):
        exporter = self.exporter(path='/stats')
        await exporter.spider_opened(SPIDER)
        self.assertEqual((await self.get('/metrics')).status_code, 404)
        self.assertEqual((await self.get('/stats')).status_code, 200)
        await exporter.spider_closed(SPIDER, 'finished')

    async def test_one_endpoint_serves_the_whole_process(self):
        first, second = self.exporter(), self.exporter()
        await first.spider_opened(SPIDER)
        address = PrometheusExporter.address()
        await second.spider_opened(SPIDER)
        self.assertEqual(PrometheusExporter.address(), address)
        # it ends with the last spider, not the first
        await first.spider_closed(SPIDER, 'finished')
        self.assertEqual(PrometheusExporter.address(), address)
        self.assertEqual((await self.get()).status_code, 200)
        await second.spider_closed(SPIDER, 'finished')
        self.assertIsNone(PrometheusExporter.address())

    async def test_a_port_that_cannot_be_bound_is_logged_and_forgiven(self):
        with socket.socket() as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            exporter = self.exporter(port=taken.getsockname()[1])
            await exporter.spider_opened(SPIDER)

        self.assertIsNone(PrometheusExporter.address())
        exporter.logger.error.assert_called_once()
        self.assertIn('could not start', exporter.logger.error.call_args.args[0])
        # nothing waits for it at the end
        await exporter.spider_closed(SPIDER, 'finished')

    def test_it_stays_out_of_the_way_unless_enabled(self):
        crawler = SimpleNamespace(settings=Settings(), signals=SignalManager(SimpleNamespace()))
        with self.assertRaises(exceptions.NotConfigured):
            PrometheusExporter.from_crawler(crawler)

    def test_it_follows_the_settings(self):
        crawler = SimpleNamespace(
            settings=Settings({'PROMETHEUS_ENABLED': True, 'PROMETHEUS_PORT': '9101', 'PROMETHEUS_PATH': '/stats'}),
            signals=SignalManager(SimpleNamespace()), metrics=None)
        exporter = PrometheusExporter.from_crawler(crawler)
        self.assertEqual((exporter.host, exporter.port, exporter.path), ('127.0.0.1', 9101, '/stats'))
        self.assertIs(exporter.metrics, registry)


class TestLogStats(unittest.IsolatedAsyncioTestCase):

    async def test_the_line_tells_the_failures_and_the_time_gone_by(self):
        stats = collector()
        stats.set_value('response_received_count', 40)
        stats.set_value('item_scraped_count', 12)
        # the two responses the HTTP error filter dropped are not failures
        stats.set_value('downloader/exception_count', 5)
        stats.inc_value('httperror/ignore/404', 2)
        stats.set_value('start_time', datetime.now(timezone.utc) - timedelta(seconds=90))
        log_stats = LogStats(stats, interval=0.01)
        spider = SimpleNamespace(name='quotes')

        with patch.object(LogStats, 'logger', MagicMock(), create=True) as logged:
            await log_stats.log(spider)
            message = logged.info.call_args.args[0].format(
                **{key: value for key, value in logged.info.call_args.kwargs.items() if key != 'extra'})
            log_stats.spider_closed(spider, 'finished')

        per_minute = log_stats.multiplier
        self.assertEqual(message, f'<quotes> Crawled 40 pages (at {40 * per_minute} pages/min), '
                                  f'scraped 12 items (at {12 * per_minute} items/min), 3 failed requests, 90 s elapsed')


class MetricsSpider(Spider):
    """Crawls the linked pages and, once, reads the Prometheus endpoint of its own crawl."""
    name = 'e2e_metrics'
    custom_settings = {'SPIDER_IDLE': False}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scraped = None

    async def parse(self, response):
        address = PrometheusExporter.address()
        if address and self.scraped is None:
            async with httpx.AsyncClient() as client:
                scrape = await client.get(f'http://{address[0]}:{address[1]}/metrics')
            self.scraped = scrape
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


class TestMetricsEndToEnd(_CrawlCase):

    def setUp(self):
        super().setUp()
        registry.clear()

    def tearDown(self):
        self.assertEqual(PrometheusExporter.waiting(), 0)
        self.assertIsNone(PrometheusExporter.address())
        super().tearDown()

    async def test_a_crawl_feeds_the_metrics_and_the_stats(self):
        crawler, _ = await self.crawl(_ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False)
        self.assertIs(crawler.metrics, registry)
        attempts = registry.get(ATTEMPTS)
        # the listing and the twelve pages it links to, on one domain
        self.assertEqual(attempts.value('e2e_list', '127.0.0.1'), 13.0)
        self.assertEqual(registry.get(RESPONSES).value('e2e_list', '127.0.0.1', '200'), 13.0)
        self.assertEqual(list(registry.get(LATENCY).get('e2e_list', '127.0.0.1')[0])[-1], 13.0)
        stats = crawler.stats.get_stats()
        self.assertEqual(stats.get('metrics/127.0.0.1/attempts'), 13)
        self.assertEqual(stats.get('metrics/127.0.0.1/failures'), 0)
        self.assertGreaterEqual(stats.get('metrics/127.0.0.1/latency_avg'), 0.0)
        # nothing is read from the downloader of a crawl that is over
        self.assertEqual(list(registry.get('aiofox_downloader_active').samples()), [])

    async def test_the_endpoint_answers_during_the_crawl(self):
        crawler, _ = await self.crawl(
            MetricsSpider, [f'{self.base}/job'], SPIDER_IDLE=False, PROMETHEUS_ENABLED=True, PROMETHEUS_PORT=0)
        scrape = crawler.spider.scraped
        self.assertIsNotNone(scrape)
        self.assertEqual(scrape.status_code, 200)
        self.assertEqual(scrape.headers['content-type'], CONTENT_TYPE)
        found = parsed(scrape.text)
        # the first page had been asked for when its callback read the endpoint
        self.assertEqual(found[(ATTEMPTS, (('domain', '127.0.0.1'), ('spider', 'e2e_metrics')))], 1.0)
        # read while the crawl ran: the gauges of its downloader were there
        self.assertIn(('aiofox_downloader_concurrency', (('spider', 'e2e_metrics'),)), found)
        # and the endpoint is gone with it
        with self.assertRaises(httpx.ConnectError):
            async with httpx.AsyncClient() as client:
                await client.get(f'http://127.0.0.1:{scrape.url.port}/metrics')

    async def test_a_port_that_cannot_be_bound_does_not_stop_the_crawl(self):
        with socket.socket() as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen(1)
            crawler, _ = await self.crawl(
                MetricsSpider, [f'{self.base}/job'], SPIDER_IDLE=False, LOG_LEVEL='CRITICAL',
                PROMETHEUS_ENABLED=True, PROMETHEUS_PORT=taken.getsockname()[1])
        self.assertIsNone(crawler.spider.scraped)
        self.assertEqual(self.hits('/job/12'), 1)

    async def test_nothing_is_counted_once_the_metrics_are_disabled(self):
        await self.crawl(_ListSpider, [f'{self.base}/job'], SPIDER_IDLE=False, METRICS_ENABLED=False)
        self.assertIsNone(registry.get(ATTEMPTS))


class _ListSpider(Spider):
    name = 'e2e_list'
    custom_settings = {'SPIDER_IDLE': False}

    async def parse(self, response):
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, self.parse)


if __name__ == '__main__':
    unittest.main()
