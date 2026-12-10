"""Redis queue, Redis scheduler and Redis dupefilter, on an in-memory Redis.

The queue moves the requests it hands out to per-worker in-flight sets and
gives back those of dead workers through Lua scripts, so these tests need
``fakeredis[lua]`` (extra ``dev``). They are skipped when it is not installed.
"""
import asyncio
import importlib.util
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiofox import call_grace_instance
from aiofox.crawler import Crawler
from aiofox.core.scheduler.redis import RedisScheduler
from aiofox.dupefilters import MemoryDupeFilter, RedisDupeFilter
from aiofox.http import Request
from aiofox.queue.redis._queue import PriorityQueue as SyncPriorityQueue
from aiofox.queue.redis._queue_async import PriorityQueue, create_redis_client
from aiofox.settings import Settings
from aiofox.spider import Spider
from aiofox.utils.log import LogFormatter, logger


def setUpModule():
    LogFormatter.get_logger(logger, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))


FAKE_REDIS = (importlib.util.find_spec('fakeredis') is not None
              and importlib.util.find_spec('lupa') is not None)
if FAKE_REDIS:
    from fakeredis import FakeServer
    from fakeredis.aioredis import FakeRedis


class _Spider(Spider):
    name = 'redis_test'

    async def parse(self, response):
        yield


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1, start=0, spider=None):
        self.values[key] = self.values.setdefault(key, start) + count


class _Slot:
    def __init__(self, inprogress=()):
        self.inprogress = set(inprogress)
        self.close_reason = 'shutdown'

    def remove_request(self, request):
        self.inprogress.discard(request)


async def kill(queue):
    """Make *queue*'s worker look dead to the others: its heartbeat expired."""
    last_seen = time.time() - queue.worker_ttl - 1
    await queue.server.zadd(queue.workers_key, {queue.worker_id: last_seen})


