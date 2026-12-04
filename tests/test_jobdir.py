"""Crawl state of the in-memory scheduler (setting ``JOBDIR``).

An interrupted crawl leaves its queue, its in-flight requests and the
fingerprints it has seen in the job directory; the next run started with the
same ``JOBDIR`` resumes from there instead of starting over.
"""
import os
import tempfile
import unittest

from aiofox import call_grace_instance
from aiofox.core.scheduler.memory import MemoryScheduler
from aiofox.dupefilters import MemoryDupeFilter
from aiofox.exceptions import CloseSpider
from aiofox.http import Request
from aiofox.libs.job import JobDir
from aiofox.queue.memory import memory_queue
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger

from test_crawl_e2e import _CrawlCase


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


class _Spider(Spider):
    name = 'jobdir_test'

    async def parse(self, response):
        yield


class _Slot:
    """What the scheduler needs from the engine's slot when the spider closes."""

    def __init__(self, inprogress=(), close_reason='shutdown'):
        self.inprogress = set(inprogress)
        self.close_reason = close_reason

    def remove_request(self, request):
        self.inprogress.discard(request)


def make_scheduler(jobdir=None, save_interval=30.0):
    spider = call_grace_instance(_Spider, name='jobdir_test', start_urls=[])
    return MemoryScheduler(_queue_df=memory_queue(spider), spider=spider, stats=None,
                           dupefilter=MemoryDupeFilter(), jobdir=jobdir,
                           save_interval=save_interval)


def start_requests(*requests):
    async def _start_requests():
        for request in requests:
            yield request
    return _start_requests()


def saved_urls(scheduler, items):
    return [scheduler.queue._decode_request(item).url for item in items]


def queued_urls(scheduler):
    """The URLs waiting in the queue of *scheduler* (``pop`` blocks on an empty queue)."""
    return saved_urls(scheduler, scheduler.queue.peek_all())


class TestJobDir(unittest.TestCase):

    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), 'job')
        self.job = JobDir(self.path)

    def test_no_state_until_the_first_save(self):
        self.assertFalse(self.job.exists)
        self.assertIsNone(self.job.load())

    def test_save_then_load(self):
        self.job.save({'requests': [b'a', b'b'], 'fingerprints': ['x']})
        self.assertTrue(self.job.exists)
        self.assertEqual(self.job.load(), {'requests': [b'a', b'b'], 'fingerprints': ['x']})

    def test_a_new_save_replaces_the_previous_one(self):
        self.job.save({'requests': [b'a']})
        self.job.save({'requests': [b'b']})
        self.assertEqual(self.job.load(), {'requests': [b'b']})
        # only the state file is left behind, no temporary one
        self.assertEqual(os.listdir(self.path), ['crawl_state.pickle'])

    def test_clear_removes_the_state(self):
        self.job.save({'requests': []})
        self.job.clear()
        self.assertFalse(self.job.exists)
        self.assertIsNone(self.job.load())
        self.job.clear()  # twice is harmless

    def test_an_unreadable_state_is_ignored(self):
        self.job.path.mkdir(parents=True)
        with open(self.job.state_file, 'wb') as f:
            f.write(b'\x80\x04\x95-not a complete pickle')
        self.assertIsNone(self.job.load())


