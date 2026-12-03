import unittest
from types import SimpleNamespace

from aiofox import call_grace_instance
from aiofox.core.scheduler import Scheduler
from aiofox.crawler import Crawler
from aiofox.dupefilters import MemoryDupeFilter, request_fingerprint
from aiofox.http import Request
from aiofox.http.request.form import FormRequest
from aiofox.http.request.json import JsonRequest
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    # building a Crawler logs the overridden settings at INFO; keep the output readable
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.setdefault(key, start) + count


class _Queue:
    def __init__(self):
        self.pushed = []
        self.closed = False

    async def push(self, request):
        self.pushed.append(request)

    async def close(self):
        self.closed = True


def make_scheduler(dupefilter='memory', stats=None):
    """A base Scheduler with an in-memory queue and a fresh MemoryDupeFilter;
    pass dupefilter=None to disable duplicate filtering."""
    if dupefilter == 'memory':
        dupefilter = MemoryDupeFilter()
    return Scheduler(_queue_df=_Queue(), spider=SimpleNamespace(name='dupe'), stats=stats,
                     dupefilter=dupefilter)


class TestRequestFingerprint(unittest.TestCase):

    def test_equal_requests_give_equal_fingerprints(self):
        a = request_fingerprint(Request('http://example.com/page?a=1&b=2'))
        b = request_fingerprint(Request('http://example.com/page?a=1&b=2'))
        self.assertEqual(a, b)

    def test_url_is_canonicalized(self):
        base = request_fingerprint(Request('http://example.com/p?a=1&b=2'))
        # query order and fragments do not make a different HTTP request
        self.assertEqual(base, request_fingerprint(Request('http://example.com/p?b=2&a=1')))
        self.assertEqual(base, request_fingerprint(Request('http://example.com/p?a=1&b=2#top')))
        self.assertNotEqual(base, request_fingerprint(Request('http://example.com/p?a=1&b=3')))

    def test_method_and_payload_are_part_of_the_fingerprint(self):
        get = request_fingerprint(Request('http://example.com/p'))
        self.assertNotEqual(get, request_fingerprint(Request('http://example.com/p', method='POST')))
        self.assertNotEqual(
            request_fingerprint(Request('http://example.com/p', method='POST', body=b'a=1')),
            request_fingerprint(Request('http://example.com/p', method='POST', body=b'a=2')))
        # form data with the same keys is the same request whatever the dict order
        self.assertEqual(
            request_fingerprint(FormRequest('http://example.com/p', formdata={'a': '1', 'b': '2'})),
            request_fingerprint(FormRequest('http://example.com/p', formdata={'b': '2', 'a': '1'})))
        self.assertNotEqual(
            request_fingerprint(JsonRequest('http://example.com/p', jsondata={'a': 1})),
            request_fingerprint(JsonRequest('http://example.com/p', jsondata={'a': 2})))

    def test_headers_cookies_and_meta_are_ignored(self):
        plain = request_fingerprint(Request('http://example.com/p'))
        decorated = request_fingerprint(Request(
            'http://example.com/p', headers={b'X-Token': b'1'}, cookies={'sid': 'abc'},
            meta={'playwright': True}, priority=5))
        self.assertEqual(plain, decorated)


class TestMemoryDupeFilter(unittest.TestCase):

    def test_request_seen(self):
        dupefilter = MemoryDupeFilter()
        self.assertFalse(dupefilter.request_seen(Request('http://example.com/1')))
        self.assertTrue(dupefilter.request_seen(Request('http://example.com/1')))
        self.assertFalse(dupefilter.request_seen(Request('http://example.com/2')))

    def test_close_clears_fingerprints(self):
        dupefilter = MemoryDupeFilter()
        dupefilter.request_seen(Request('http://example.com/1'))
        dupefilter.close('finished')
        self.assertEqual(dupefilter.fingerprints, set())


class TestSchedulerDupeFiltering(unittest.IsolatedAsyncioTestCase):

    async def test_duplicates_are_dropped_and_counted(self):
        stats = _Stats()
        scheduler = make_scheduler(stats=stats)
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertFalse(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertEqual(len(scheduler.queue.pushed), 1)
        self.assertEqual(stats.values['dupefilter/filtered'], 1)
        self.assertEqual(stats.values['scheduler/enqueued/redis'], 1)

    async def test_dont_filter_bypasses_the_dupefilter(self):
        scheduler = make_scheduler(stats=_Stats())
        await scheduler.enqueue_request(Request('http://example.com/1'))
        self.assertTrue(await scheduler.enqueue_request(
            Request('http://example.com/1', dont_filter=True)))
        self.assertEqual(len(scheduler.queue.pushed), 2)

    async def test_no_dupefilter_when_disabled(self):
        scheduler = make_scheduler(dupefilter=None, stats=None)
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertEqual(len(scheduler.queue.pushed), 2)

    async def test_inflight_requests_go_back_to_the_queue_on_close(self):
        scheduler = make_scheduler(stats=_Stats())
        first, second = Request('http://example.com/1'), Request('http://example.com/2')
        await scheduler.enqueue_request(first)
        await scheduler.enqueue_request(second)
        # both were seen by the dupefilter already; close() must not filter them
        await scheduler.close(SimpleNamespace(inprogress=[first, second]))
        self.assertEqual(scheduler.queue.pushed, [first, second, first, second])
        self.assertTrue(scheduler.queue.closed)


class _DupeSpider(Spider):
    name = 'dupe_crawler'


class TestDupefilterFromCrawler(unittest.IsolatedAsyncioTestCase):
    """The schedulers build their dupefilter from DUPEFILTER_CLASS."""

    async def make_scheduler(self, **settings):
        crawler = call_grace_instance(Crawler, _DupeSpider, settings=Settings(settings))
        await crawler.DI.inject_runner()
        return crawler.load("scheduler")

    async def test_built_from_dupefilter_class_setting(self):
        scheduler = await self.make_scheduler()
        self.assertIsInstance(scheduler.dupefilter, MemoryDupeFilter)
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertFalse(await scheduler.enqueue_request(Request('http://example.com/1')))

    async def test_dupefilter_class_none_disables_it(self):
        scheduler = await self.make_scheduler(DUPEFILTER_CLASS=None)
        self.assertIsNone(scheduler.dupefilter)
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))
        self.assertTrue(await scheduler.enqueue_request(Request('http://example.com/1')))


if __name__ == '__main__':
    unittest.main()