class _RedisCase(unittest.IsolatedAsyncioTestCase):
    """One in-memory Redis per test; every client opened on it is closed after."""

    def setUp(self):
        if not FAKE_REDIS:
            self.skipTest('fakeredis[lua] is not installed')
        self.server = FakeServer()
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def client(self):
        client = FakeRedis(server=self.server)
        self.clients.append(client)
        return client

    def spider(self):
        return call_grace_instance(_Spider, name='redis_test', start_urls=[])

    def queue(self, key='sp:requests', **kwargs):
        return PriorityQueue(server=self.client(), spider=self.spider(), key=key,
                             serializer='json', **kwargs)

    def scheduler(self, key='sp:requests', inflight_timeout=600):
        spider = self.spider()
        queue = PriorityQueue(server=self.client(), spider=spider, key=key, serializer='json')
        dupefilter = RedisDupeFilter(self.client(), f'{key}:dupefilter')
        return RedisScheduler(_queue_df=queue, spider=spider, stats=_Stats(),
                              dupefilter=dupefilter, inflight_timeout=inflight_timeout)

    @staticmethod
    def urls(requests):
        return [request.url for request in requests]


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestRedisQueue(_RedisCase):

    async def test_pop_returns_exactly_count_requests(self):
        queue = self.queue()
        for n in range(5):
            await queue.push(Request(f'http://example.com/{n}'))
        self.assertEqual(len(await queue.pop(count=3)), 3)
        self.assertEqual(await queue.qsize(), 2)
        self.assertEqual(await queue.inflight_size(), 3)
        self.assertEqual(len(await queue.pop(count=3)), 2)
        self.assertEqual(await queue.pop(count=3), [])

    async def test_pop_count_zero_means_one(self):
        queue = self.queue()
        for n in range(2):
            await queue.push(Request(f'http://example.com/{n}'))
        self.assertEqual(len(await queue.pop(count=0)), 1)
        self.assertEqual(len(await queue.pop()), 1)

    async def test_higher_priority_first(self):
        queue = self.queue()
        spider = queue.spider
        plain = Request('http://example.com/0', callback=spider.parse)
        low = Request('http://example.com/1', callback=spider.parse, priority=1)
        high = Request('http://example.com/5', callback=spider.parse, priority=5)
        mid = Request('http://example.com/3', callback=spider.parse, priority=3)
        for request in (plain, low, high, mid):
            await queue.push(request)
        # the priority is the Request attribute, not meta["priority"]
        meta_only = Request('http://example.com/meta', callback=spider.parse, meta={'priority': 99})
        await queue.push(meta_only)
        popped = await queue.pop(count=10)
        self.assertEqual(self.urls(popped), [
            high.url, mid.url, low.url, plain.url, meta_only.url])
        self.assertEqual([request.priority for request in popped], [5, 3, 1, 0, 0])
        for request in popped:
            # bound methods compare equal when they wrap the same function and instance
            self.assertEqual(request.callback, spider.parse)

    async def test_push_start_puts_the_request_in_and_takes_it_once(self):
        queue = self.queue()
        other = self.queue(worker_id='other')
        plain = Request('http://example.com/0', callback=queue.spider.parse)
        start = Request('http://example.com/1', callback=queue.spider.parse, priority=5, dont_filter=True)
        await queue.push(plain)
        # in the queue like any request, at its priority, and taken for the crawl at the same time
        self.assertTrue(await queue.push_start(start))
        self.assertEqual(await queue.server.hlen(queue.starts_key), 1)
        self.assertEqual(await queue.server.ttl(queue.starts_key), queue.starts_ttl)
        self.assertEqual(self.urls(await queue.pop(count=2)), [start.url, plain.url])
        # another worker of the crawl runs start_requests() too: not put in a second time
        again = Request(start.url, callback=queue.spider.parse, priority=5, dont_filter=True)
        self.assertFalse(await other.push_start(again))
        self.assertEqual(await other.qsize(), 0)
        self.assertEqual(await other.server.hlen(other.starts_key), 1)

    async def test_finish_acknowledges_one_request(self):
        queue = self.queue()
        await queue.push(Request('http://example.com/1'))
        await queue.push(Request('http://example.com/2'))
        first, second = await queue.pop(count=2)
        await queue.finish(first)
        self.assertEqual(await queue.inflight_size(), 1)
        # acknowledging twice, or a request never popped, is harmless
        await queue.finish(first)
        await queue.finish(Request('http://example.com/never-popped'))
        self.assertEqual(await queue.inflight_size(), 1)
        member, = await queue.server.zrange(queue.inflight_key, 0, -1)
        self.assertIn(b'"url": "http://example.com/2"', member)

    async def test_inflight_score_is_the_time_the_request_was_taken(self):
        queue = self.queue()
        await queue.push(Request('http://example.com/1'))
        before = time.time()
        await queue.pop(count=1)
        member, = await queue.server.zrange(queue.inflight_key, 0, -1)
        self.assertTrue(before <= await queue.server.zscore(queue.inflight_key, member) <= time.time())

    async def test_popping_refreshes_the_worker_heartbeat(self):
        queue = self.queue()
        await queue.push(Request('http://example.com/1'))
        self.assertEqual(await queue.inflight_size(), 0)  # not known to the others yet
        before = time.time()
        await queue.pop(count=1)
        heartbeat = await queue.server.zscore(queue.workers_key, queue.worker_id)
        self.assertTrue(before <= heartbeat <= time.time())
        await asyncio.sleep(0.02)
        await queue.heartbeat()
        self.assertGreater(await queue.server.zscore(queue.workers_key, queue.worker_id), heartbeat)

    async def test_requests_of_a_dead_worker_go_back_at_once(self):
        dead, alive = self.queue(worker_id='dead'), self.queue(worker_id='alive')
        await dead.push(Request('http://example.com/1', priority=1))
        await dead.push(Request('http://example.com/2', priority=7))
        await dead.push(Request('http://example.com/3', priority=4))
        first, second, third = await dead.pop(count=3)  # by priority: 7, 4, then 1
        await dead.finish(second)
        # the worker crashes: its other requests stay in flight and nothing ever acknowledges them
        await kill(dead)

        self.assertEqual(await alive.recover(timeout=3600), 2)
        self.assertEqual(await alive.inflight_size(), 0)
        self.assertIsNone(await alive.server.zscore(alive.workers_key, 'dead'))
        # recovered with their own priority
        self.assertEqual(self.urls(await alive.pop(count=2)), [first.url, third.url])

    async def test_requests_of_a_live_worker_stay_in_flight(self):
        busy, idle = self.queue(worker_id='busy'), self.queue(worker_id='idle')
        await busy.push(Request('http://example.com/1'))
        await busy.pop(count=1)
        self.assertEqual(await idle.recover(timeout=3600), 0)
        self.assertEqual(await idle.qsize(), 0)
        self.assertEqual(await busy.inflight_size(), 1)

    async def test_requests_stuck_with_a_live_worker_go_back_after_the_timeout(self):
        queue = self.queue()
        await queue.push(Request('http://example.com/1'))
        await queue.push(Request('http://example.com/2'))
        await queue.pop(count=2)
        await asyncio.sleep(0.05)
        # the timeout is the safety net for a worker that is alive but stuck
        self.assertEqual(await queue.recover(timeout=0.02), 2)
        self.assertEqual(await queue.qsize(), 2)
        self.assertEqual(await queue.inflight_size(), 0)
        # 0 disables that safety net
        await queue.pop(count=2)
        self.assertEqual(await queue.recover(timeout=0), 0)

    async def test_others_inflight_size_counts_the_other_live_workers_only(self):
        mine, other = self.queue(worker_id='mine'), self.queue(worker_id='other')
        await other.push(Request('http://example.com/1'))
        await other.push(Request('http://example.com/2'))
        first, second = await other.pop(count=2)
        await mine.heartbeat()  # known to the others, nothing in flight
        self.assertEqual(await mine.others_inflight_size(), 2)
        await mine.push(Request('http://example.com/3'))
        await mine.pop(count=1)
        # its own request does not count: a worker may close once its work is done
        self.assertEqual(await mine.others_inflight_size(), 2)
        await other.finish(first)
        self.assertEqual(await mine.others_inflight_size(), 1)
        await kill(other)
        self.assertEqual(await mine.others_inflight_size(), 0)  # nobody waits for the dead

    async def test_undecodable_item_is_dropped_not_recovered(self):
        queue = self.queue()
        await queue.server.zadd(queue.key, {b'not a request': 0})
        self.assertEqual(await queue.pop(count=5), [])
        self.assertEqual(await queue.qsize(), 0)
        self.assertEqual(await queue.inflight_size(), 0)
        await kill(queue)
        self.assertEqual(await queue.recover(timeout=0), 0)

    async def test_clear_removes_every_key(self):
        queue = self.queue(worker_id='one')
        await queue.push(Request('http://example.com/1'))
        await queue.push_start(Request('http://example.com/0', dont_filter=True))
        await queue.pop(count=2)
        await self.queue(worker_id='two').heartbeat()
        await queue.clear()
        self.assertEqual(await queue.qsize(), 0)
        self.assertEqual(await queue.inflight_size(), 0)
        self.assertEqual(await queue.server.zcard(queue.workers_key), 0)
        self.assertEqual(await queue.server.exists(queue.starts_key), 0)

    async def test_unregister_leaves_the_worker_set(self):
        queue = self.queue(worker_id='leaving')
        await queue.heartbeat()
        await queue.unregister()
        self.assertEqual(await queue.server.zcard(queue.workers_key), 0)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestProducerQueue(_RedisCase):
    """The synchronous queue a producer outside a crawl writes to, read by the workers' queue."""

    def producer(self, key):
        from fakeredis import FakeRedis as SyncFakeRedis
        client = SyncFakeRedis(server=self.server)
        self.addCleanup(client.close)
        return SyncPriorityQueue(server=client, key=key)

    async def test_a_request_given_as_a_mapping_is_taken_by_the_workers(self):
        key = 'quotes:requests'
        producer = self.producer(key)
        for page in (3, 1, 2):
            producer.push({'url': f'http://example.com/page/{page}', 'callback': 'parse',
                           'meta': {'page': page}, 'priority': 10 - page})
        self.assertEqual(producer.qsize(), 3)
        taken = await self.queue(key).pop(count=3)
        # the higher the priority the earlier the request is taken; `callback` names the
        # spider method that gets the response, and the rest is the request's
        self.assertEqual(self.urls(taken), [f'http://example.com/page/{page}' for page in (1, 2, 3)])
        self.assertEqual([request.meta['page'] for request in taken], [1, 2, 3])
        self.assertEqual([request.callback.__name__ for request in taken], ['parse'] * 3)
        self.assertEqual(producer.qsize(), 0)

    async def test_a_request_object_is_stored_the_same_way(self):
        producer = self.producer('sp:requests')
        producer.push(Request('http://example.com/from-a-crawl', priority=5))
        taken, = await self.queue('sp:requests').pop(count=1)
        self.assertEqual((taken.url, taken.priority), ('http://example.com/from-a-crawl', 5))


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestRedisScheduler(_RedisCase):

    async def test_workers_share_the_queue_and_the_fingerprints(self):
        first, second, third = self.scheduler(), self.scheduler(), self.scheduler()
        x = Request('http://example.com/x', callback=first.spider.parse)
        y = Request('http://example.com/y', callback=second.spider.parse)

        self.assertTrue(await first.enqueue_request(x))
        # already seen by the first worker: the shared fingerprint set filters it
        self.assertFalse(await second.enqueue_request(
            Request(x.url, callback=second.spider.parse)))
        self.assertTrue(await second.enqueue_request(y))
        self.assertFalse(await third.enqueue_request(
            Request(x.url, callback=third.spider.parse)))

        taken = await first.async_next_request(count=1) + await second.async_next_request(count=1)
        self.assertCountEqual(self.urls(taken), [x.url, y.url])
        self.assertEqual(await first.async_next_request(count=1), [])
        self.assertEqual(second.stats.values['dupefilter/filtered'], 1)
        self.assertEqual(third.stats.values['dupefilter/filtered'], 1)

    async def test_release_acknowledges_the_request(self):
        scheduler = self.scheduler()
        await scheduler.enqueue_request(Request('http://example.com/1'))
        request, = await scheduler.async_next_request(count=1)
        self.assertEqual(await scheduler.queue.inflight_size(), 1)
        await scheduler.release(request)
        self.assertEqual(await scheduler.queue.inflight_size(), 0)

    async def test_request_of_a_dead_worker_is_recovered(self):
        dead, alive = self.scheduler(), self.scheduler()
        request = Request('http://example.com/lost', callback=dead.spider.parse)
        await dead.enqueue_request(request)
        # the worker takes the request and dies before acknowledging it
        self.assertEqual(self.urls(await dead.async_next_request(count=1)), [request.url])
        # while it looks alive, the other worker waits: the request may still be acknowledged
        self.assertTrue(await alive.has_pending_requests())
        self.assertNotIn('scheduler/inflight/recovered', alive.stats.values)
        await kill(dead.queue)

        # now that it is known to be dead, its request goes back into the queue
        self.assertTrue(await alive.has_pending_requests())
        self.assertEqual(alive.stats.values['scheduler/inflight/recovered'], 1)
        self.assertEqual(await alive.queue.inflight_size(), 0)
        recovered, = await alive.async_next_request(count=1)
        self.assertEqual(recovered.url, request.url)
        self.assertEqual(recovered.callback, alive.spider.parse)
        await alive.release(recovered)
        self.assertFalse(await alive.has_pending_requests())

    async def test_a_live_worker_is_left_alone(self):
        busy, idle = self.scheduler(), self.scheduler()
        await busy.enqueue_request(Request('http://example.com/1'))
        await busy.async_next_request(count=1)
        await idle.recover(force=True)
        self.assertEqual(await idle.queue.qsize(), 0)
        self.assertEqual(await busy.queue.inflight_size(), 1)

    async def test_a_worker_waits_for_the_requests_of_other_live_workers(self):
        mine, other = self.scheduler(), self.scheduler()
        await other.enqueue_request(Request('http://example.com/1'))
        await other.async_next_request(count=1)
        # nothing is waiting in the queue, but the other worker may still schedule more
        self.assertTrue(await mine.has_pending_requests())
        self.assertFalse(await other.has_pending_requests())  # its own requests do not count
        await other.queue.unregister()  # a clean shutdown: nothing in flight any more
        self.assertFalse(await mine.has_pending_requests())

    async def test_recover_runs_at_most_once_per_interval(self):
        scheduler = self.scheduler()
        scheduler.queue.recover = AsyncMock(return_value=0)
        await scheduler.recover()
        await scheduler.recover()
        self.assertEqual(scheduler.queue.recover.await_count, 1)
        await scheduler.recover(force=True)
        self.assertEqual(scheduler.queue.recover.await_count, 2)

    async def test_the_heartbeat_refreshes_the_worker_registration(self):
        scheduler = self.scheduler()
        scheduler.queue.recover = AsyncMock(return_value=0)
        before = time.time()
        await scheduler.heartbeat()
        heartbeat = await scheduler.queue.server.zscore(
            scheduler.queue.workers_key, scheduler.queue.worker_id)
        self.assertTrue(before <= heartbeat <= time.time())
        scheduler.queue.recover.assert_awaited_once()  # the first pass always runs

    async def test_timeout_zero_still_recovers_dead_workers(self):
        dead = self.scheduler()
        alive = self.scheduler(inflight_timeout=0)
        await dead.enqueue_request(Request('http://example.com/1'))
        await dead.async_next_request(count=1)
        await asyncio.sleep(0.02)
        # alive, merely slow: nothing to give back, with no timeout at all
        await alive.recover(force=True)
        self.assertEqual(await alive.queue.qsize(), 0)
        await kill(dead.queue)
        await alive.recover(force=True)
        self.assertEqual(await alive.queue.qsize(), 1)

    async def test_recover_survives_a_redis_outage(self):
        scheduler = self.scheduler()
        scheduler.queue.heartbeat = AsyncMock(side_effect=ConnectionError('redis is down'))
        scheduler.queue.recover = AsyncMock(side_effect=ConnectionError('redis is down'))
        await scheduler.recover()  # logged, not raised: the worker keeps running
        await scheduler.has_pending_requests()

    async def test_idle_poll_triggers_recover(self):
        scheduler = self.scheduler()
        await scheduler.enqueue_request(Request('http://example.com/1'))
        await scheduler.async_next_request(count=1)
        scheduler._last_recover -= scheduler.RECOVER_INTERVAL
        scheduler.queue.recover = AsyncMock(return_value=3)
        # the queue is empty: the poll looks for what dead workers left behind
        self.assertEqual(await scheduler.async_next_request(count=1), [])
        scheduler.queue.recover.assert_awaited_once_with(600)

    async def test_close_puts_unfinished_requests_back_and_acknowledges_them(self):
        scheduler = self.scheduler()
        await scheduler.enqueue_request(Request('http://example.com/1', callback=scheduler.spider.parse))
        # the engine tracks the request as the queue handed it out (a decoded copy)
        request, = await scheduler.async_next_request(count=1)
        await scheduler.close(_Slot(inprogress=[request]))
        self.assertEqual(await scheduler.queue.qsize(), 1)
        self.assertEqual(await scheduler.queue.inflight_size(), 0)
        self.assertEqual(scheduler.stats.values['scheduler/enqueued/redis'], 2)
        # the other workers must not wait for a worker that is gone
        self.assertIsNone(await scheduler.queue.server.zscore(
            scheduler.queue.workers_key, scheduler.queue.worker_id))
        resumed, = await scheduler.async_next_request(count=1)
        self.assertEqual(resumed.url, request.url)


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestTheStartRequestsOfACrawl(_RedisCase):
    """Every worker runs ``start_requests()``, and the duplicate filter leaves those requests
    alone. A crawl asks for a start page once, however many workers start and whenever they
    do (on a real Redis, three nodes starting one after another fetched the start page of the
    example once more per node that came late); the next crawl asks again."""

    STARTS = 'sp:requests:starts'

    async def opens(self, scheduler, *requests):
        """Open *scheduler* the way the engine does, with *requests* as its start requests."""
        async def start_requests():
            for request in requests:
                yield request

        await scheduler.open(start_requests())

    @staticmethod
    def finished():
        slot = _Slot()
        slot.close_reason = 'finished'
        return slot

    async def test_a_start_request_is_put_into_the_queue_by_the_first_worker_only(self):
        first, late = self.scheduler(), self.scheduler()
        start = Request('http://example.com/', dont_filter=True)
        await self.opens(first, start)
        # the first worker has the start page in hand when the other one starts
        taken, = await first.async_next_request(count=1)
        self.assertEqual(taken.url, start.url)

        await self.opens(late, Request(start.url, dont_filter=True))
        self.assertEqual(await late.queue.qsize(), 0)
        self.assertEqual(late.stats.values['scheduler/start_requests/skipped'], 1)
        self.assertNotIn('scheduler/enqueued/redis', late.stats.values)

    async def test_workers_starting_together_put_one_copy(self):
        first, second = self.scheduler(), self.scheduler()
        await self.opens(first, Request('http://example.com/a', dont_filter=True))
        await self.opens(second, Request('http://example.com/a', dont_filter=True))
        self.assertEqual(await second.queue.qsize(), 1)
        self.assertEqual(len(await first.async_next_request(count=10)), 1)

    async def test_the_next_crawl_asks_for_its_start_pages_again(self):
        first, next_crawl = self.scheduler(), self.scheduler()
        start = Request('http://example.com/', dont_filter=True)
        await self.opens(first, start)
        taken, = await first.async_next_request(count=1)
        await first.release(taken)
        reader = self.client()
        self.assertTrue(await reader.exists(self.STARTS))
        await first.close(self.finished())
        self.assertFalse(await reader.exists(self.STARTS))

        await self.opens(next_crawl, Request(start.url, dont_filter=True))
        self.assertEqual(await next_crawl.queue.qsize(), 1)

    async def test_a_crawl_stopped_on_the_way_keeps_its_start_pages_taken(self):
        first, taking_up = self.scheduler(), self.scheduler()
        start = Request('http://example.com/', dont_filter=True)
        await self.opens(first, start)
        await first.close(_Slot())  # stopped on the way: the crawl is not over
        reader = self.client()
        self.assertTrue(await reader.exists(self.STARTS))
        # a worker that takes the crawl up goes on with what waits in the queue: the copy the
        # first worker put in is still there, and no second one is added
        await self.opens(taking_up, Request(start.url, dont_filter=True))
        self.assertEqual(await taking_up.queue.qsize(), 1)
        self.assertEqual(taking_up.stats.values['scheduler/start_requests/skipped'], 1)
        taken, = await taking_up.async_next_request(count=10)
        self.assertEqual(taken.url, start.url)

    async def test_taken_start_requests_live_as_long_as_a_worker_does(self):
        first = self.scheduler()
        first.queue.worker_ttl = 0.5
        first.queue.starts_ttl = 1
        await self.opens(first, Request('http://example.com/', dont_filter=True))
        reader = self.client()
        self.assertTrue(0 < await reader.ttl(self.STARTS) <= 1)
        # the heartbeat of a living worker keeps them taken
        for _ in range(3):
            await asyncio.sleep(0.4)
            await first.queue.heartbeat()
        self.assertTrue(await reader.exists(self.STARTS))
        # every worker dead: nothing keeps them, and after the worker's time they are gone
        await first.queue.unregister()
        await asyncio.sleep(1.3)
        self.assertFalse(await reader.exists(self.STARTS))
        later = self.scheduler()
        await self.opens(later, Request('http://example.com/', dont_filter=True))
        self.assertEqual(await later.queue.qsize(), 1)

    async def test_a_finished_crawl_leaves_its_start_pages_when_the_last_worker_leaves(self):
        first, second = self.scheduler(), self.scheduler()
        start = Request('http://example.com/', dont_filter=True)
        await self.opens(first, start)
        await self.opens(second, Request(start.url, dont_filter=True))
        reader = self.client()
        await first.close(self.finished())
        self.assertTrue(await reader.exists(self.STARTS))  # the second worker still serves the crawl
        await second.close(self.finished())
        self.assertFalse(await reader.exists(self.STARTS))

    async def test_one_url_asked_for_in_two_ways_is_two_start_requests(self):
        first, second = self.scheduler(), self.scheduler()
        await self.opens(first, Request('http://example.com/', callback=first.spider.parse, dont_filter=True),
                         Request('http://example.com/', callback=first.spider._parse, dont_filter=True))
        self.assertEqual(await first.queue.qsize(), 2)
        await self.opens(second, Request('http://example.com/', callback=second.spider.parse, dont_filter=True))
        self.assertEqual(await second.queue.qsize(), 2)
        self.assertEqual(second.stats.values['scheduler/start_requests/skipped'], 1)

    async def test_a_start_request_that_goes_through_the_filter_is_taken_once_as_well(self):
        # start_requests() written by hand may leave dont_filter off
        first, second = self.scheduler(), self.scheduler()
        await self.opens(first, Request('http://example.com/'))
        await self.opens(second, Request('http://example.com/'))
        self.assertEqual(await second.queue.qsize(), 1)
        # the filter all the workers share stops the second copy, as any duplicate
        self.assertEqual(second.stats.values['dupefilter/filtered'], 1)
        self.assertNotIn('scheduler/start_requests/skipped', second.stats.values)
        # a filter the workers do not share: the start request taken already does
        alone = RedisScheduler(_queue_df=self.queue(), spider=self.spider(), stats=_Stats(),
                              dupefilter=MemoryDupeFilter(), inflight_timeout=600)
        await self.opens(alone, Request('http://example.com/'))
        self.assertEqual(await alone.queue.qsize(), 1)  # still the one copy the first worker put in
        self.assertEqual(alone.stats.values['scheduler/start_requests/skipped'], 1)

    async def test_a_start_request_the_queue_cannot_encode_is_dropped_as_before(self):
        first = self.scheduler()
        await self.opens(first, Request('http://example.com/', meta={'hook': lambda: None}, dont_filter=True))
        self.assertEqual(first.stats.values['scheduler/enqueued/error'], 1)
        self.assertEqual(await first.queue.qsize(), 0)
        self.assertFalse(await self.client().exists(self.STARTS))

    async def test_clearing_the_queue_frees_the_start_requests(self):
        first = self.scheduler()
        await self.opens(first, Request('http://example.com/', dont_filter=True))
        await first.queue.clear()
        self.assertFalse(await self.client().exists(self.STARTS))