class TestMemorySchedulerJobDir(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.jobdir = os.path.join(tempfile.mkdtemp(), 'job')

    async def test_without_jobdir_nothing_is_saved(self):
        scheduler = make_scheduler()
        await scheduler.open(start_requests(Request('http://example.com/1')))
        self.assertIsNone(scheduler.job)
        self.assertFalse(await scheduler.restore())
        await scheduler.close(_Slot())
        self.assertEqual(os.listdir(os.path.dirname(self.jobdir)), [])

    async def test_close_saves_the_queue_and_the_fingerprints(self):
        scheduler = make_scheduler(self.jobdir)
        first, second = Request('http://example.com/1'), Request('http://example.com/2')
        await scheduler.open(start_requests(first, second))
        # the engine took the first request; it is still in flight when the spider closes
        taken, = await scheduler.async_next_request(count=1)
        fingerprints = set(scheduler.dupefilter.fingerprints)  # cleared when the dupefilter closes
        await scheduler.close(_Slot(inprogress=[taken]))

        state = JobDir(self.jobdir).load()
        # the in-flight request went back into the queue, behind the one still waiting
        self.assertEqual(saved_urls(scheduler, state['requests']), [second.url, first.url])
        self.assertEqual(sorted(state['fingerprints']), sorted(fingerprints))
        self.assertEqual(len(fingerprints), 2)

    async def test_the_next_run_resumes_the_queue_and_skips_the_start_requests(self):
        interrupted = make_scheduler(self.jobdir)
        await interrupted.open(start_requests(Request('http://example.com/1'), Request('http://example.com/2')))
        await interrupted.close(_Slot())

        resumed = make_scheduler(self.jobdir)
        self.assertFalse(resumed.resumed)
        await resumed.open(start_requests(Request('http://example.com/3')))
        self.assertTrue(resumed.resumed)
        # the saved queue is back, the new start request was not added
        self.assertEqual(queued_urls(resumed), ['http://example.com/1', 'http://example.com/2'])
        # and so are the fingerprints: what was crawled is not crawled again
        self.assertFalse(await resumed.enqueue_request(
            Request('http://example.com/1', dont_filter=False)))

    async def test_a_finished_crawl_leaves_no_state(self):
        scheduler = make_scheduler(self.jobdir)
        await scheduler.open(start_requests(Request('http://example.com/1')))
        await scheduler.close(_Slot(close_reason='finished'))
        self.assertFalse(JobDir(self.jobdir).exists)
        # the next run with the same JOBDIR starts over
        again = make_scheduler(self.jobdir)
        await again.open(start_requests(Request('http://example.com/1')))
        self.assertFalse(again.resumed)
        self.assertEqual(queued_urls(again), ['http://example.com/1'])

    async def test_nothing_is_written_after_a_finished_crawl(self):
        scheduler = make_scheduler(self.jobdir)
        await scheduler.open(start_requests(Request('http://example.com/1')))
        await scheduler.close(_Slot(close_reason='finished'))
        # the engine's heartbeat may ask for one more snapshot while the spider closes:
        # it must not bring an empty state back
        await scheduler.persist(_Slot())
        await scheduler.persist(_Slot(), force=True)
        self.assertFalse(JobDir(self.jobdir).exists)

    async def test_every_other_close_reason_keeps_the_state(self):
        for reason in ('shutdown', 'cancelled', 'interrupted'):
            scheduler = make_scheduler(self.jobdir)
            await scheduler.open(start_requests(Request('http://example.com/1')))
            await scheduler.close(_Slot(close_reason=reason))
            self.assertTrue(JobDir(self.jobdir).exists, reason)

    async def test_snapshots_are_taken_at_most_once_per_interval(self):
        scheduler = make_scheduler(self.jobdir, save_interval=3600)
        await scheduler.open(start_requests(Request('http://example.com/1')))
        slot = _Slot()
        await scheduler.persist(slot)  # the first snapshot is always taken
        await scheduler.enqueue_request(Request('http://example.com/2'))
        await scheduler.persist(slot)  # too soon: not saved
        state = JobDir(self.jobdir).load()
        self.assertEqual(saved_urls(scheduler, state['requests']), ['http://example.com/1'])
        await scheduler.persist(slot, reason='shutdown', force=True)
        state = JobDir(self.jobdir).load()
        self.assertEqual(saved_urls(scheduler, state['requests']),
                         ['http://example.com/1', 'http://example.com/2'])

    async def test_a_snapshot_includes_the_inflight_requests(self):
        scheduler = make_scheduler(self.jobdir)
        await scheduler.open(start_requests(Request('http://example.com/1')))
        taken, = await scheduler.async_next_request(count=1)
        await scheduler.persist(_Slot(inprogress=[taken]), force=True)
        state = JobDir(self.jobdir).load()
        self.assertEqual(saved_urls(scheduler, state['requests']), ['http://example.com/1'])

    async def test_a_request_that_cannot_be_encoded_is_skipped(self):
        scheduler = make_scheduler(self.jobdir)
        await scheduler.open(start_requests(Request('http://example.com/1')))
        # a callback that is not a method of the spider has no name to save
        orphan = Request('http://example.com.com/lost', callback=lambda response: response)
        await scheduler.persist(_Slot(inprogress=[orphan]), force=True)
        state = JobDir(self.jobdir).load()
        self.assertEqual(saved_urls(scheduler, state['requests']), ['http://example.com/1'])

    async def test_a_saved_item_that_does_not_decode_anymore_is_dropped(self):
        scheduler = make_scheduler(self.jobdir)
        good = scheduler.queue._encode_request(Request('http://example.com/1'))
        scheduler.job.save({'requests': [b'not a request', good], 'fingerprints': ['abc']})

        resumed = make_scheduler(self.jobdir)
        self.assertTrue(await resumed.restore())
        self.assertEqual(resumed.dupefilter.fingerprints, {'abc'})
        self.assertEqual(queued_urls(resumed), ['http://example.com/1'])

    async def test_an_unreadable_state_starts_a_fresh_crawl(self):
        scheduler = make_scheduler(self.jobdir)
        scheduler.job.path.mkdir(parents=True)
        with open(scheduler.job.state_file, 'wb') as f:
            f.write(b'garbage')

        resumed = make_scheduler(self.jobdir)
        await resumed.open(start_requests(Request('http://example.com/1')))
        self.assertFalse(resumed.resumed)
        self.assertEqual(queued_urls(resumed), ['http://example.com/1'])


# -- end to end --------------------------------------------------------------


class JobSpider(Spider):
    """Crawls the 12 pages linked from /job; ``stop_after`` interrupts it."""

    name = 'job_resume'
    custom_settings = {'SPIDER_IDLE': False}
    visited = None

    def __init__(self, *args, stop_after=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.stop_after = stop_after
        self.visited = []

    async def parse(self, response):
        if response.url.endswith('/job'):
            for href in response.css('a::attr(href)').getall():
                yield response.follow(href, self.parse)
            return
        self.visited.append(response.url.rsplit('/', 1)[-1])
        if self.stop_after is not None and len(self.visited) >= self.stop_after:
            raise CloseSpider('interrupted')


ALL_PAGES = [f'/job/{n}' for n in range(1, 13)]


class TestJobDirResumeEndToEnd(_CrawlCase):

    def crawl_pages(self, jobdir, **spider_kwargs):
        return self.crawl(
            JobSpider, [f'{self.base}/job'], JOBDIR=jobdir,
            CONCURRENT_REQUESTS=1, CONCURRENT_REQUESTS_PER_DOMAIN=1,
            spider_kwargs=spider_kwargs)

    async def test_an_interrupted_crawl_resumes_where_it_stopped(self):
        jobdir = os.path.join(tempfile.mkdtemp(), 'job')

        # first run: stopped after 4 pages, 8 still waiting in the queue
        first_crawler, _ = await self.crawl_pages(jobdir, stop_after=4)
        first = first_crawler.spider.visited
        self.assertEqual(len(first), 4)
        self.assertEqual(first_crawler.stats.get_value('finish_reason'), 'interrupted')
        self.assertTrue(JobDir(jobdir).exists)

        # second run: only what was not crawled yet
        second_crawler, _ = await self.crawl_pages(jobdir)
        second = second_crawler.spider.visited
        self.assertEqual(second_crawler.stats.get_value('finish_reason'), 'finished')
        self.assertFalse(JobDir(jobdir).exists)  # the crawl is complete: nothing to resume
        self.assertFalse(set(first) & set(second))
        self.assertEqual(sorted(int(page) for page in first + second), list(range(1, 13)))
        # every page was requested exactly once over the two runs
        self.assertEqual([self.hits(path) for path in ALL_PAGES], [1] * 12)

        # third run with the same JOBDIR: a fresh crawl
        third_crawler, _ = await self.crawl_pages(jobdir)
        self.assertEqual(len(third_crawler.spider.visited), 12)
        self.assertEqual([self.hits(path) for path in ALL_PAGES], [2] * 12)


if __name__ == '__main__':
    unittest.main()