class TestRedisConfiguration(unittest.IsolatedAsyncioTestCase):
    """The Redis scheduler and client are selected by ordinary settings."""

    async def test_scheduler_setting_is_honoured_without_a_project(self):
        # no settings module here: SCHEDULER is only set in code
        crawler = call_grace_instance(
            Crawler, _Spider,
            settings=Settings({'SCHEDULER': 'aiofox.core.scheduler.redis.RedisScheduler',
                               'LOG_LEVEL': 'CRITICAL'}))
        await crawler.DI.inject_runner()
        scheduler = crawler.load('scheduler')
        self.assertIsInstance(scheduler, RedisScheduler)
        scheduler.queue.close()  # discard the queue coroutine this crawl never started

    async def test_spider_custom_settings_select_the_scheduler(self):
        class RedisSpider(_Spider):
            name = 'redis_custom'
            custom_settings = {'SCHEDULER': 'aiofox.core.scheduler.redis.RedisScheduler'}

        crawler = call_grace_instance(Crawler, RedisSpider, settings=Settings({'LOG_LEVEL': 'CRITICAL'}))
        await crawler.DI.inject_runner()
        scheduler = crawler.load('scheduler')
        self.assertIsInstance(scheduler, RedisScheduler)
        scheduler.queue.close()

    def test_client_from_a_url(self):
        client = create_redis_client('redis://:secret@redis.example.com:6380/2')
        kwargs = client.connection_pool.connection_kwargs
        self.assertEqual((kwargs['host'], kwargs['port'], kwargs['db']), ('redis.example.com', 6380, 2))
        self.assertEqual(kwargs['password'], 'secret')

    def test_client_from_a_dict(self):
        client = create_redis_client({'host': '127.0.0.1', 'port': 6379, 'db': 1})
        kwargs = client.connection_pool.connection_kwargs
        self.assertEqual((kwargs['host'], kwargs['port'], kwargs['db']), ('127.0.0.1', 6379, 1))


@unittest.skipUnless(FAKE_REDIS, 'fakeredis[lua] is not installed')
class TestRedisDupeFilter(_RedisCase):

    async def test_a_fingerprint_is_seen_once(self):
        dupefilter = RedisDupeFilter(self.client(), 'sp:dupefilter')
        self.assertFalse(await dupefilter.request_seen(Request('http://example.com/1')))
        self.assertTrue(await dupefilter.request_seen(Request('http://example.com/1')))
        self.assertFalse(await dupefilter.request_seen(Request('http://example.com/2')))

    async def test_timeout_forgets_fingerprints(self):
        dupefilter = RedisDupeFilter(self.client(), 'sp:dupefilter', timeout=0.05)
        await dupefilter.request_seen(Request('http://example.com/1'))
        await dupefilter.request_seen(Request('http://example.com/2'))
        self.assertTrue(await dupefilter.request_seen(Request('http://example.com/1')))
        await asyncio.sleep(0.08)
        # both are older than the timeout: the first one is forgotten when it is
        # seen again, the second one by the cleanup pass
        self.assertFalse(await dupefilter.request_seen(Request('http://example.com/1')))
        self.assertEqual(await dupefilter.expire(), 1)

    async def test_without_timeout_fingerprints_never_expire(self):
        dupefilter = RedisDupeFilter(self.client(), 'sp:dupefilter')
        await dupefilter.request_seen(Request('http://example.com/1'))
        self.assertEqual(await dupefilter.expire(), 0)

    async def test_built_from_settings(self):
        crawler = SimpleNamespace(
            settings=Settings({'DUPEFILTER_TIMEOUT': 5, 'DUPEFILTER_DEBUG': True}),
            spider=SimpleNamespace(name='quotes'))
        client = self.client()
        with patch('aiofox.queue.redis.create_redis_client', return_value=client):
            dupefilter = RedisDupeFilter.from_crawler(crawler)
        self.assertIs(dupefilter.server, client)
        self.assertEqual(dupefilter.key, 'quotes:dupefilter')
        self.assertEqual(dupefilter.timeout, 5.0)
        self.assertTrue(dupefilter.debug)

    async def test_selected_by_dupefilter_class(self):
        crawler = call_grace_instance(
            Crawler, _Spider,
            settings=Settings({'DUPEFILTER_CLASS': 'aiofox.dupefilters.RedisDupeFilter',
                               'LOG_LEVEL': 'CRITICAL'}))
        await crawler.DI.inject_runner()
        scheduler = crawler.load('scheduler')
        self.assertIsInstance(scheduler.dupefilter, RedisDupeFilter)
        self.assertEqual(scheduler.dupefilter.key, 'redis_test:dupefilter')
        # the client connects on its first command: nothing was sent to a server so far
        self.clients.append(scheduler.dupefilter.server)


if __name__ == '__main__':
    unittest.main()
